"""Propose song, MC and gap boundaries from the concert transcript, lyrics and loudness.

Everything written here is a candidate with its evidence attached. A song is located by
where its known lyric lines turn up in the transcript; when the lyrics are a timed LRC,
the lines must also agree on one offset between track time and concert time, which is
what separates a real match from a chance resemblance. Speech between songs becomes an
MC candidate, and whatever is left over is listed as a gap that still has to be named.
The result never replaces checking the boundaries against the audio and picture.
"""
from __future__ import annotations

import argparse
import math
import re
import subprocess
import unicodedata
from pathlib import Path
from statistics import median
from typing import Any

from common import (
    CANDIDATE_BOUNDARY_MARK,
    VERSION,
    console_version,
    ensure_audio_path,
    load_lyric_rows,
    read_json,
    resolve_binary,
    write_json,
)
from lyrics_source import fetch_one, slugify
from transcribe import concert_transcript_path

ENVELOPE_STEP = 0.5
UNTIMED_SONG_SECONDS = 360.0
OFFSET_SPREAD = 10.0
# Timed lyrics may match loosely because agreeing on one offset removes chance matches
LINE_HIT_TIMED = 0.4
LINE_HIT_UNTIMED = 0.5
SPEECH_BELOW_MUSIC_DB = 3.0
MIN_LINE_CHARS = 6
MIN_ANCHOR_LINES = 4
MC_MIN_SECONDS = 25.0
MC_MIN_CHARS = 60
MC_JOIN_GAP = 20.0
SHORT_INTERVAL = 45.0
_RUBY = re.compile(r"(?<=[一-鿿])[(（][ぁ-ゖァ-ヶー]+[)）]")
_STAMP = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
# Phrases Whisper invents over music and applause; they are never evidence of speech
_HALLUCINATION = re.compile(
    r"ご視聴|おめでとうございます|お疲れ様でした|初音ミク|チャンネル登録|BGM|拍手|エンディング|字幕"
    r"|早送り|Instagram|Twitter")


def norm(text: str) -> str:
    text = _RUBY.sub("", unicodedata.normalize("NFKC", text))
    return "".join(char.lower() for char in text if char.isalnum())


def bigrams(text: str) -> set[str]:
    return {text[index:index + 2] for index in range(len(text) - 1)}


def usable(segment: dict[str, Any]) -> bool:
    text = norm(str(segment.get("text", "")))
    if not text or _HALLUCINATION.search(str(segment["text"])):
        return False
    # A looped phrase repeats the same few bigrams; real speech of that length does not
    return len(text) < 24 or len(bigrams(text)) / (len(text) - 1) >= 0.45


def stamp_seconds(stamp: str | None) -> float | None:
    match = _STAMP.match(stamp or "")
    if not match:
        return None
    fraction = match.group(3) or "0"
    return int(match.group(1)) * 60 + int(match.group(2)) + int(fraction) / 10 ** len(fraction)


def read_setlist(path: Path) -> list[str]:
    titles = []
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        title = re.sub(r"^\s*(?:M?\d+[.)、:：]?|EN\d*[.)、:：]?)\s+", "", raw.strip())
        if title and not title.startswith("#"):
            titles.append(title)
    return titles


def known_lyrics(
    title: str, artist: str, lyrics_dir: Path, offline: bool, cookie_file: Path | None = None,
) -> dict[str, Any]:
    """Reuse a lookup already on disk; otherwise ask the same source the Manifest would."""
    record_path = lyrics_dir / f"{slugify(title)}.lookup.json"
    record = read_json(record_path) if record_path.is_file() else None
    if record is None and not offline:
        record = fetch_one(title, artist, lyrics_dir, cookie_file=cookie_file)
        write_json(record_path, record)
    record = record or {}
    found = {key: record.get(key) for key in ("file", "translation_file")}
    found = {key: value if value and Path(value).is_file() else None for key, value in found.items()}
    # The Manifest keeps where each text came from, so the candidate carries it forward
    found["source"] = record.get("source") if found["file"] else None
    found["translation_source"] = record.get("translation_source") if found["translation_file"] else None
    return found


def loudness_envelope(audio: Path, ffmpeg: Path) -> list[float]:
    """RMS in dB per half second, decoded at a low rate because only the contour matters."""
    rate = 2000
    raw = subprocess.run(
        [str(ffmpeg), "-nostdin", "-v", "error", "-i", str(audio), "-ac", "1", "-ar", str(rate),
         "-f", "s16le", "-"], check=True, capture_output=True).stdout
    samples = memoryview(raw[:len(raw) // 2 * 2]).cast("h")
    size = int(rate * ENVELOPE_STEP)
    levels = []
    for start in range(0, len(samples) - size + 1, size):
        mean_square = sum(value * value for value in samples[start:start + size]) / size
        levels.append(10 * math.log10(mean_square / 32768 ** 2) if mean_square else -96.0)
    return levels


def valley(envelope: list[float], start: float, end: float) -> dict[str, float] | None:
    """Quietest two seconds between two times, and how far it sits below its surroundings."""
    low, high = max(0, int(start / ENVELOPE_STEP)), min(len(envelope), int(end / ENVELOPE_STEP))
    width = int(2 / ENVELOPE_STEP)
    if high - low < width:
        return None
    best = min(range(low, high - width + 1), key=lambda index: sum(envelope[index:index + width]))
    level = sum(envelope[best:best + width]) / width
    return {"time": round((best + width / 2) * ENVELOPE_STEP, 1),
            "depth_db": round(median(envelope[low:high]) - level, 1)}


def _distinct(hits: list[dict[str, Any]]) -> int:
    return len({hit["line"] for hit in hits})


def locate_song(
    rows: list[tuple[float | None, str]],
    windows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Up to three places where this song's lyric lines are heard, best supported first."""
    wanted = [(index, stamp, bigrams(norm(text))) for index, (stamp, text) in enumerate(rows)
              if len(norm(text)) >= MIN_LINE_CHARS]
    timed = bool(wanted) and all(stamp is not None for _, stamp, _ in wanted)
    threshold = LINE_HIT_TIMED if timed else LINE_HIT_UNTIMED
    hits = [{"line": index, "stamp": stamp, "start": window["start"], "end": window["end"]}
            for window in windows for index, stamp, grams in wanted
            if len(grams & window["grams"]) / len(grams) >= threshold]
    key = (lambda hit: hit["start"] - hit["stamp"]) if timed else (lambda hit: hit["start"])
    spread = OFFSET_SPREAD if timed else UNTIMED_SONG_SECONDS
    hits.sort(key=key)
    clusters: list[dict[str, Any]] = []
    for _ in range(3):
        free = [hit for hit in hits
                if not any(abs(key(hit) - cluster["key"]) <= spread for cluster in clusters)]
        best: list[dict[str, Any]] = []
        for first, hit in enumerate(free):
            group = [other for other in free[first:] if key(other) - key(hit) <= spread]
            if _distinct(group) > _distinct(best):
                best = group
        if _distinct(best) < MIN_ANCHOR_LINES:
            break
        cluster = {"key": median(key(hit) for hit in best), "anchor_lines": _distinct(best),
                   "lyric_lines": len(wanted)}
        if timed:
            # One offset maps the whole LRC onto the concert, including lines never matched
            stamps = [stamp for _, stamp, _ in wanted]
            cluster.update(track_start=cluster["key"], start=cluster["key"] + min(stamps),
                           end=cluster["key"] + max(stamps) + 6)
        else:
            cluster.update(start=best[0]["start"], end=max(hit["end"] for hit in best))
        clusters.append(cluster)
    return clusters


def order_clusters(candidates: list[list[dict[str, Any]]]) -> list[dict[str, Any] | None]:
    """Pick one cluster per song so the songs run in setlist order with the most anchors."""
    states: list[tuple[int, float, list[dict[str, Any] | None]]] = [(0, -math.inf, [])]
    for clusters in candidates:
        grown = [(score, end, [*chosen, None]) for score, end, chosen in states]
        for cluster in clusters:
            for score, end, chosen in states:
                if cluster["start"] >= end - 5:
                    grown.append((score + cluster["anchor_lines"], cluster["end"],
                                  [*chosen, cluster]))
        # Keep only non-dominated states: more anchors, or the same anchors ending earlier
        states = []
        for state in sorted(grown, key=lambda item: (-item[0], item[1])):
            if not any(kept[1] <= state[1] for kept in states):
                states.append(state)
    return max(states, key=lambda item: item[0])[2]


def mean_level(envelope: list[float], start: float, end: float) -> float:
    low = int(start / ENVELOPE_STEP)
    level = envelope[low:max(int(end / ENVELOPE_STEP), low + 1)] or [-96.0]
    return sum(level) / len(level)


def speech_runs(
    segments: list[dict[str, Any]], start: float, end: float,
    envelope: list[float], music_level: float | None,
) -> list[dict[str, Any]]:
    """Talk is quieter than the band; text heard at full band level is singing, not an MC."""
    rows = [segment for segment in segments
            if start <= segment["start"] and segment["end"] <= end and usable(segment)
            and (music_level is None or mean_level(envelope, segment["start"], segment["end"])
                 <= music_level - SPEECH_BELOW_MUSIC_DB)]
    runs: list[list[dict[str, Any]]] = []
    for row in rows:
        if runs and row["start"] - runs[-1][-1]["end"] <= MC_JOIN_GAP:
            runs[-1].append(row)
        else:
            runs.append([row])
    return [{"start": run[0]["start"], "end": run[-1]["end"],
             "chars": sum(len(norm(row["text"])) for row in run),
             "sample": " ".join(row["text"].strip() for row in run[:3])[:80]}
            for run in runs
            if (len(run) > 1 or len(re.findall(r"[^。！？!?]+[。！？!?]|[^。！？!?]+$", run[0]["text"].strip())) > 1)
            and run[-1]["end"] - run[0]["start"] >= MC_MIN_SECONDS
            and sum(len(norm(row["text"])) for row in run) >= MC_MIN_CHARS]


def _mc(number: int, run: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": f"mc_{number:02d}", "type": "mc", "title": f"MC{number}",
        "start": round(max(0.0, run["start"] - 0.5), 1), "end": round(run["end"] + 0.5, 1),
        "boundary_source": f"整场转写中的连续讲话候选，{CANDIDATE_BOUNDARY_MARK}",
        "boundary_confidence": 0.5,
        "evidence": {"speech_chars": run["chars"], "sample": run["sample"]},
    }


def suggest(
    segments: list[dict[str, Any]],
    envelope: list[float],
    duration: float,
    songs: list[dict[str, Any]],
) -> dict[str, Any]:
    """`songs` rows carry title, artist, file paths and (seconds or None, text) lyric rows."""
    kept = [segment for segment in segments if usable(segment)]
    windows = []
    for index in range(len(kept)):
        for count in (1, 2, 3):
            group = kept[index:index + count]
            if len(group) == count and group[-1]["end"] - group[0]["start"] <= 20:
                windows.append({"start": group[0]["start"], "end": group[-1]["end"],
                                "grams": bigrams(norm("".join(row["text"] for row in group)))})
    chosen = order_clusters([locate_song(song["rows"], windows) for song in songs])
    located = [{**song, "number": number, "core": cluster}
               for number, (song, cluster) in enumerate(zip(songs, chosen), start=1) if cluster]
    unlocated = [{"number": number, "title": song["title"],
                  "reason": "没有已知歌词" if not song["rows"] else "转写中没有找到足够的歌词锚点"}
                 for number, (song, cluster) in enumerate(zip(songs, chosen), start=1)
                 if not cluster]
    sections: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    mc_total = 0
    inside_songs = [level for song in located for level in envelope[
        int(song["core"]["start"] / ENVELOPE_STEP):int(song["core"]["end"] / ENVELOPE_STEP)]]
    music_level = median(inside_songs) if inside_songs else None

    def edge(low: float, high: float, fallback: float) -> tuple[float, str, float]:
        found = valley(envelope, low, high) if high - low >= 2 else None
        if found and found["depth_db"] >= 3:
            return found["time"], "响度低谷", found["depth_db"]
        return round(fallback, 1), "未找到明显低谷，按歌词锚点外推", 0.0

    def fill(start: float, end: float) -> None:
        """Everything between two songs: speech becomes MC candidates, the rest stays a gap."""
        nonlocal mc_total
        cursor = start
        for run in speech_runs(segments, start, end, envelope, music_level):
            mc_total += 1
            section = _mc(mc_total, run)
            section["start"], section["end"] = max(section["start"], cursor), min(section["end"], end)
            leave(cursor, section["start"])
            sections.append(section)
            cursor = section["end"]
        leave(cursor, end)

    def leave(start: float, end: float) -> None:
        if end - start <= 0.5:
            return
        heard = [segment["text"].strip() for segment in segments
                 if start <= segment["start"] < end and usable(segment)][:4]
        gaps.append({"start": round(start, 1), "end": round(end, 1), "disposition": "undeclared",
                     "observed": {"mean_db": round(mean_level(envelope, start, end), 1),
                                  "transcript_sample": heard}})

    previous_end = 0.0
    for position, song in enumerate(located):
        core = song["core"]
        following = located[position + 1]["core"] if position + 1 < len(located) else None
        limit = following.get("track_start", following["start"]) if following else duration
        if "track_start" in core:
            start, start_rule = max(previous_end, round(core["track_start"], 1)), "歌词时间戳推算的曲首"
        elif core["start"] - previous_end > SHORT_INTERVAL:
            start, start_rule, _ = edge(core["start"] - 40, core["start"], core["start"] - 10)
        else:
            start, start_rule = previous_end, "紧接上一段"
        runs = speech_runs(segments, core["end"], limit, envelope, music_level)
        if runs and runs[0]["start"] - core["end"] <= SHORT_INTERVAL:
            end, end_rule = round(runs[0]["start"] - 0.5, 1), "后接讲话"
        elif following and limit - core["end"] <= SHORT_INTERVAL:
            end, end_rule = round(max(core["end"], limit), 1), "紧接下一首曲首"
        elif not following and duration - core["end"] <= SHORT_INTERVAL:
            end, end_rule = round(duration, 1), "片尾"
        else:
            end, end_rule, _ = edge(core["end"], min(limit, core["end"] + 40), core["end"] + 10)
        fill(previous_end, start)
        coverage = core["anchor_lines"] / max(core["lyric_lines"], 1)
        sections.append({
            "id": f"song_{song['number']:02d}", "type": "song", "title": song["title"],
            "artist": song["artist"], "start": round(start, 1), "end": round(end, 1),
            "boundary_source": f"歌词锚点（整场转写）与响度低谷候选，{CANDIDATE_BOUNDARY_MARK}",
            "boundary_confidence": round(
                min(0.85, 0.3 + 0.5 * coverage + (0.1 if "track_start" in core else 0)), 2),
            "lyrics_path": song["lyrics_path"], "translation_path": song["translation_path"],
            "lyrics_source": song.get("lyrics_source"),
            "translation_source": song.get("translation_source"),
            "evidence": {"anchor_lines": core["anchor_lines"], "lyric_lines": core["lyric_lines"],
                         "first_lyric": round(core["start"], 1), "last_lyric": round(core["end"], 1),
                         "start_rule": start_rule, "end_rule": end_rule},
        })
        previous_end = end
    fill(previous_end, duration)
    sections.sort(key=lambda section: section["start"])
    # One isolated utterance has no reliable owner until its content is checked.
    # Present adjacent song IDs with the actual utterance instead of losing it in a gap.
    for gap in gaps:
        heard = gap["observed"]["transcript_sample"]
        if len(heard) == 1:
            adjacent = [row["id"] for row in sections if row["type"] == "song" and
                        (abs(row["end"] - gap["start"]) < 0.11 or abs(row["start"] - gap["end"]) < 0.11)]
            if adjacent:
                gap["song_speech_candidates"] = adjacent
    # Setlist order says between which located songs a missing one must be looked for
    placed = {int(section["id"].rsplit("_", 1)[1]): section
              for section in sections if section["type"] == "song"}
    for row in unlocated:
        row["search_window"] = [
            max((section["end"] for number, section in placed.items() if number < row["number"]),
                default=0.0),
            min((section["start"] for number, section in placed.items() if number > row["number"]),
                default=round(duration, 1))]
    return {"candidate_only": True, "sections": sections, "gaps": gaps, "unlocated": unlocated}


def summary(result: dict[str, Any]) -> str:
    lines = ["区间候选（未确认）：逐段对照音频与画面核对后，另存为区间文件再建Manifest", ""]
    for section in result["sections"]:
        evidence = section["evidence"]
        detail = (f"锚点{evidence['anchor_lines']}/{evidence['lyric_lines']}行  "
                  f"起：{evidence['start_rule']}  止：{evidence['end_rule']}"
                  if section["type"] == "song" else evidence["sample"])
        lines.append(f"{section['start']:8.1f} {section['end']:8.1f}  {section['id']}  "
                     f"{section['title']}  置信{section['boundary_confidence']}  {detail}")
    lines += ["", "未归入分段的时间（需逐段写明内容）"]
    lines += [f"{gap['start']:8.1f} {gap['end']:8.1f}  {gap['end'] - gap['start']:.0f}秒  "
              f"平均{gap['observed']['mean_db']}dB  {' / '.join(gap['observed']['transcript_sample'])}"
              + ("  核对单句归属：" + "/".join(gap["song_speech_candidates"])
                 if gap.get("song_speech_candidates") else "")
              for gap in result["gaps"]]
    if result["unlocated"]:
        lines += ["", "未能定位的歌单曲目"]
        lines += [f"第{row['number']}首 {row['title']}  {row['reason']}  "
                  f"应在{row['search_window'][0]}至{row['search_window'][1]}秒之间"
                  for row in result["unlocated"]]
    return "\n".join(lines) + "\n"


def load_songs(
    setlist: Path, artist: str, lyrics_dir: Path, offline: bool, cookie_file: Path | None = None,
) -> list[dict[str, Any]]:
    songs = []
    for title in read_setlist(setlist):
        files = known_lyrics(title, artist, lyrics_dir, offline, cookie_file)
        rows = load_lyric_rows(Path(files["file"]), [title, artist]) if files["file"] else []
        songs.append({"title": title, "artist": artist, "lyrics_path": files["file"],
                      "translation_path": files["translation_file"],
                      "lyrics_source": files["source"],
                      "translation_source": files["translation_source"],
                      "rows": [(stamp_seconds(stamp), text) for stamp, text in rows]})
    return songs


def run(
    concert_dir: Path, setlist: Path, artist: str, transcript: Path | None = None,
    output: Path | None = None, offline: bool = False, ffmpeg_value: str | None = None,
    cookie_file: Path | None = None,
) -> Path:
    concert_dir = concert_dir.resolve()
    preflight = read_json(concert_dir / "run" / "evidence" / "preflight.json")
    audio = ensure_audio_path(Path(preflight["audio_path"]))
    transcript = transcript or concert_transcript_path(concert_dir)
    if not transcript.is_file():
        raise FileNotFoundError(f"缺少整场转写，先运行transcribe.py concert：{transcript}")
    output = output or concert_dir / "input" / "sections.candidates.json"
    if output.exists():
        raise FileExistsError(f"保留已有区间候选：{output}；新一轮请用--output指定其他文件")
    result = suggest(
        read_json(transcript)["segments"],
        loudness_envelope(audio, resolve_binary("ffmpeg", ffmpeg_value)),
        float(preflight["duration_seconds"]),
        load_songs(setlist, artist, concert_dir / "input" / "known-lyrics", offline, cookie_file))
    write_json(output, {"generated_by": f"suggest_sections {VERSION}", "transcript": str(transcript),
                        "setlist": str(setlist.resolve()), **result})
    output.with_suffix(".txt").write_text(summary(result), encoding="utf-8-sig")
    return output


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="由整场转写、歌词与响度生成歌曲/MC/空洞区间候选")
    parser.add_argument("--concert-dir", required=True, type=Path)
    parser.add_argument("--setlist", required=True, type=Path)
    parser.add_argument("--artist", default="")
    parser.add_argument("--transcript", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--offline", action="store_true", help="只用已保存的歌词查询结果，不联网")
    parser.add_argument("--ffmpeg")
    parser.add_argument("--netease-cookie-file", type=Path)
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    console_version("suggest_sections")
    output = run(args.concert_dir, args.setlist, args.artist, args.transcript, args.output,
                 args.offline, args.ffmpeg, args.netease_cookie_file)
    print(output)
    print(output.with_suffix(".txt").read_text(encoding="utf-8-sig"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
