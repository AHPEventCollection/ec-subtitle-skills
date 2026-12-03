"""MC first draft: transcript -> editable table -> events.

The table step only cuts and cleans what Whisper heard. Correcting the Japanese and
writing the Chinese is editorial work done in the table; the apply step refuses to turn
an unfinished table into events.
"""
from __future__ import annotations

import argparse
import csv
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

from common import (
    SCHEMA_VERSION,
    SOURCE_MAX_DISPLAY_UNITS,
    TRANSLATION_MAX_DISPLAY_UNITS,
    VERSION,
    console_version,
    display_units,
    normalize_mc_punctuation,
    package_input_hash,
    read_json,
    section_directory,
    update_status,
    write_json,
)
from transcribe import section_transcript_path
from mc_timing import ESTIMATED_NOTE, TIMING_QUALITIES, word_boundaries, words_in_range
from subtitle_core.text_match import normalize_text

COLUMNS = ("start", "end", "japanese", "chinese", "action", "note", "timing_quality")
PAUSE_SPLIT_SECONDS = 0.6
MIN_SECONDS = 0.2
_SENTENCE_END = re.compile(r"[。！？!?]$")
_PAUSE_MARK = re.compile(r"[、。，．,]+")


def table_path(section_dir: Path) -> Path:
    return section_dir / "evidence" / "mc-draft.tsv"


def clean(text: str) -> str:
    """MC lines carry no commas or periods; a pause becomes a space, tone marks stay."""
    return " ".join(normalize_mc_punctuation(_PAUSE_MARK.sub(" ", text)).split())


def split_segment(segment: dict[str, Any]) -> list[dict[str, Any]]:
    """Cut at sentence ends, real pauses and the display limit, using word times only."""
    words = [word for word in segment.get("words", [])
             if float(word["end"]) > float(word["start"]) and str(word.get("text", "")).strip()]
    if not words:
        start, end = float(segment["start"]), float(segment["end"])
        raw = str(segment.get("text", ""))
        text = clean(raw)
        if display_units(text) > SOURCE_MAX_DISPLAY_UNITS:
            parts = [piece for part in re.split(r"(?<=[。！？!?])", raw) if (piece := clean(part))]
            widths = [display_units(piece) for piece in parts]
            if len(parts) > 1 and max(widths) <= SOURCE_MAX_DISPLAY_UNITS:
                total = sum(widths)
                times = [start + (end - start) * sum(widths[:i]) / total for i in range(len(parts))] + [end]
                if all(b - a >= MIN_SECONDS for a, b in zip(times, times[1:])):
                    return [{"start": a, "end": b, "text": piece, "timing_quality": "estimated"}
                            for a, b, piece in zip(times, times[1:], parts)]
        return [{"start": start, "end": end, "text": text}]
    pieces, current = [], []
    for index, word in enumerate(words):
        candidate = clean("".join(str(item["text"]) for item in [*current, word]))
        if current and display_units(candidate) > SOURCE_MAX_DISPLAY_UNITS:
            pieces.append(current)
            current = []
        current.append(word)
        following = words[index + 1] if index + 1 < len(words) else None
        if following and (
            _SENTENCE_END.search(str(word["text"]).strip())
            or float(following["start"]) - float(word["end"]) >= PAUSE_SPLIT_SECONDS
        ):
            pieces.append(current)
            current = []
    if current:
        pieces.append(current)
    return [{"start": float(piece[0]["start"]), "end": float(piece[-1]["end"]),
             "text": clean("".join(str(word["text"]) for word in piece)),
             "timing_quality": "asr_word"} for piece in pieces]


def build_table(concert_dir: Path, section_id: str) -> list[dict[str, str]]:
    section_dir = section_directory(concert_dir, section_id)
    package = read_json(section_dir / "input.json")
    if package.get("section_type") != "mc":
        raise ValueError("MC初稿只能用于MC分段")
    transcript = section_transcript_path(concert_dir, section_id)
    if not transcript.is_file():
        raise FileNotFoundError(f"缺少分段转写，先运行transcribe.py slice或section：{transcript}")
    duration = float(package["section_end"]) - float(package["section_start"])
    rows = []
    for segment in read_json(transcript)["segments"]:
        suspicious = float(segment.get("no_speech_prob") or 0) >= 0.8
        for piece in split_segment(segment):
            start, end = max(0.0, piece["start"]), min(duration, piece["end"])
            if not piece["text"] or end <= start:
                continue
            notes = []
            if end - start < MIN_SECONDS:
                notes.append("过短")
            if suspicious:
                notes.append("识别为非语音的概率高，疑似幻觉")
            if display_units(piece["text"]) > SOURCE_MAX_DISPLAY_UNITS:
                notes.append("超长，需按语意和词级边界拆句")
            quality = piece.get("timing_quality", "")
            if not quality:
                notes.append("只有ASR段级时间，复核起止")
            if quality == "estimated":
                notes.append(ESTIMATED_NOTE)
            rows.append({"start": f"{start:.3f}", "end": f"{end:.3f}", "japanese": piece["text"],
                         "chinese": "", "action": "keep", "note": "；".join(notes),
                         "timing_quality": quality})
    rows.sort(key=lambda row: float(row["start"]))
    return rows


def write_table(concert_dir: Path, section_id: str, force: bool = False) -> Path:
    path = table_path(section_directory(concert_dir, section_id))
    if path.exists() and not force:
        raise FileExistsError(f"保留已有MC草稿表：{path}；确需重建时加--force")
    rows = build_table(concert_dir, section_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, COLUMNS, delimiter="\t", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return path


def apply_table(
    concert_dir: Path, section_id: str, table: Path | None = None, force: bool = False,
) -> dict[str, int]:
    section_dir = section_directory(concert_dir, section_id)
    package = read_json(section_dir / "input.json")
    if package.get("section_type") != "mc" or package.get("input_hash") != package_input_hash(package):
        raise ValueError("需要当前有效的MC工作包")
    events_path, report_path = section_dir / "events.json", section_dir / "report.json"
    if events_path.exists() and not force:
        raise FileExistsError(f"保留已有事件：{events_path}；确需重建时加--force")
    with (table or table_path(section_dir)).open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle, delimiter="\t"))
    duration = float(package["section_end"]) - float(package["section_start"])
    transcript = section_transcript_path(concert_dir, section_id)
    segments = read_json(transcript)["segments"] if transcript.is_file() else []
    kept, dropped, problems = [], [], []
    for number, row in enumerate(rows, start=2):
        action = (row.get("action") or "keep").strip().lower()
        try:
            start, end = float(row["start"]), float(row["end"])
        except (KeyError, TypeError, ValueError):
            problems.append(f"第{number}行时间无法读取")
            continue
        if action == "drop":
            # A dropped line stays on record with its reason instead of vanishing
            dropped.append({"start": start, "end": end, "text": row.get("japanese", ""),
                            "reason": row.get("note", "")})
            continue
        if action != "keep":
            problems.append(f"第{number}行action只能是keep或drop")
            continue
        japanese, chinese = clean(row.get("japanese", "")), clean(row.get("chinese", ""))
        quality = (row.get("timing_quality") or "").strip()
        if quality and quality not in TIMING_QUALITIES:
            problems.append(f"第{number}行timing_quality无效")
        if quality != "manual":
            words = words_in_range(segments, start, end)
            normalized = normalize_text(japanese)
            anchors = word_boundaries(japanese, words)
            if 0 in anchors and len(normalized) in anchors:
                first, last = anchors[0][1], anchors[len(normalized)][0]
                if 0 <= first < last <= duration and last - first >= MIN_SECONDS:
                    start, end = first, last
                    exact = normalized == "".join(normalize_text(word["text"]) for word in words)
                    quality = "asr_word" if exact else "aligned"
        if not japanese or not chinese:
            problems.append(f"第{number}行缺日文或中文；不要的行标drop并写原因")
        if display_units(japanese) > SOURCE_MAX_DISPLAY_UNITS or (
                display_units(chinese) > TRANSLATION_MAX_DISPLAY_UNITS):
            problems.append(f"第{number}行超过显示上限，按停顿与语意拆成多行")
        if not 0 <= start < end <= duration + 0.001 or end - start < MIN_SECONDS:
            problems.append(f"第{number}行时间越界或短于{MIN_SECONDS}秒")
        kept.append({"start": start, "end": end, "source_text": japanese, "translation": chinese,
                     "timing_quality": quality, "note": (row.get("note") or "").strip()})
    kept.sort(key=lambda event: event["start"])
    for earlier, later in zip(kept, kept[1:]):
        if later["start"] < earlier["end"]:
            if earlier["timing_quality"] == "manual" or later["timing_quality"] == "manual":
                problems.append(f"{earlier['start']:.3f}与{later['start']:.3f}两行重叠，须人工确认时间")
                continue
            if earlier["end"] - later["start"] > 0.3:
                problems.append(f"{earlier['start']:.3f}与{later['start']:.3f}两行重叠超过0.3秒")
            earlier["end"] = later["start"]
            if earlier["end"] - earlier["start"] < MIN_SECONDS - 0.001:
                problems.append(f"{earlier['start']:.3f}行消除重叠后短于{MIN_SECONDS}秒")
    if problems:
        raise ValueError("MC草稿表未完成：" + "；".join(problems[:30]))
    if not kept:
        raise ValueError("MC草稿表没有保留任何一行")
    if events_path.exists():
        backup = section_dir / "evidence" / f"pre-draft-{uuid.uuid4().hex}"
        backup.mkdir(parents=True)
        for path in (events_path, report_path):
            if path.is_file():
                shutil.copy2(path, backup / path.name)
    events, timing_review = [], []
    for number, event in enumerate(kept, start=1):
        quality = event["timing_quality"]
        event_id = f"{section_id}_{number:04d}"
        result = {"id": event_id, "start": round(event["start"], 3), "end": round(event["end"], 3),
                  "source_text": event["source_text"], "translation": event["translation"],
                  "role": "speech"}
        if quality:
            result["timing_quality"] = quality
        if quality in {"asr_word", "aligned"}:
            result["evidence"] = ["asr_word_timing"]
        if quality == "estimated":
            note = event["note"]
            if ESTIMATED_NOTE not in note:
                note = "；".join(filter(None, (note, ESTIMATED_NOTE)))
            timing_review.append({"event_id": event_id, "note": note})
        events.append(result)
    write_json(events_path, {"schema_version": SCHEMA_VERSION, "section_id": section_id,
                             "events": events})
    write_json(report_path, {
        "input_hash": package["input_hash"],
        "review_flags": [{"code": "low_confidence_transcription"}],
        "omitted_uncertain_asr": dropped,
        "mc_draft_timing_review": timing_review,
    })
    update_status(section_dir, "prepared", "mc_draft_built",
                  section_id=section_id, input_hash=package["input_hash"])
    return {"events": len(events), "dropped": len(dropped)}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="MC初稿：转写切句成表，补全后生成事件")
    parser.add_argument("action", choices=("table", "apply"))
    parser.add_argument("--concert-dir", required=True, type=Path)
    parser.add_argument("--section", required=True)
    parser.add_argument("--table", type=Path)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    console_version("draft_mc")
    concert_dir = args.concert_dir.resolve()
    if args.action == "table":
        print(write_table(concert_dir, args.section, args.force))
    else:
        result = apply_table(concert_dir, args.section, args.table, args.force)
        print(f"events={result['events']} dropped={result['dropped']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
