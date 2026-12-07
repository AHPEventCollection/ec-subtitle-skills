from __future__ import annotations

import csv
import json
import os
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chinese_source import record_chinese_source
from common import VERSION, ensure_workspace, read_required_text, write_text


DEFAULT_COOKIE_FILE = Path.home() / ".codex" / "secrets" / "netease.cookie.txt"
USER_AGENT = f"music-video-subtitle/{VERSION}"
LRC_TAG = re.compile(
    r"\[(?P<minute>\d{2,3}):(?P<second>\d{2})(?:[.:](?P<fraction>\d{1,3}))?\]"
)
LRC_LINE = re.compile(
    r"^(?P<tags>(?:\[\d{2,3}:\d{2}(?:[.:]\d{1,3})?\])+)(?P<text>.*)$"
)
LYRICS_TRANSLATION_FIELDS = ("line", "original", "chinese")
DASH_VARIANTS = re.compile(r"[\u2010\u2011\u2012\u2013\u2014\u2015\u2212\uff0d]")
TRACK_NUMBER = re.compile(r"^\s*\d{1,3}\s*[.．、]\s*(?=[^\d\s])")
METADATA = re.compile(
    r"^(作词|作曲|编曲|制作人|翻译|混音(?:工程师|师)?|母带(?:工程师|处理)?|录音(?:工程师|师)?|出品|发行|吉他|贝斯|鼓|"
    r"詞|曲|編曲|プロデューサー|Lyrics|Composer|Arranger|Producer|Vocal)\b",
    re.IGNORECASE,
)
SECTION_LABEL = re.compile(
    r"^(?:【|\[)(?:\d*[A-C](?:メロ)?|\d*サビ|落ちサビ|大サビ|ラスサビ|"
    r"(?:verse|chorus|bridge|intro|outro|interlude)(?:\s*\d+)?)(?:】|\])$",
    re.IGNORECASE,
)
LRC_METADATA = re.compile(r"^\[(?:ar|ti|al|by|offset|length|re|ve):.*\]$", re.IGNORECASE)


@dataclass(frozen=True)
class TimedLine:
    timestamp: int
    text: str


@dataclass(frozen=True)
class Candidate:
    song: dict[str, Any]
    original: str | None
    translation: str | None
    match_score: int
    lyric_lines: int
    translated_lines: int
    coverage: float
    missing_timestamps: tuple[int, ...]
    title_hit: bool = True
    title_exact: bool = True


def _parse_tag_ms(match: re.Match[str]) -> int:
    fraction = match.group("fraction") or ""
    milliseconds = int(fraction.ljust(3, "0")[:3]) if fraction else 0
    return (
        int(match.group("minute")) * 60 + int(match.group("second"))
    ) * 1000 + milliseconds


def parse_lrc(value: str | None) -> list[TimedLine]:
    lines: list[TimedLine] = []
    for raw_line in (value or "").splitlines():
        match = LRC_LINE.match(raw_line.strip().lstrip("\ufeff"))
        if not match:
            continue
        text = match.group("text").strip()
        if not text:
            continue
        for tag in LRC_TAG.finditer(match.group("tags")):
            lines.append(TimedLine(_parse_tag_ms(tag), text))
    return lines


def is_metadata(text: str) -> bool:
    text = text.strip()
    return bool(METADATA.match(text) or SECTION_LABEL.fullmatch(text) or LRC_METADATA.fullmatch(text))


def lyric_text(value: str | None) -> list[str]:
    """Read lyric text with or without timestamps; never invent timing."""
    lines: list[str] = []
    for raw_line in (value or "").splitlines():
        text = raw_line.strip().lstrip("\ufeff")
        match = LRC_LINE.match(text)
        if match:
            text = match.group("text").strip()
        if text and not is_metadata(text):
            lines.append(text)
    return lines


def has_complete_timing(value: str | None) -> bool:
    texts = lyric_text(value)
    return bool(texts) and len(lyric_lines(value)) == len(texts)


def lyric_response_status(value: str | None) -> str:
    if not (value or "").strip():
        return "本次接口未返回原文"
    if not lyric_text(value):
        return "接口有内容但未识别正文，需核对原始字段"
    if has_complete_timing(value):
        return "正文有完整时间标签"
    return "正文含无时间标签行，待对齐"


def is_ascii_chant(text: str) -> bool:
    # Short English lyrics are still lyrics, not automatically untranslated chants.
    tokens = re.findall(r"[a-z]+", text.casefold())
    remainder = re.sub(r"[a-z\s♪♫~～!！?？.,，。'\"()（）-]", "", text.casefold())
    return not remainder and bool(tokens) and all(
        re.fullmatch(r"(?:o+h+|a+h+|ooh+|wo[oa]+h?|ye[as]+h?|hey|la+|na+|ha+|hm+|mm+)", token)
        for token in tokens
    )


def lyric_lines(value: str | None) -> list[TimedLine]:
    return [line for line in parse_lrc(value) if not is_metadata(line.text)]


def _nearest_timestamp(
    target: int, timestamps: set[int], tolerance_ms: int = 350
) -> int | None:
    candidates = [value for value in timestamps if abs(value - target) <= tolerance_ms]
    return (
        min(candidates, key=lambda value: abs(value - target)) if candidates else None
    )


def translation_coverage(
    original: str | None,
    translation: str | None,
) -> tuple[float, tuple[int, ...], int, int]:
    originals = lyric_lines(original)
    translations = lyric_lines(translation)
    original_count = len(lyric_text(original))
    translated_count = len(lyric_text(translation))
    if not has_complete_timing(original):
        return 0.0, (), original_count, translated_count
    if translated_count and not has_complete_timing(translation):
        return 0.0, (), original_count, translated_count
    translated_timestamps = {line.timestamp for line in translations}
    missing = [
        line.timestamp
        for line in originals
        if not is_ascii_chant(line.text)
        and _nearest_timestamp(line.timestamp, translated_timestamps) is None
    ]
    required = len([line for line in originals if not is_ascii_chant(line.text)])
    covered = required - len(missing)
    coverage = covered / required if required else 0.0
    return coverage, tuple(missing), original_count, translated_count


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
    configured = os.environ.get("NETEASE_COOKIE_FILE")
    source = cookie_file or (Path(configured) if configured else DEFAULT_COOKIE_FILE)
    if source.is_file():
        return _normalize_cookie(source.read_text(encoding="utf-8-sig"))
    return None


def netease_request(url: str, cookie: str | None) -> dict[str, Any]:
    headers = {
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"),
        "Referer": "https://music.163.com/",
    }
    if cookie:
        headers["Cookie"] = cookie
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=25) as response:
        return json.loads(response.read().decode("utf-8"))


def netease_search(title: str, artist: str, cookie: str | None) -> list[dict[str, Any]]:
    keyword = f"{title} {artist}".strip()
    url = "https://music.163.com/api/search/get?" + urllib.parse.urlencode(
        {"s": keyword, "type": 1, "limit": 10}
    )
    data = netease_request(url, cookie)
    songs = data.get("result", {}).get("songs", [])
    return songs if isinstance(songs, list) else []


def netease_lyrics(song_id: int, cookie: str | None) -> dict[str, Any]:
    url = "https://music.163.com/api/song/lyric?" + urllib.parse.urlencode(
        {"id": song_id, "lv": 1, "kv": 1, "tv": -1}
    )
    return netease_request(url, cookie)


def artists_text(song: dict[str, Any]) -> str:
    artists = song.get("artists") or song.get("ar") or []
    return "|".join(item.get("name", "") for item in artists if isinstance(item, dict))


def _title_hit(title: str, song: dict[str, Any]) -> bool:
    query_title = title.casefold().strip()
    hit_title = str(song.get("name", "")).casefold().strip()
    if not query_title or not hit_title:
        return False
    return query_title == hit_title or query_title in hit_title or hit_title in query_title


def _match_score(title: str, artist: str, song: dict[str, Any]) -> int:
    query_title = title.casefold().strip()
    query_artist = artist.casefold().strip()
    hit_title = str(song.get("name", "")).casefold().strip()
    hit_artist = artists_text(song).casefold()
    score = 0
    if query_title == hit_title:
        score += 8
    elif query_title and (query_title in hit_title or hit_title in query_title):
        score += 4
    if query_artist and query_artist in hit_artist:
        score += 4
    return score


def inspect_candidates(
    title: str,
    artist: str,
    cookie: str | None,
) -> list[Candidate]:
    songs = sorted(
        netease_search(title, artist, cookie),
        key=lambda song: (
            _match_score(title, artist, song),
            song.get("popularity") or song.get("score") or 0,
        ),
        reverse=True,
    )[:5]
    candidates: list[Candidate] = []
    for song in songs:
        if song.get("id") is None:
            continue
        data = netease_lyrics(int(song["id"]), cookie)
        if data.get("code", 200) != 200:
            raise RuntimeError(f"网易云歌词接口失败（歌曲ID {song['id']}，code={data.get('code')}），不能判为无歌词")
        original = (data.get("lrc") or {}).get("lyric")
        translation = (data.get("tlyric") or {}).get("lyric")
        if any(value is not None and not isinstance(value, str) for value in (original, translation)):
            raise ValueError(f"网易云歌词字段格式异常（歌曲ID {song['id']}），不能判为无歌词")
        coverage, missing, originals, translations = translation_coverage(
            original, translation
        )
        candidates.append(
            Candidate(
                song=song,
                original=original,
                translation=translation,
                match_score=_match_score(title, artist, song),
                title_hit=_title_hit(title, song),
                title_exact=title.casefold().strip() == str(song.get("name", "")).casefold().strip(),
                lyric_lines=originals,
                translated_lines=translations,
                coverage=coverage,
                missing_timestamps=missing,
            )
        )
    return candidates


def choose_candidate(candidates: list[Candidate]) -> Candidate | None:
    matching = [
        candidate
        for candidate in candidates
        if candidate.title_hit and candidate.match_score >= 8
    ]
    if not matching:
        return None
    exact = [candidate for candidate in matching if candidate.title_exact]
    matching = exact or matching
    # Establish identity before filtering for lyric availability or translation.
    best_match = max(candidate.match_score for candidate in matching)
    plausible = [
        candidate
        for candidate in matching
        if candidate.match_score >= best_match - 2 and candidate.lyric_lines > 0
    ]
    if not plausible:
        return None
    return max(
        plausible,
        key=lambda candidate: (
            candidate.coverage == 1.0,
            candidate.coverage,
            candidate.match_score,
            candidate.lyric_lines,
            candidate.song.get("popularity") or candidate.song.get("score") or 0,
        ),
    )


def _timestamp_text(timestamp: int) -> str:
    minutes, remainder = divmod(timestamp, 60000)
    seconds = remainder / 1000
    return f"{minutes:02d}:{seconds:05.2f}"


def write_fallback_search_plan(title: str, artist: str, out_dir: Path) -> Path:
    utaten_query = urllib.parse.quote(f'site:utaten.com/lyric/ "{title}" "{artist}"')
    tunecore_query = urllib.parse.quote(f'site:linkco.re "{title}" "{artist}" lyrics')
    path = out_dir / "fallback-search.md"
    write_text(
        path,
        "\n".join(
            [
                "# 歌词固定回退搜索",
                "",
                f"- 歌曲　{title}",
                f"- 艺人　{artist}",
                "- 触发原因　网易云前5个候选没有歌曲匹配且可用的歌词正文",
                "- 回退站点　UtaTen、TuneCore Japan",
                "",
                "## 搜索顺序",
                "",
                "1. [UtaTen站内搜索](https://utaten.com/search)先用艺人名加完整歌名",
                f"2. [UtaTen精确站点搜索](https://www.google.com/search?q={utaten_query})仍无结果时改用完整歌名，再用可辨识首句",
                f"3. [TuneCore Japan精确站点搜索](https://www.google.com/search?q={tunecore_query})核对艺人页或发行页中的Lyrics",
                "",
                "## 采用门槛",
                "",
                "- 页面标题、艺人和歌曲名必须相互匹配",
                "- 必须能看到完整日文歌词正文，只有搜索摘要时不得采用",
                "- 保存采用URL和检索日期，来源不明的转载页不得作为正文真相源",
                "- 回退站点只补正文，不把网页时间或LRC时间轴送入SOFA",
                "- 中文缺失时单独翻译并人工复对，不用ASR改写歌词",
                "",
            ]
        ),
    )
    return path


def fetch_netease_bilingual(
    title: str,
    artist: str,
    out_dir: Path,
    *,
    cookie_file: Path | None = None,
) -> Candidate:
    cookie = read_netease_cookie(cookie_file)
    candidates = inspect_candidates(title, artist, cookie)
    chosen = choose_candidate(candidates)
    out_dir.mkdir(parents=True, exist_ok=True)
    report = out_dir / "lookup.md"
    rows = [
        "|候选|艺人|匹配分|原文行|中文行|中文覆盖|接口原文字符|带时间原文行|原文状态|",
        "|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for candidate in candidates:
        song_id = candidate.song.get("id")
        name = candidate.song.get("name", "")
        coverage_text = (
            f"{candidate.coverage:.1%}"
            if has_complete_timing(candidate.original)
            and (not candidate.translation or has_complete_timing(candidate.translation))
            else "未核验"
        )
        rows.append(
            f"|[{name}](https://music.163.com/song?id={song_id})|"
            f"{artists_text(candidate.song)}|{candidate.match_score}|"
            f"{candidate.lyric_lines}|{candidate.translated_lines}|"
            f"{coverage_text}|{len(candidate.original or '')}|"
            f"{len(lyric_lines(candidate.original))}|{lyric_response_status(candidate.original)}|"
        )
    if chosen is None:
        write_text(
            report,
            "\n".join(
                [
                    "# 网易云歌词查询",
                    "",
                    f"- 歌曲　{title}",
                    f"- 艺人　{artist}",
                    "- 结果　没有找到歌曲匹配且可用的歌词正文",
                    "",
                    *rows,
                    "",
                ]
            ),
        )
        fallback = write_fallback_search_plan(title, artist, out_dir)
        raise LookupError(
            f"网易云前5个候选没有歌曲匹配且可用的歌词正文，按固定双站方案继续：{fallback}"
        )
    original = (chosen.original or "").strip()
    translation = (chosen.translation or "").strip()
    write_text(out_dir / "original.lrc", original + "\n")
    if translation:
        write_text(out_dir / "chinese.lrc", translation + "\n")
    missing = "、".join(_timestamp_text(value) for value in chosen.missing_timestamps)
    timed = has_complete_timing(original)
    coverage_verified = timed and (not translation or has_complete_timing(translation))
    chosen_id = chosen.song.get("id")
    write_text(
        report,
        "\n".join(
            [
                "# 网易云歌词查询",
                "",
                f"- 歌曲　{title}",
                f"- 艺人　{artist}",
                f"- 采用　[{chosen.song.get('name', '')}](https://music.163.com/song?id={chosen_id})",
                f"- 网易云艺人　{artists_text(chosen.song)}",
                f"- 原文格式　{'完整时间标签' if timed else '含无时间标签正文，待对齐'}",
                f"- 中文覆盖　{format(chosen.coverage, '.1%') if coverage_verified else '未核验，不能按时间匹配'}",
                f"- 中文正文　{'已获取，仍需核对' if translation else '接口未提供'}",
                f"- 缺译时间　{(missing or '无') if coverage_verified else '不适用，尚无完整时间对应'}",
                "",
                "## 前5个候选",
                "",
                *rows,
                "",
                "网易云歌词原样保存，不为纯文本伪造时间。正式采用前仍需对照MV实际演唱，确认改词、重复、语气词和尾句",
                "",
            ]
        ),
    )
    return chosen


def fetch_for_workspace(
    mv_dir: Path,
    cookie_file: Path | None = None,
) -> Candidate:
    title = clean_workspace_title(
        read_required_text(mv_dir / "source" / "title.txt", "歌曲名")
    )
    artist = clean_workspace_artist(
        read_required_text(mv_dir / "source" / "artist.txt", "艺人名")
    )
    return fetch_netease_bilingual(
        title,
        artist,
        mv_dir / "lyrics",
        cookie_file=cookie_file,
    )


def clean_workspace_title(title: str) -> str:
    value = DASH_VARIANTS.sub("-", title.strip())
    quoted = re.fullmatch(
        r'.*?[「『](.+?)[」』]\s*(?:(?:Full\s*Ver\.?|Official(?:\s+Music)?\s*Video|Official\s*MV|Music\s*Video|MV)\s*)?',
        value, flags=re.IGNORECASE,
    )
    if quoted:
        return quoted.group(1).strip()
    if " - " in value:
        prefix, remainder = value.split(" - ", 1)
        if remainder and len(prefix) <= 40:
            value = remainder
    if " / " in value:
        prefix, remainder = value.split(" / ", 1)
        if remainder and len(prefix) <= 40:
            value = remainder
    value = TRACK_NUMBER.sub("", value, count=1)
    value = re.split(r"\s+-?\s*from\s+", value, maxsplit=1, flags=re.IGNORECASE)[0]
    value = re.sub(
        r"\s*[\[(（【].*?(official|music\s*video|mv|live).*?[\])）】].*$",
        "",
        value,
        flags=re.IGNORECASE,
    )
    return value.strip() or title.strip()


def clean_workspace_artist(artist: str) -> str:
    value = re.sub(
        r"\s*(?:公式(?:YouTube)?チャンネル|Official\s+(?:YouTube\s+)?Channel|\s+-\s+Topic)\s*$",
        "", artist.strip(), flags=re.IGNORECASE,
    )
    return value.strip() or artist.strip()


def _write_translation_rows(path: Path, rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=LYRICS_TRANSLATION_FIELDS,
            delimiter="\t",
        )
        writer.writeheader()
        writer.writerows(rows)


def read_lyrics_translation(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        raise FileNotFoundError(f"缺少本地待译表：{path}")
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        if not reader.fieldnames or not set(LYRICS_TRANSLATION_FIELDS).issubset(
            reader.fieldnames
        ):
            raise ValueError(f"本地待译表缺少必需列（line/original/chinese）：{path}")
        return [
            {
                "line": (row.get("line") or "").strip(),
                "original": (row.get("original") or "").strip(),
                "chinese": (row.get("chinese") or "").strip(),
            }
            for row in reader
            if any((row.get(field) or "").strip() for field in LYRICS_TRANSLATION_FIELDS)
        ]


def _prefill_chinese_lines(
    raw_original: str,
    originals: list[str],
    chinese_path: Path,
) -> list[str]:
    prefilled = [""] * len(originals)
    if not chinese_path.is_file():
        return prefilled
    raw_chinese = chinese_path.read_text(encoding="utf-8-sig")
    if has_complete_timing(raw_original) and has_complete_timing(raw_chinese):
        timed_originals = lyric_lines(raw_original)
        timed_chinese = lyric_lines(raw_chinese)
        by_time = {line.timestamp: line.text for line in timed_chinese}
        timestamps = set(by_time)
        for index, line in enumerate(timed_originals):
            matched = _nearest_timestamp(line.timestamp, timestamps)
            if matched is not None:
                prefilled[index] = by_time[matched]
        return prefilled
    plain_chinese = lyric_text(raw_chinese)
    if len(plain_chinese) == len(originals):
        return plain_chinese
    return prefilled


def prepare_lyrics_translation(
    mv_dir: Path,
    *,
    original_path: Path | None = None,
    overwrite: bool = False,
) -> Path:
    """Materialize a timestamp-free local TSV worksheet from lyrics/original.lrc."""
    mv_dir = ensure_workspace(mv_dir)
    lyrics_dir = mv_dir / "lyrics"
    source = original_path.resolve() if original_path else lyrics_dir / "original.lrc"
    if not source.is_file():
        raise FileNotFoundError(f"缺少歌词原文文件：{source}")
    raw_original = source.read_text(encoding="utf-8-sig")
    originals = lyric_text(raw_original)
    if not originals:
        raise ValueError(f"歌词原文没有可用正文行：{source}")
    target = lyrics_dir / "translation.tsv"
    if target.is_file() and not overwrite:
        existing = read_lyrics_translation(target)
        if [row["original"] for row in existing] == originals:
            return target
        raise FileExistsError(
            f"已有本地待译表且原文已变化，请先核对或传入--overwrite：{target}"
        )
    netease_backup = lyrics_dir / "netease-chinese.orig.lrc"
    chinese_source_file = (
        netease_backup if netease_backup.is_file() else lyrics_dir / "chinese.lrc"
    )
    prefilled = _prefill_chinese_lines(raw_original, originals, chinese_source_file)
    rows = [
        {"line": str(index), "original": original, "chinese": chinese}
        for index, (original, chinese) in enumerate(
            zip(originals, prefilled, strict=True), start=1
        )
    ]
    _write_translation_rows(target, rows)
    return target


def apply_lyrics_translation(
    mv_dir: Path,
    *,
    translation_model: str | None = None,
    translations: Path | None = None,
    source_kind: str | None = None,
    channel: str | None = None,
    allow_original_edit: bool = False,
) -> Path:
    """Validate lyrics/translation.tsv, write timestamp-free chinese.lrc, and record source."""
    mv_dir = ensure_workspace(mv_dir)
    lyrics_dir = mv_dir / "lyrics"
    table_path = translations.resolve() if translations else lyrics_dir / "translation.tsv"
    rows = read_lyrics_translation(table_path)
    if not rows:
        raise ValueError(f"本地待译表为空：{table_path}")
    original_file = lyrics_dir / "original.lrc"
    expected_originals: list[str] | None = None
    if original_file.is_file():
        expected_originals = lyric_text(original_file.read_text(encoding="utf-8-sig"))
        if not allow_original_edit and len(rows) != len(expected_originals):
            raise ValueError(
                f"待译表行数（{len(rows)}）与original.lrc正文行数（{len(expected_originals)}）不一致"
            )
    cleaned_rows: list[dict[str, str]] = []
    for index, row in enumerate(rows, start=1):
        if row["line"] != str(index):
            raise ValueError(f"待译表第{index}行行号非法：{row['line']}")
        original = row["original"]
        chinese = row["chinese"]
        if not original:
            raise ValueError(f"待译表第{index}行缺少原文")
        if LRC_TAG.search(original):
            raise ValueError(f"待译表第{index}行原文包含LRC时间标签，应保持纯文本")
        if (
            expected_originals is not None
            and not allow_original_edit
            and original != expected_originals[index - 1]
        ):
            raise ValueError(f"待译表第{index}行原文与original.lrc不一致")
        if not chinese:
            raise ValueError(f"待译表第{index}行缺少中文翻译")
        if LRC_TAG.search(chinese):
            raise ValueError(
                f"待译表第{index}行中文包含LRC时间标签，不得沿用录音室LRC时间轴"
            )
        cleaned_rows.append({"line": str(index), "original": original, "chinese": chinese})

    canonical_table = lyrics_dir / "translation.tsv"
    _write_translation_rows(canonical_table, cleaned_rows)

    chinese_file = lyrics_dir / "chinese.lrc"
    netease_backup = lyrics_dir / "netease-chinese.orig.lrc"
    if chinese_file.is_file() and not netease_backup.is_file():
        existing_chinese = chinese_file.read_text(encoding="utf-8-sig")
        if LRC_TAG.search(existing_chinese):
            write_text(netease_backup, existing_chinese)

    netease_reference_lines: list[str] = []
    if original_file.is_file() and netease_backup.is_file():
        raw_original = original_file.read_text(encoding="utf-8-sig")
        netease_reference_lines = _prefill_chinese_lines(
            raw_original,
            [row["original"] for row in cleaned_rows],
            netease_backup,
        )
    netease_used = sum(
        bool(ref) and row["chinese"].strip() == ref.strip()
        for row, ref in zip(cleaned_rows, netease_reference_lines)
    )

    if not original_file.is_file():
        write_text(
            original_file,
            "\n".join(row["original"] for row in cleaned_rows) + "\n",
        )
    # Write clean, timestamp-free Chinese lines so downstream alignment never inherits studio LRC timing.
    write_text(
        chinese_file,
        "\n".join(row["chinese"] for row in cleaned_rows) + "\n",
    )

    model_name = (translation_model or "").strip() or None
    if source_kind:
        record_chinese_source(mv_dir, source_kind, model=model_name, channel=channel)
    elif channel:
        record_chinese_source(mv_dir, "channel", channel=channel)
    elif netease_used == len(cleaned_rows) and netease_used > 0 and not model_name:
        record_chinese_source(mv_dir, "netease")
    elif model_name:
        kind = "hybrid" if netease_used > 0 else "translation-model"
        record_chinese_source(mv_dir, kind, model=model_name)
    else:
        raise ValueError(
            "缺少中文歌词来源，请传入--translation-model <实际模型名>，或通过--source-kind/--channel指定外部渠道"
        )

    production_model = mv_dir / "subtitle" / "production-model.txt"
    if model_name and not production_model.is_file():
        write_text(production_model, model_name + "\n")
    return chinese_file
