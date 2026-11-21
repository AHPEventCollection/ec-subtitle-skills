from __future__ import annotations

import argparse
import json
import os
import re
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from common import VERSION, write_json, write_text


DEFAULT_COOKIE_FILE = Path.home() / ".codex" / "secrets" / "netease.cookie.txt"
USER_AGENT = f"concert-subtitle/{VERSION}"


def slugify(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value)
    slug = re.sub(
        r"[^\w\u3040-\u30ff\u3400-\u9fff.-]+",
        "_",
        normalized,
        flags=re.UNICODE,
    )
    return slug.strip("_") or "untitled"


def line_count(value: str | None) -> int:
    return len([line for line in (value or "").splitlines() if line.strip()])


def has_lrc_timestamps(value: str | None) -> bool:
    return bool(re.search(r"\[\d{2}:\d{2}(?:\.\d{1,3})?\]", value or ""))


_SHORT_VERSION = re.compile(
    r"(?:\btv\s*[- ]?(?:size|ver(?:sion)?|edit)\b|tv\s*(?:サイズ|版|尺)|"
    r"テレビサイズ|ショート(?:ver|バージョン)?|\bshort\b|\bradio\s*edit\b|短版)",
    re.IGNORECASE,
)
_INSTRUMENTAL = re.compile(
    r"(?:\binstrumental\b|\boff\s*vocal\b|\bkaraoke\b|カラオケ)", re.IGNORECASE,
)


def identity_text(value: str) -> str:
    value = unicodedata.normalize("NFKC", str(value)).casefold()
    return "".join(char for char in value if char.isalnum())


def title_queries(title: str, aliases: list[str] | None = None) -> list[str]:
    """Shorten only at subtitle delimiters, never by arbitrary substring search."""
    values = [unicodedata.normalize("NFKC", value).strip() for value in [title, *(aliases or [])]]
    for value in list(values):
        head = re.split(r"\s*[（(【\[～〜~]|\s+[-—–]\s+|(?<=\S)-(?=[^\d])", value, maxsplit=1)[0].strip()
        if len(identity_text(head)) >= 3 and head != value:
            values.append(head)
    return list(dict.fromkeys(value for value in values if value))[:4]


def title_matches(title: str, item_title: str, aliases: list[str] | None = None) -> bool:
    wanted = {identity_text(value) for value in title_queries(title, aliases)} - {""}
    offered = {identity_text(value) for value in title_queries(item_title)} - {""}
    return bool(wanted & offered)


def artist_matches(artist: str, item_artist: str, aliases: list[str] | None = None) -> bool:
    wanted = {identity_text(value) for value in [artist, *(aliases or [])]} - {""}
    # Provider artist arrays use |; do not accept substring matches such as Artist/Artist2.
    offered = {identity_text(value) for value in item_artist.split("|")} - {""}
    return bool(wanted & offered)


def eligible_candidate(
    title: str, artist: str, item_title: str, item_artist: str, *,
    title_aliases: list[str] | None = None, artist_aliases: list[str] | None = None,
    allow_short_version: bool = False,
) -> bool:
    if not title_matches(title, item_title, title_aliases) or not artist_matches(artist, item_artist, artist_aliases):
        return False
    normalized = unicodedata.normalize("NFKC", item_title)
    return not _INSTRUMENTAL.search(normalized) and (
        allow_short_version or not _SHORT_VERSION.search(normalized)
    )


def score_text_match(
    title: str,
    artist: str,
    item_title: str,
    item_artist: str,
) -> int:
    title_l = identity_text(title)
    item_title_l = identity_text(item_title)
    score = 0
    if title_l and title_l == item_title_l:
        score += 8
    elif title_matches(title, item_title):
        score += 4
    if artist_matches(artist, item_artist):
        score += 4
    return score


def lrclib_search(title: str, artist: str) -> list[dict[str, Any]]:
    params = {"track_name": title}
    if artist:
        params["artist_name"] = artist
    url = "https://lrclib.net/api/search?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=25) as response:
        data = json.loads(response.read().decode("utf-8"))
    return data if isinstance(data, list) else []


def choose_lrclib_hit(
    title: str,
    artist: str,
    hits: list[dict[str, Any]],
    **identity: Any,
) -> dict[str, Any] | None:
    hits = [item for item in hits if not item.get("instrumental") and eligible_candidate(
        title, artist, item.get("trackName", ""), item.get("artistName", ""), **identity,
    ) and choose_lyric_file(item.get("syncedLyrics"), item.get("plainLyrics"))]
    if not hits:
        return None
    return max(
        hits,
        key=lambda item: (
            score_text_match(
                title,
                artist,
                item.get("trackName", ""),
                item.get("artistName", ""),
            ),
            bool(item.get("syncedLyrics")),
            line_count(item.get("plainLyrics")),
            not bool(item.get("instrumental")),
        ),
    )


def _normalize_cookie(raw: str | None) -> str | None:
    value = (raw or "").strip()
    if not value:
        return None
    if value.lower().startswith("cookie:"):
        value = value.split(":", 1)[1].strip()
    if "=" not in value and len(value) > 32:
        return f"MUSIC_U={value}; os=pc"
    return value


def read_netease_cookie(cookie_file: Path | None = None) -> str | None:
    cookie = os.environ.get("NETEASE_COOKIE") or os.environ.get("MUSIC_U")
    if cookie:
        return _normalize_cookie(cookie)
    configured_file = os.environ.get("NETEASE_COOKIE_FILE")
    source = cookie_file or (Path(configured_file) if configured_file else None)
    if source is None and DEFAULT_COOKIE_FILE.is_file():
        source = DEFAULT_COOKIE_FILE
    if source and source.is_file():
        return _normalize_cookie(source.read_text(encoding="utf-8-sig"))
    return None


def netease_request(url: str, cookie: str | None) -> dict[str, Any]:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36"
        ),
        "Referer": "https://music.163.com/",
    }
    if cookie:
        headers["Cookie"] = cookie
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=25) as response:
        return json.loads(response.read().decode("utf-8"))


def netease_search(
    title: str,
    artist: str,
    cookie: str | None,
) -> list[dict[str, Any]]:
    keyword = f"{title} {artist}".strip()
    url = "https://music.163.com/api/search/get?" + urllib.parse.urlencode(
        {"s": keyword, "type": 1, "limit": 10}
    )
    data = netease_request(url, cookie)
    songs = data.get("result", {}).get("songs", [])
    return songs if isinstance(songs, list) else []


def netease_artists_text(song: dict[str, Any]) -> str:
    artists = song.get("artists") or song.get("ar") or []
    return "|".join(
        item.get("name", "") for item in artists if isinstance(item, dict)
    )


def netease_song_score(title: str, artist: str, song: dict[str, Any]) -> int:
    return score_text_match(
        title,
        artist,
        song.get("name", ""),
        netease_artists_text(song),
    )


def rank_netease_songs(
    title: str,
    artist: str,
    songs: list[dict[str, Any]],
    **identity: Any,
) -> list[dict[str, Any]]:
    return sorted(
        [song for song in songs if eligible_candidate(
            title, artist, song.get("name", ""), netease_artists_text(song), **identity,
        )],
        key=lambda song: (
            netease_song_score(title, artist, song),
            song.get("popularity") or song.get("score") or 0,
        ),
        reverse=True,
    )


def choose_netease_song(
    title: str,
    artist: str,
    songs: list[dict[str, Any]],
) -> dict[str, Any] | None:
    ranked = rank_netease_songs(title, artist, songs)
    return ranked[0] if ranked else None


def netease_lyrics(song_id: int, cookie: str | None) -> dict[str, Any]:
    url = "https://music.163.com/api/song/lyric?" + urllib.parse.urlencode(
        {"id": song_id, "lv": 1, "kv": 1, "tv": -1}
    )
    return netease_request(url, cookie)


def choose_lyric_file(
    synced: str | None,
    plain: str | None,
) -> tuple[str, str] | None:
    if synced and has_lrc_timestamps(synced):
        return "lrc", synced.strip()
    if plain and plain.strip():
        return "txt", plain.strip()
    if synced and synced.strip():
        text = re.sub(r"\[\d{2}:\d{2}(?:\.\d{1,3})?\]", "", synced).strip()
        return "txt", text
    return None


def save_single_lyrics_file(
    out_dir: Path,
    *,
    title: str,
    artist: str,
    source: str,
    synced: str | None,
    plain: str | None,
    metadata: dict[str, Any],
    translation_synced: str | None = None,
    translation_plain: str | None = None,
    translation_source: str | None = None,
) -> dict[str, Any]:
    chosen = choose_lyric_file(synced, plain)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = slugify(title)
    result = {
        "title": title,
        "artist": artist,
        "source": source,
        "status": "not_found",
        "file": None,
        "file_type": None,
        "translation_status": "not_found",
        "translation_file": None,
        "translation_file_type": None,
        "translation_source": None,
        "metadata": metadata,
    }
    if chosen is None:
        return result

    file_type, text = chosen
    lyric_path = out_dir / f"{stem}.{file_type}"
    write_text(lyric_path, text + "\n")
    result.update(
        {
            "status": "found",
            "file": str(lyric_path.resolve()),
            "file_type": file_type,
            "line_count": line_count(text),
        }
    )
    translated = choose_lyric_file(translation_synced, translation_plain)
    if translated is not None:
        translation_file_type, translation_text = translated
        translation_path = out_dir / f"{stem}.zh.{translation_file_type}"
        write_text(translation_path, translation_text + "\n")
        result.update(
            {
                "translation_status": "found",
                "translation_file": str(translation_path.resolve()),
                "translation_file_type": translation_file_type,
                "translation_source": translation_source or source,
                "translation_line_count": line_count(translation_text),
            }
        )
    return result


def fetch_one(
    title: str,
    artist: str,
    out_dir: Path,
    *,
    cookie_file: Path | None = None,
    title_aliases: list[str] | None = None,
    artist_aliases: list[str] | None = None,
    allow_short_version: bool = False,
) -> dict[str, Any]:
    query_log: list[dict[str, Any]] = []
    identity = {"title_aliases": title_aliases, "artist_aliases": artist_aliases,
                "allow_short_version": allow_short_version}
    if not identity_text(artist):
        return save_single_lyrics_file(
            out_dir, title=title, artist=artist, source="none", synced=None, plain=None,
            metadata={"query_log": [{"reason": "missing_work_artist", "needs_identity": True}]},
        )
    cookie = read_netease_cookie(cookie_file)
    netease_fallback: tuple[dict[str, Any], dict[str, Any]] | None = None
    visited: set[int] = set()
    for query in title_queries(title, title_aliases):
        try:
            songs = netease_search(query, artist, cookie)
            ranked = rank_netease_songs(title, artist, songs, **identity)
            query_log.append({"source": "netease_search", "query": query,
                              "artist": artist, "hits": len(songs), "eligible": len(ranked),
                              "cookie": bool(cookie)})
        except Exception as exc:
            query_log.append({"source": "netease_search", "query": query, "error": str(exc)})
            continue
        for song in ranked[:5]:
            if song.get("id") is None or int(song["id"]) in visited:
                continue
            visited.add(int(song["id"]))
            try:
                lyric_data = netease_lyrics(int(song["id"]), cookie)
            except Exception as exc:
                query_log.append({"source": "netease", "song_id": song["id"], "error": str(exc)})
                continue
            synced = (lyric_data.get("lrc") or {}).get("lyric")
            translated = (lyric_data.get("tlyric") or {}).get("lyric")
            if synced and has_lrc_timestamps(synced):
                if translated and translated.strip():
                    query_log.append(
                        {
                            "source": "netease",
                            "song_id": song.get("id"),
                            "bilingual": True,
                        }
                    )
                    return save_single_lyrics_file(
                        out_dir,
                        title=title,
                        artist=artist,
                        source="netease",
                        synced=synced,
                        plain=synced,
                        translation_synced=translated,
                        translation_plain=translated,
                        translation_source="netease",
                        metadata={
                            "hit": {
                                "id": song.get("id"),
                                "name": song.get("name"),
                                "artists": netease_artists_text(song),
                            },
                            "query_log": query_log,
                        },
                    )
                if netease_fallback is None:
                    netease_fallback = (song, lyric_data)
                query_log.append(
                    {
                        "source": "netease",
                        "song_id": song.get("id"),
                        "bilingual": False,
                    }
                )
            else:
                query_log.append(
                    {
                        "source": "netease",
                        "song_id": song.get("id"),
                        "fallback": "no_synced_lrc",
                    }
                )
    if netease_fallback is not None:
        song, lyric_data = netease_fallback
        synced = (lyric_data.get("lrc") or {}).get("lyric")
        return save_single_lyrics_file(
            out_dir,
            title=title,
            artist=artist,
            source="netease",
            synced=synced,
            plain=synced,
            metadata={
                "hit": {
                    "id": song.get("id"),
                    "name": song.get("name"),
                    "artists": netease_artists_text(song),
                },
                "query_log": query_log,
            },
        )

    for query in title_queries(title, title_aliases):
        try:
            hits = lrclib_search(query, artist)
            query_log.append({"source": "lrclib", "query": query, "hits": len(hits)})
            hit = choose_lrclib_hit(title, artist, hits, **identity)
            if not hit:
                continue
            return save_single_lyrics_file(
                out_dir,
                title=title,
                artist=artist,
                source="lrclib",
                synced=hit.get("syncedLyrics"),
                plain=hit.get("plainLyrics"),
                metadata={
                    "hit": {
                        key: hit.get(key)
                        for key in (
                            "id",
                            "trackName",
                            "artistName",
                            "albumName",
                            "duration",
                        )
                    },
                    "query_log": query_log,
                },
            )
        except Exception as exc:
            query_log.append({"source": "lrclib", "query": query, "error": str(exc)})

    return save_single_lyrics_file(
        out_dir,
        title=title,
        artist=artist,
        source="none",
        synced=None,
        plain=None,
        metadata={"query_log": query_log},
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "优先获取网易原文LRC与tlyric，原译分离保存；"
            "网易无可用原文时回退LRCLIB"
        )
    )
    parser.add_argument("--title", required=True)
    parser.add_argument("--artist", default="")
    parser.add_argument("--title-alias", action="append", default=[])
    parser.add_argument("--artist-alias", action="append", default=[])
    parser.add_argument("--allow-short-version", action="store_true")
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--netease-cookie-file", type=Path)
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result = fetch_one(
        args.title,
        args.artist,
        args.out_dir,
        cookie_file=args.netease_cookie_file,
        title_aliases=args.title_alias,
        artist_aliases=args.artist_alias,
        allow_short_version=args.allow_short_version,
    )
    write_json(args.out_dir / f"{slugify(args.title)}.lookup.json", result)
    state = result["file_type"] if result["status"] == "found" else "missing"
    bilingual = (
        "bilingual"
        if result.get("translation_status") == "found"
        else "original-only"
    )
    print(
        f"{args.title}: {state}, {bilingual} via {result['source']} -> "
        f"{result.get('file') or args.out_dir}"
    )
    time.sleep(0.05)
    return 0 if result["status"] == "found" else 1


if __name__ == "__main__":
    raise SystemExit(main())
