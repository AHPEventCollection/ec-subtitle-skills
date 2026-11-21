"""Read-only picture of where a concert really stands; it writes nothing.

`status.json` records what each section last claimed. This module re-derives the facts
around that claim, so a draft exported by hand, an unadopted SOFA run or a subtitle the
reviewer has already edited cannot hide behind a status that still reads `needs_review`.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from assess_mc_complexity import load_assessment
from audit_concert_coverage import timeline_gaps
from common import (
    canonical_hash,
    file_sha256,
    load_events,
    manifest_section_contract,
    package_input_hash,
    package_manifest_mismatches,
    read_json,
    section_directory,
)
from song_sofa import check_song_sofa, needs_sofa


def _read(path: Path) -> dict[str, Any]:
    try:
        data = read_json(path) if path.is_file() else {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _review_material(concert_dir: Path, section_id: str, events_path: Path) -> list[str]:
    notes = []
    formal = _read(concert_dir / "run" / "evidence" / f"review-{section_id}.json")
    draft = _read(concert_dir / "run" / "evidence" / "draft-review.json").get("sections", {})
    for label, record in (("检查稿", formal), ("草稿", draft.get(section_id, {}))):
        subtitle = Path(record["subtitle"]) if record.get("subtitle") else None
        if subtitle is None:
            continue
        wave = Path(record["waveform"]) if record.get("waveform") else None
        if not wave or not wave.is_file() or file_sha256(wave) != record.get("waveform_sha256"):
            notes.append(f"{label}波形缺失或已变化，请从当前检查入口补齐")
        if not subtitle.is_file():
            notes.append(f"{label}字幕已不在原位置：{subtitle}")
        elif record.get("subtitle_sha256") and file_sha256(subtitle) != record["subtitle_sha256"]:
            notes.append(f"{label}字幕在导出后被修改，修订尚未回到工作包：{subtitle}")
        if (
            record.get("events_sha256")
            and events_path.is_file()
            and file_sha256(events_path) != record["events_sha256"]
        ):
            notes.append(f"事件在导出{label}后已变化，{label}落后于工作包")
    return notes


def section_state(concert_dir: Path, manifest: dict[str, Any], index: int) -> dict[str, Any]:
    section = manifest["sections"][index]
    section_dir = section_directory(concert_dir, section["id"])
    stored = _read(section_dir / "status.json")
    row: dict[str, Any] = {
        "id": section["id"],
        "type": section["type"],
        "title": section.get("title", ""),
        "status": stored.get("status", "planned"),
        "reason": stored.get("reason", ""),
        "gate": "none",
        "timing": "",
        "notes": [],
    }
    notes: list[str] = row["notes"]

    def done(next_step: str) -> dict[str, Any]:
        row["next"] = next_step
        return row

    package = _read(section_dir / "input.json")
    if not package:
        return done("运行build_work_packages.py建立工作包")
    if (
        package.get("input_hash") != package_input_hash(package)
        or package.get("manifest_section_hash")
        != canonical_hash(manifest_section_contract(manifest, index))
        or package_manifest_mismatches(package, manifest, index)
    ):
        notes.append("工作包落后于Manifest，现有结果按过期处理")
        return done("运行build_work_packages.py重建该段工作包")

    kind = section["type"]
    if kind == "song" and not (
        package.get("lyrics_file") and (section_dir / package["lyrics_file"]).is_file()
    ):
        notes.append(f"缺少已知歌词（Manifest状态{section.get('lyrics_status')}）")
        return done("补齐原词并写入区间文件后重建Manifest与工作包")

    events_path = section_dir / "events.json"
    notes.extend(_review_material(concert_dir, section["id"], events_path))
    if not events_path.is_file():
        return done({
            "song": "draft_song.py生成歌曲事件",
            "mc": "transcribe.py取得转写后用draft_mc.py生成初稿",
            "medley": "按串烧曲目建立带medley_source的事件",
        }[kind])
    events = load_events(events_path)
    report = _read(section_dir / "report.json")
    row["events"] = len(events)
    gate = _read(section_dir / "gate_report.json")
    current = canonical_hash({"events": events, "report": report})
    gate_current = bool(gate) and (
        gate.get("result_hash") == current and gate.get("input_hash") == package["input_hash"])
    row["gate"] = gate.get("automatic_result", "none") if gate_current else (
        "stale" if gate else "none")

    if needs_sofa(package, events):
        if report.get("sofa_alignment"):
            failures = check_song_sofa(section_dir, package, events, report)
            row["timing"] = "sofa_broken" if failures else "sofa_verified"
            if failures:
                notes.append(f"SOFA核验未通过：{failures[0]['detail']}")
                return done("按提示修复后运行song_sofa.py verify；必要时重新run并adopt")
        else:
            receipts = sorted((section_dir / "evidence" / "sofa").glob("*/receipt.json"))
            row["timing"] = "sofa_unadopted" if receipts else "sofa_missing"
            if receipts:
                notes.append(f"已有{len(receipts)}份SOFA回执但未采用，当前时间不是SOFA输出")
                return done("核对异常长短句后运行song_sofa.py adopt")
            return done("运行song_sofa.py plan与run（或batch）")
    if kind == "mc":
        assessment = load_assessment(section_dir)
        if assessment is None:
            row["timing"] = "mc_unassessed"
            return done("运行assess_mc_complexity.py；没有回听证据时记为临时分级")
        row["timing"] = "mc_provisional" if assessment.get("provisional") else "mc_assessed"

    if not gate_current:
        return done("运行validate_section.py")
    if gate.get("hard_failures"):
        codes = sorted({failure.get("code", "") for failure in gate["hard_failures"]})
        notes.append("硬失败：" + "、".join(codes))
        return done("处理硬失败后重新运行validate_section.py；需要先给人看时用--draft导出草稿")

    if any("修订尚未回到工作包" in note for note in notes):
        return done("先回灌人工修订，再继续审核或合并")
    if any(note.startswith("检查稿波形缺失") for note in notes):
        return done("在本轮检查目录补齐并复核波形")
    decision = _read(section_dir / "review_decision.json")
    if (
        row["status"] == "approved"
        and decision.get("decision") == "approved"
        and decision.get("result_hash") == current
        and decision.get("input_hash") == package["input_hash"]
    ):
        return done("已批准")
    if row["status"] == "approved":
        notes.append("批准记录与当前结果不一致，批准已失效")
    if row["timing"] == "mc_provisional":
        return done("导出检查稿；人工回听后用带回听证据的评估替换临时分级，再审核")
    if not _read(concert_dir / "run" / "evidence" / f"review-{section['id']}.json"):
        return done("运行build_review_clips.py导出检查稿")
    return done("完成实际审核后用review_section.py记录决定")


def collect_status(concert_dir: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    concert_dir = concert_dir.resolve()
    sections = [section_state(concert_dir, manifest, index)
                for index in range(len(manifest["sections"]))]
    ledger = manifest.get("timeline_gaps")
    if ledger is None:
        # Manifests written before the ledger existed: every gap is still unnamed
        ledger = [{**gap, "disposition": "undeclared"}
                  for gap in timeline_gaps(float(manifest["duration_seconds"]), manifest["sections"])]
    known = {section["id"] for section in manifest["sections"]}
    sections_root = concert_dir / "run" / "sections"
    orphans = sorted(path.name for path in sections_root.iterdir()
                     if path.is_dir() and path.name not in known) if sections_root.is_dir() else []
    return {
        "concert_id": manifest["concert_id"],
        "sections": sections,
        "undeclared_gaps": [gap for gap in ledger if gap.get("disposition") == "undeclared"],
        "index_warnings": manifest.get("index_warnings", []),
        "orphan_section_dirs": orphans,
    }


def render_status(state: dict[str, Any]) -> str:
    lines = []
    for row in state["sections"]:
        lines.append("\t".join([
            row["id"], row["type"], row["status"], f"gate={row['gate']}",
            row["timing"] or "-", row["title"], row["next"]]))
        lines.extend(f"\t! {note}" for note in row["notes"])
    counts: dict[str, int] = {}
    for row in state["sections"]:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    lines.append("summary=" + ",".join(f"{key}:{value}" for key, value in sorted(counts.items())))
    gaps = state["undeclared_gaps"]
    if gaps:
        total = sum(float(gap["end"]) - float(gap["start"]) for gap in gaps)
        lines.append(f"undeclared_gaps={len(gaps)}段共{total:.1f}秒："
                     + "，".join(f"{gap['start']:g}-{gap['end']:g}" for gap in gaps))
    for warning in state["index_warnings"]:
        lines.append(f"index_warning={warning['code']}")
    if state["orphan_section_dirs"]:
        lines.append("不在Manifest中的分段目录：" + "、".join(state["orphan_section_dirs"]))
    return "\n".join(lines)
