"""Turn a song's known lyrics and translation into complete, still untimed events.

Every known line gets an event before any alignment runs, so nothing can be dropped
later for having awkward timing. Times stay empty until SOFA output is adopted.
"""
from __future__ import annotations

import argparse
import csv
import shutil
import uuid
from pathlib import Path
from typing import Any

from common import (
    SCHEMA_VERSION,
    VERSION,
    console_version,
    english_punctuation_issue,
    load_lyric_rows,
    normalize_text,
    package_input_hash,
    read_json,
    update_status,
    write_json,
)

COLUMNS = ("line", "japanese", "chinese", "note")


def table_path(section_dir: Path) -> Path:
    return section_dir / "evidence" / "song-draft.tsv"


def _package(section_dir: Path) -> dict[str, Any]:
    package = read_json(section_dir / "input.json")
    if package.get("section_type") != "song" or package.get("input_hash") != package_input_hash(package):
        raise ValueError("需要当前有效的歌曲工作包")
    if not package.get("lyrics_file") or not (section_dir / package["lyrics_file"]).is_file():
        raise ValueError("工作包没有已知歌词；补齐原词并重建工作包，不能用识别文本代替")
    return package


def _lyric_rows(section_dir: Path, package: dict[str, Any], key: str):
    name = package.get(key)
    if not name or not (section_dir / name).is_file():
        return []
    return load_lyric_rows(section_dir / name,
                           [package.get("title", ""), package.get("artist", "")])


def build_table(section_dir: Path) -> list[dict[str, str]]:
    section_dir = section_dir.resolve()
    package = _package(section_dir)
    lyrics = _lyric_rows(section_dir, package, "lyrics_file")
    translations = _lyric_rows(section_dir, package, "translation_file")
    by_stamp = {stamp: text for stamp, text in translations if stamp}
    # Timestamps pair bilingual LRC files even when one side has extra credit lines
    paired_by_stamp = bool(by_stamp) and all(stamp for stamp, _ in lyrics)
    rows = []
    for number, (stamp, text) in enumerate(lyrics, start=1):
        notes = []
        if paired_by_stamp:
            chinese = by_stamp.get(stamp, "")
        elif len(translations) == len(lyrics):
            chinese = translations[number - 1][1]
        else:
            chinese = ""
        if not chinese:
            notes.append("缺译文")
        if english_punctuation_issue(text) or english_punctuation_issue(chinese):
            notes.append("英文标点待修（改歌词工作副本后重建工作包）")
        rows.append({"line": str(number), "japanese": text, "chinese": chinese,
                     "note": "；".join(notes)})
    if translations and not paired_by_stamp and len(translations) != len(lyrics):
        rows[0]["note"] = "；".join(filter(None, [
            rows[0]["note"], f"译文{len(translations)}行与原文{len(lyrics)}行无法逐行对应，需逐行填写"]))
    return rows


def write_table(section_dir: Path, force: bool = False) -> Path:
    path = table_path(section_dir.resolve())
    if path.exists() and not force:
        raise FileExistsError(f"保留已有草稿表：{path}；确需重建时加--force")
    rows = build_table(section_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, COLUMNS, delimiter="\t", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return path


def apply_table(section_dir: Path, table: Path | None = None, force: bool = False) -> int:
    section_dir = section_dir.resolve()
    package = _package(section_dir)
    events_path, report_path = section_dir / "events.json", section_dir / "report.json"
    report = read_json(report_path) if report_path.is_file() else {}
    if report.get("sofa_alignment") or report.get("sofa_human_retime"):
        raise ValueError("该曲已有SOFA或人工时间轴，不能用未定时草稿覆盖")
    if events_path.exists() and not force:
        raise FileExistsError(f"保留已有事件：{events_path}；确需重建时加--force")
    lyrics = [text for _, text in _lyric_rows(section_dir, package, "lyrics_file")]
    with (table or table_path(section_dir)).open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle, delimiter="\t"))
    if len(rows) != len(lyrics):
        raise ValueError(f"草稿表{len(rows)}行与已知歌词{len(lyrics)}行不一致；不能增删歌词行")
    problems = []
    for number, (row, lyric) in enumerate(zip(rows, lyrics), start=1):
        if normalize_text(row.get("japanese", "")) != normalize_text(lyric):
            problems.append(f"第{number}行原文与已知歌词不同")
        if not normalize_text(row.get("chinese", "")):
            problems.append(f"第{number}行缺译文")
    if problems:
        raise ValueError("草稿表未完成：" + "；".join(problems[:30]))
    if events_path.exists():
        backup = section_dir / "evidence" / f"pre-draft-{uuid.uuid4().hex}"
        backup.mkdir(parents=True)
        for path in (events_path, report_path):
            if path.is_file():
                shutil.copy2(path, backup / path.name)
    section_id = package["section_id"]
    events = [{
        "id": f"{section_id}_{number:04d}", "start": None, "end": None,
        "source_text": lyric, "translation": row["chinese"].strip(),
        "role": "lyric", "lyric_line_span": [number, number],
    } for number, (row, lyric) in enumerate(zip(rows, lyrics), start=1)]
    write_json(events_path, {"schema_version": SCHEMA_VERSION, "section_id": section_id,
                             "events": events})
    write_json(report_path, {**report, "input_hash": package["input_hash"],
                             "review_flags": report.get("review_flags", []),
                             "instrumental_gaps": report.get("instrumental_gaps", [])})
    update_status(section_dir, "prepared", "song_events_drafted_untimed",
                  section_id=section_id, input_hash=package["input_hash"])
    return len(events)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="由已知歌词与译文生成完整的未定时歌曲事件")
    parser.add_argument("action", choices=("table", "apply"))
    parser.add_argument("--section-dir", required=True, type=Path)
    parser.add_argument("--table", type=Path)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    console_version("draft_song")
    if args.action == "table":
        path = write_table(args.section_dir, args.force)
        print(path)
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            open_rows = [row for row in csv.DictReader(handle, delimiter="\t") if row["note"]]
        print(f"needs_attention={len(open_rows)}")
    else:
        print(f"events={apply_table(args.section_dir, args.table, args.force)}（未定时，待SOFA）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
