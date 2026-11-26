"""Adopt source-picture lyric timing without manufacturing a SOFA receipt."""
from __future__ import annotations

import argparse
import math
import shutil
import uuid
from pathlib import Path

from common import (file_fingerprint, load_events, load_manifest, package_input_hash,
                    read_json, resolve_review_media, update_status, write_json)
from song_sofa import (artifact, checked_artifact, inside, lyric_inputs,
                       save_events, singing)

SCHEMA = "concert-source-caption/v1"


def media_for(section_dir):
    concert_dir = section_dir.parents[2]
    return resolve_review_media(load_manifest(concert_dir), concert_dir)


def validate_rows(rows, events, duration, origin):
    delivered = singing(events)
    if not isinstance(rows, list) or not rows or len(rows) != len(delivered):
        raise ValueError("画面歌词证据必须覆盖本段全部唱词事件")
    previous = 0.0
    for row, event in zip(rows, delivered):
        if any(row.get(k) != event.get(k) for k in ("id", "source_text")):
            raise ValueError("画面歌词证据与当前唱词正文、ID或顺序不一致")
        a, b = float(row["start"]), float(row["end"])
        if not (math.isfinite(a) and math.isfinite(b) and previous <= a < b <= duration):
            raise ValueError("画面歌词时间重叠、倒序或超出正式分段")
        previous = b
        frames = row.get("frames")
        if not isinstance(frames, list) or len(frames) < 2:
            raise ValueError("每句需保存出现及消失/切换附近的画面证据")
        times = [float(frame["source_time"]) for frame in frames]
        if any(not math.isfinite(t) or t < 0 for t in times):
            raise ValueError("画面证据时间非法")
        if any(min(abs(t - (origin + bound)) for t in times) > .5 for bound in (a, b)):
            raise ValueError("画面证据未覆盖本句起止边界，须使用片源绝对时间")


def verify(section_dir, package, events, report):
    receipt = read_json(checked_artifact(section_dir, report["source_caption_timing"]))
    if (receipt.get("schema") != SCHEMA
            or receipt.get("input_hash") != package.get("input_hash")
            or package.get("input_hash") != package_input_hash(package)):
        raise ValueError("画面歌词记录与当前工作包不一致")
    media = media_for(section_dir)
    if receipt.get("media") != file_fingerprint(media):
        raise ValueError("画面歌词所据片源已变化")
    for key, path in {"audio": package["audio_path"], **lyric_inputs(package)}.items():
        if checked_artifact(section_dir, receipt["inputs"][key]) != inside(section_dir, path):
            raise ValueError("画面歌词记录绑定了错误的输入")
    rows = receipt["lines"]
    validate_rows(rows, events, float(package["section_end"]) - float(package["section_start"]),
                  float(package["section_start"]))
    for row, event in zip(rows, singing(events)):
        for frame in row["frames"]:
            checked_artifact(section_dir, frame)
        for key in ("start", "end"):
            value = float(event[key])
            if not math.isfinite(value) or abs(value - float(row[key])) > .001:
                raise ValueError("当前歌词时间与画面核对记录不一致")
    return rows


def adopt(section_dir, evidence):
    section_dir, evidence = section_dir.resolve(), evidence.resolve()
    package = read_json(section_dir / "input.json")
    if package.get("section_type") not in {"song", "medley"}:
        raise ValueError("画面歌词入口只处理歌曲或含唱词串烧")
    if package.get("input_hash") != package_input_hash(package):
        raise ValueError("工作包哈希失效，先重新建立工作包")
    events = load_events(section_dir / "events.json")
    data = read_json(evidence)
    media = media_for(section_dir)
    if data.get("media") != file_fingerprint(media):
        raise ValueError("核对表必须绑定当前片源指纹")
    rows = data["lines"]
    validate_rows(rows, events, float(package["section_end"]) - float(package["section_start"]),
                  float(package["section_start"]))
    # Resolve all files before mutating the working events or status
    sources = [[inside(evidence.parent, f["path"]) for f in row["frames"]] for row in rows]
    if any(p.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"} or not p.stat().st_size
           for group in sources for p in group):
        raise ValueError("画面证据必须是非空图片")
    inputs = {key: artifact(inside(section_dir, path), section_dir)
              for key, path in {"audio": package["audio_path"], **lyric_inputs(package)}.items()}
    folder = section_dir / "evidence" / f"source-caption-{uuid.uuid4().hex}"
    folder.mkdir(parents=True)
    for name in ("events.json", "report.json"):
        if (section_dir / name).is_file():
            shutil.copy2(section_dir / name, folder / ("before-" + name))
    saved_rows = []
    for i, (row, group) in enumerate(zip(rows, sources)):
        frames = []
        for j, (frame, source) in enumerate(zip(row["frames"], group)):
            target = folder / f"line-{i + 1:04d}-{j + 1}{source.suffix.lower()}"
            shutil.copy2(source, target)
            frames.append({**artifact(target, section_dir), "source_time": frame["source_time"]})
        saved_rows.append({k: row[k] for k in ("id", "source_text", "start", "end")}
                          | {"frames": frames})
    receipt = folder / "receipt.json"
    write_json(receipt, {"schema": SCHEMA, "input_hash": package["input_hash"],
                        "media": file_fingerprint(media), "inputs": inputs, "lines": saved_rows})
    report_path = section_dir / "report.json"
    report = read_json(report_path) if report_path.is_file() else {}
    report["source_caption_timing"] = artifact(receipt, section_dir)
    for event, row in zip(singing(events), saved_rows):
        event.update(start=float(row["start"]), end=float(row["end"]))
    verify(section_dir, package, events, report)
    save_events(section_dir, events)
    write_json(report_path, report)
    update_status(section_dir, "stale", "source-caption-adopted", input_hash=package["input_hash"])
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("adopt", "verify"))
    parser.add_argument("--section-dir", type=Path, required=True)
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    if args.action == "adopt":
        if args.evidence is None:
            parser.error("adopt需要--evidence")
        print(adopt(args.section_dir, args.evidence))
    else:
        section = args.section_dir.resolve()
        verify(section, read_json(section / "input.json"), load_events(section / "events.json"),
               read_json(section / "report.json"))
        print("画面歌词时间证据核验通过，内容与同步仍按实际审核结果记录")


if __name__ == "__main__":
    main()
