"""Immutable SOFA provenance and the editor's repeat-comparison contract.

No edited subtitle is ever treated as machine evidence. Audio DTW is candidate
evidence by default; an explicit, hash-bound audio review may qualify a pair.
"""
from __future__ import annotations

import copy
import hashlib
import json
import statistics
from pathlib import Path

from phrase_structure import audio_maps, fingerprint, group_rows
from structure_timing import read_tsv
from subtitle_io import load_cues


def record_raw_sofa(mv_dir: Path, candidate: Path, htk: Path, text_only: Path) -> Path:
    from common import find_source_video

    artifacts = {"htk": {"path": str(htk.resolve()), "sha256": fingerprint(htk)},
                 "text_only": {"path": str(text_only.resolve()), "sha256": fingerprint(text_only)}}
    from common import MEDIA_SUFFIXES
    has_media = any(p.suffix.lower() in MEDIA_SUFFIXES for folder in (mv_dir / "review/preview", mv_dir / "source")
                    if folder.exists() for p in folder.iterdir() if p.is_file())
    source = find_source_video(mv_dir) if has_media else None
    if source:
        artifacts["media"] = {"path": str(source.resolve()), "sha256": fingerprint(source)}
    run_id = "sofa-" + hashlib.sha256(json.dumps(
        {k: v["sha256"] for k, v in artifacts.items()}, sort_keys=True).encode()).hexdigest()
    events = [dict(id=str(i), start=c.start, end=c.end, source_text=c.japanese, translation=c.chinese)
              for i, c in enumerate(load_cues(candidate), 1)]
    record = dict(schema=1, source_kind="raw-sofa", alignment_complete=True,
                  run_id=run_id, artifacts=artifacts, events=events)
    folder = mv_dir / "review/alignment/raw-sofa"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{run_id}.json"
    if target.exists() and json.loads(target.read_text(encoding="utf-8")) != record:
        raise ValueError("同一SOFA运行的原始结果已不同，不能覆盖独立证据")
    target.write_text(json.dumps(record, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    (folder.parent / "raw-sofa-current.txt").write_text(target.name+"\n", encoding="utf-8")
    return target


def raw_evidence(mv_dir: Path, events: list[dict], source: Path) -> dict | None:
    pointer = mv_dir / "review/alignment/raw-sofa-current.txt"
    if not pointer.exists():
        return None
    name = pointer.read_text(encoding="utf-8").strip()
    if Path(name).name != name:
        raise ValueError("原始SOFA记录名称无效")
    record = json.loads((pointer.parent / "raw-sofa" / name).read_text(encoding="utf-8"))
    if record.get("schema") != 1 or record.get("source_kind") != "raw-sofa" or not record.get("alignment_complete"):
        raise ValueError("原始SOFA来源记录不完整")
    artifacts = record["artifacts"]
    if "media" not in artifacts or fingerprint(source) != artifacts["media"]["sha256"]:
        raise ValueError("原始SOFA与当前完整媒体不匹配")
    for key in ("htk", "text_only"):
        if fingerprint(Path(artifacts[key]["path"])) != artifacts[key]["sha256"]:
            raise ValueError("原始SOFA输入或音素输出已变化，须重新转换并核对")
    if [(e["id"], e["source_text"], e["translation"]) for e in events] != [
            (e["id"], e["source_text"], e["translation"]) for e in record["events"]]:
        raise ValueError("当前字幕已改字或拆句，须先重新对应原始SOFA，不能按行号套用")
    return record


def immutable_groups(groups: list[dict]) -> list[dict]:
    """Only editor-owned participation and application history may change."""
    value = copy.deepcopy(groups)
    for group in value:
        if "comparison" in group:
            applications = group["comparison"].get("applications", [])
            if not isinstance(applications, list) or len(applications) > 20:
                raise ValueError("采用记录必须为最多20条的列表")
            group["comparison"].pop("applications", None)
        for region in group["regions"]:
            if "comparison" in region:
                if "participate" in region["comparison"] and not isinstance(region["comparison"]["participate"], bool):
                    raise ValueError("参与平均字段必须为布尔值")
                region["comparison"].pop("participate", None)
    return value


def attach_comparison(mv_dir: Path, source: Path, events: list[dict], rows: list[dict],
                      groups: list[dict], ids: dict[str, str]) -> list[str]:
    record = raw_evidence(mv_dir, events, source)
    if record is None:
        return ["缺少可验证的原始SOFA运行记录，仅导出分组，不以当前字幕冒充机器结果"]
    raw = {e["id"]: e for e in record["events"]}
    output = mv_dir / "review/structure"
    audio = audio_maps(output, mv_dir / "review/phrases.tsv", source)
    table = output / "audio-pairs.tsv"
    details = {}
    if table.exists():
        for p in read_tsv(table):
            details[(p["group"], p["source"], p["target"])] = p
            details[(p["group"], p["target"], p["source"])] = p
    decisions = {}
    audit = output / "audio-anchor-review.tsv"
    if audit.exists():
        for r in read_tsv(audit):
            if not table.exists() or r.get("audio_sha256") != fingerprint(table):
                raise ValueError("音频锚点复核记录已过期，不能沿用可靠性结论")
            if r.get("quality") not in {"reliable", "candidate", "unreliable"} or not r.get("evidence", "").strip():
                raise ValueError("音频锚点复核须记录真实依据及可靠性")
            decisions[(r["group"], r["source"], r["target"])] = r
            decisions[(r["group"], r["target"], r["source"])] = r
    pause_flags = set()
    if (output/"edge-review.tsv").is_file():
        pause_flags={r["line"] for r in read_tsv(output/"edge-review.tsv")
                     if r["basis"].startswith("两遍人声停顿")}
    report = []
    for group in groups:
        occurrences = group_rows(rows)[group["id"]]
        base = occurrences[0]  # Coordinate origin only; never a subtitle answer.
        span = round(base["end"] - base["start"], 6)
        complete = all(r.get("group_complete") == "yes" for r in occurrences)
        group["comparison"] = dict(schema=1, source_kind="raw-sofa", alignment_complete=True,
                                   run_id=record["run_id"], common_duration=span)
        group["provenance"] += "；" + ("已核对整曲出现位置" if complete else "整曲分组完整性待核对")
        for region, row in zip(group["regions"], occurrences):
            key = (row["group"], base["occurrence"], row["occurrence"])
            variant = row.get("variant") or "unknown"
            data = dict(variant=variant, variant_note=row.get("variant_note", ""), machine={})
            if not complete:
                data["participate"] = False
                data["variant_note"] += "；整曲分组完整性待核对，暂不参与平均"
            points = audio.get(key)
            detail = details.get(key, {})
            decision = decisions.get(key, {})
            if row is base:
                # A local origin has no warping, but still needs other reliable
                # occurrences to produce any average.
                points = ([base["start"], base["end"]], [base["start"], base["end"]])
                quality, reason, resolution = "reliable", "本遍音频作为共同坐标原点，无字幕时间校准", .05
            elif points:
                auto = detail.get("quality", "candidate") if detail.get("quality_method") in {"chroma-mfcc-v1", "dual-spectrum-v1"} else "candidate"
                quality = decision.get("quality", auto)
                reason = ("双轨频谱；" if detail.get("quality_method") == "dual-spectrum-v1" else "原片音轨色度DTW；") + decision.get("evidence", detail.get("quality_evidence") or "尚未独立核实音频锚点")
                resolution = float(detail["resolution_seconds"])
            else:
                quality, reason, resolution = "candidate", "无可用独立音频锚点", .05
            if points:
                a, b = points
                data["mapping"] = dict(kind="audio-anchors", quality=quality, source=reason,
                    resolution_seconds=resolution,
                    points=[dict(common=round(x-base["start"], 6), absolute=y) for x, y in zip(a, b)])
            for slot, cue_id in enumerate(row["ids"]):
                if cue_id is None:
                    continue
                e = raw[cue_id]
                peers = [raw[r["ids"][slot]]["end"]-raw[r["ids"][slot]]["start"] for r in occurrences
                         if slot < len(r["ids"]) and r["ids"][slot] is not None]
                typical = statistics.median(peers)
                reason = ""
                if cue_id in pause_flags:
                    reason = "原始断句与两遍人声停顿冲突，保留原值待听校"
                elif len(peers) == 2 and max(peers) > 2*min(peers):
                    reason = "两遍时长相差超过一倍，无法只凭两遍确定哪遍异常"
                elif len(peers) >= 3 and e["end"]-e["start"] < typical/3:
                    reason = "原始时长不足同槽位中位时长的三分之一"
                elif e["end"]-e["start"] > 3*typical:
                    reason = "原始时长超过同槽位中位时长3倍，保留原值待听校"
                elif e["start"] < row["start"] or e["end"] > row["end"]:
                    reason = "原始SOFA边界超出本遍音频区间"
                data["machine"][ids[cue_id]] = dict(start=e["start"], end=e["end"],
                    status="suspect" if reason else "valid", **({"reason": reason} if reason else {}))
            region["comparison"] = data
            report.append(f"{group['id']}/{row['occurrence']} {variant}，原始SOFA{len(data['machine'])}句，音频对应{quality}，{reason if not points else data['mapping']['source']}")
    return report


def export_existing_packet(mv_dir: Path, state_file: Path, cue_map: Path, destination: Path) -> Path:
    """Bind evidence to a read-back editor state; never writes that state or API."""
    from common import find_source_video, probe_media
    from editor_handoff import editor_groups
    from phrase_structure import load_phrases
    from structure_timing import normalized_events

    state = json.loads(state_file.read_text(encoding="utf-8-sig"))
    digest = state.get("source_sha256", "")
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("需要原编辑器实际回读的source_sha256")
    source = find_source_video(mv_dir)
    events = normalized_events(read_tsv(mv_dir / "review/structure/source-events.tsv"))
    rows = load_phrases(mv_dir / "review/phrases.tsv", events, probe_media(source).duration)
    links = read_tsv(cue_map)
    ids = {r["line"]: r["cue_id"] for r in links}
    if len(ids) != len(links) or len(set(ids.values())) != len(ids):
        raise ValueError("原始句与编辑器稳定ID映射重复")
    by_id = {c["id"]: c for c in state["cues"]}
    original = {e["id"]: e for e in events}
    required = {cid for row in rows for cid in row["ids"] if cid}
    if not required.issubset(ids):
        raise ValueError("必须明确对应全部分组句，不能用行号猜测编辑器ID")
    for cid, target in ids.items():
        if cid not in original or target not in by_id or by_id[target].get("ja") != original[cid]["source_text"]:
            raise ValueError("原始歌词与编辑器正文不一致，须核对拆句和改字后再建立对应")
    groups = editor_groups(rows, ids, mv_dir.name)
    if raw_evidence(mv_dir, events, source) is None:
        raise ValueError("缺少原始SOFA来源，不生成空的平均资料包")
    attach_comparison(mv_dir, source, events, rows, groups, ids)
    existing = {g["id"]: g for g in state.get("groups", [])}
    for g in groups:
        if g["id"] in existing:
            old = existing[g["id"]]
            if [r["cue_ids"] for r in g["regions"]] != [r["cue_ids"] for r in old["regions"]]:
                raise ValueError(f"已有分组{g['id']}的对应位置不一致，保留人工分组并先核对完整出现次数")
            g["song_id"] = old["song_id"]
            if "comparison" in old:
                # Existing evidence is immutable; only re-deliver identical data.
                new_spec = dict(g["comparison"])
                old_spec = dict(old["comparison"])
                old_spec.pop("applications", None)
                if old_spec != new_spec:
                    raise ValueError("已有重复段资料来自不同运行，须保留原稿后单独合并")
            for add, prev in zip(g["regions"], old["regions"]):
                prior = prev.get("comparison", {})
                for key in ("machine", "mapping"):
                    if key in prior and prior[key] != add["comparison"].get(key):
                        raise ValueError("已有原始SOFA或音频锚点不同，不能覆盖")
                add["comparison"].update(prior)
            if "comparison" in old:
                g["comparison"] = copy.deepcopy(old["comparison"])
        else:
            used = {cid for old in existing.values() for r in old["regions"] for cid in r["cue_ids"] if cid}
            if used.intersection(cid for r in g["regions"] for cid in r["cue_ids"] if cid):
                raise ValueError("目标句已属于其他人工分组，不能重复归组")
    rendered = json.dumps(dict(source_sha256=digest, groups=groups), ensure_ascii=False, indent=2)+"\n"
    if len(rendered.encode("utf-8")) > 1024*1024:
        raise ValueError("重复段资料超过1MB")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() and destination.read_text(encoding="utf-8") != rendered:
        raise FileExistsError("已有资料包不同，请保留原包并使用新的输出文件名")
    destination.write_text(rendered, encoding="utf-8")
    return destination
