"""One optional keep-range map for media, captions, chapters and progress."""
from __future__ import annotations

import argparse
import math
from pathlib import Path
from typing import Any

from common import VERSION, canonical_hash, load_manifest, write_json, write_text


def edit_map(manifest: dict[str, Any]) -> list[dict[str, float]] | None:
    raw = manifest.get("presentation", {}).get("keep_ranges")
    if raw is None:
        return None
    duration = float(manifest["duration_seconds"])
    if not math.isfinite(duration) or duration <= 0 or not isinstance(raw, list) or not raw:
        raise ValueError("keep_ranges必须为原片内按顺序排列的非空保留区间")
    ranges: list[tuple[float, float]] = []
    for row in raw:
        if not isinstance(row, dict) or set(row) != {"start", "end"}:
            raise ValueError("每个保留区间只接受start和end")
        start, end = float(row["start"]), float(row["end"])
        if not math.isfinite(start) or not math.isfinite(end) or not 0 <= start < end <= duration:
            raise ValueError("保留区间越界或时间非法")
        if ranges and start < ranges[-1][1]:
            raise ValueError("保留区间必须按原片顺序排列且不重叠")
        if ranges and start == ranges[-1][1]:
            ranges[-1] = (ranges[-1][0], end)
        else:
            ranges.append((start, end))
    cursor = 0.0
    mapped = []
    for start, end in ranges:
        mapped.append({"source_start": start, "source_end": end,
                       "output_start": cursor, "output_end": cursor + end - start})
        cursor += end - start
    return mapped


def output_duration(manifest: dict[str, Any]) -> float:
    mapping = edit_map(manifest)
    return mapping[-1]["output_end"] if mapping else float(manifest["duration_seconds"])


def map_point(value: float, mapping: list[dict[str, float]]) -> float | None:
    if not math.isfinite(value):
        raise ValueError("章节时间必须为有限数值")
    for row in mapping:
        if row["source_start"] <= value < row["source_end"]:
            return row["output_start"] + value - row["source_start"]
    return None


def map_captions(events: list[dict[str, Any]], mapping: list[dict[str, float]] | None) -> list[dict[str, Any]]:
    if mapping is None:
        return [dict(event) for event in events]
    mapped = []
    for event in events:
        start, end = float(event["start"]), float(event["end"])
        if not math.isfinite(start) or not math.isfinite(end) or not 0 <= start < end:
            raise ValueError("字幕时间非法")
        overlaps = [row for row in mapping if start < row["source_end"] and end > row["source_start"]]
        if not overlaps:
            continue
        if len(overlaps) != 1 or start < overlaps[0]["source_start"] or end > overlaps[0]["source_end"]:
            raise ValueError(f"剪辑切口穿过字幕 {event.get('section_id', '')}/{event.get('id', '')}，请调整切口或单独处理该句")
        row = overlaps[0]
        offset = row["output_start"] - row["source_start"]
        mapped.append({**event, "start": start + offset, "end": end + offset})
    return mapped


def map_timeline(sections: list[dict[str, Any]], mapping: list[dict[str, float]]) -> list[dict[str, Any]]:
    mapped: list[dict[str, Any]] = []
    for row in mapping:
        for index, section in enumerate(sections):
            start = max(float(section["start"]), row["source_start"])
            end = min(float(section["end"]), row["source_end"])
            if end <= start:
                continue
            offset = row["output_start"] - row["source_start"]
            piece = {**section, "start": start + offset, "end": end + offset, "source_timeline_index": index}
            if mapped and mapped[-1]["source_timeline_index"] == index and abs(mapped[-1]["end"] - piece["start"]) < 1e-6:
                mapped[-1]["end"] = piece["end"]
            else:
                mapped.append(piece)
    counters = {"song": 0, "mc": 0}
    for section in mapped:
        if section["type"] in counters:
            counters[section["type"]] += 1
            label = "曲" if section["type"] == "song" else "MC"
            section["label"] = f"{label}{counters[section['type']]}"
    return mapped


def map_chapters(chapters: list[dict[str, Any]], mapping: list[dict[str, float]]) -> list[dict[str, Any]]:
    output = []
    for chapter in chapters:
        at = map_point(float(chapter["start"]), mapping)
        if at is not None:
            output.append({**chapter, "start": at})
    return sorted(output, key=lambda row: row["start"])


def concat_filter(mapping: list[dict[str, float]]) -> str:
    filters = []
    for index, row in enumerate(mapping):
        bounds = f"start={row['source_start']:.9f}:end={row['source_end']:.9f}"
        # Subtract the same requested cut time from both tracks. STARTPTS is
        # different for each stream when the first picture follows the first sound.
        origin = f"{row['source_start']:.9f}/TB"
        filters.append(f"[0:v:0]trim={bounds},setpts=PTS-{origin}[v{index}]")
        filters.append(f"[0:a:0]atrim={bounds},asetpts=PTS-{origin}[a{index}]")
    inputs = "".join(f"[v{index}][a{index}]" for index in range(len(mapping)))
    filters.append(f"{inputs}concat=n={len(mapping)}:v=1:a=1[editv][edita]")
    return ";".join(filters)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="导出已配置剪辑的统一时间映射，不改源片或人工字幕")
    parser.add_argument("--concert-dir", type=Path, required=True)
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    args = parser.parse_args(argv)
    manifest = load_manifest(args.concert_dir)
    mapping = edit_map(manifest)
    if mapping is None:
        print("未配置keep_ranges，沿用原片时间，不需要剪辑映射")
        return 0
    from song_progress import timeline_sections
    timeline = timeline_sections(manifest)
    root = args.concert_dir / "run" / "evidence"
    write_json(root / "edit-timeline.json", {"mapping": mapping, "mapping_sha256": canonical_hash(mapping),
                                             "duration_seconds": output_duration(manifest), "timeline": timeline})
    lines = ["剪辑时间映射", f"成片预计时长 {output_duration(manifest):.3f}秒", "原片起止 → 成片起止"]
    lines.extend(f"{row['source_start']:.3f}—{row['source_end']:.3f} → {row['output_start']:.3f}—{row['output_end']:.3f}" for row in mapping)
    lines.append("章节候选按成片时间排列，开场与结束仍按实际内容确定")
    for section in timeline:
        at = int(section["start"])
        hours, remainder = divmod(at, 3600)
        minutes, secs = divmod(remainder, 60)
        label = f"{hours:02d}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"
        lines.append(f"{label} {section.get('title') or section.get('label', '')}")
    write_text(root / "剪辑时间表.txt", "\n".join(lines) + "\n")
    print(root / "剪辑时间表.txt")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
