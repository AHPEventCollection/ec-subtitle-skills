"""Phrase-level MV reuse with immutable first-pass evidence and editor round trips.

No speaker classifier or approval decision lives here. A phrase plan records the
operator's audio/lyric correspondence; repeated text only supplies draft groups.
"""
from __future__ import annotations

import hashlib
import statistics
import unicodedata
from collections import defaultdict
from pathlib import Path

from structure_timing import (
    EVENT_FIELDS, interpolate, normalized_events, read_srt_against, read_tsv,
    seconds, timestamp, write_srt, write_tsv,
)

PHRASE_FIELDS = (
    "group", "occurrence", "label", "cue_ids", "start", "end", "anchors",
    "reference", "evidence", "voice_mode", "performer", "voice_status", "voice_evidence",
)
COMPARISON_FIELDS = ("variant", "variant_note", "group_complete")
USAGE_FIELDS = ("line", "group", "reference", "status", "reason")
CROSS_FIELDS = (
    "group", "occurrence", "line", "peer_count", "original_start", "original_end",
    "peer_start", "peer_end", "start_difference", "end_difference", "peer_spread", "basis",
)


def fingerprint(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def phrase_mode(output: Path) -> bool:
    marker = output / "mode.txt"
    return marker.is_file() and marker.read_text(encoding="utf-8").strip() == "phrases-v1"


def draft_phrases(events: list[dict], duration: float | None = None) -> list[dict]:
    """Draft exact-text recurrences, without claiming musical equivalence."""
    repeated: dict[str, list[dict]] = defaultdict(list)
    for event in events:
        text = unicodedata.normalize("NFKC", event["source_text"]).casefold()
        key = "".join(c for c in text if not unicodedata.category(c).startswith(("P", "Z")))
        if len(key) >= 4:
            repeated[key].append(event)
    rows = []
    for number, matches in enumerate((v for v in repeated.values() if len(v) > 1), 1):
        for occurrence, event in enumerate(matches, 1):
            rows.append(dict.fromkeys(PHRASE_FIELDS, "") | dict(
                group=f"phrase-{number:03d}", occurrence=str(occurrence),
                label=f"重复句{number}第{occurrence}次", cue_ids=event["id"],
                start=timestamp(max(0, event["start"]-1.5)),
                end=timestamp(min(duration or event["end"]+1.5, event["end"]+1.5)),
                reference="no", voice_mode="unknown", voice_status="candidate",
            ))
    return rows


def load_phrases(path: Path, events: list[dict], duration: float) -> list[dict]:
    rows = read_tsv(path)
    if rows and not set(PHRASE_FIELDS).issubset(rows[0]):
        raise ValueError("phrases.tsv字段不完整")
    known = {e["id"] for e in events}
    used, keys, references = set(), set(), set()
    result = []
    for raw in rows:
        row = {key: str(raw.get(key, "")).strip() for key in PHRASE_FIELDS}
        row.update({key: str(raw.get(key, "")).strip() for key in COMPARISON_FIELDS})
        if row["variant"] not in {"", "same", "variant", "unknown"} or row["group_complete"] not in {"", "yes", "no"}:
            raise ValueError("重复段变体或完整性字段无效")
        key = (row["group"], row["occurrence"])
        if not all(key) or key in keys:
            raise ValueError("乐句组和出现位置必须非空且唯一")
        keys.add(key)
        ids = [None if value.strip() in {"", "-"} else value.strip() for value in row["cue_ids"].split("|")]
        present = [value for value in ids if value is not None]
        if not present or len(set(present)) != len(present) or set(present) - known or used.intersection(present):
            raise ValueError("乐句句ID不存在、重复归组或区间为空")
        used.update(present)
        a, b = seconds(row["start"]), seconds(row["end"])
        if b <= a or b > duration + 0.001:
            raise ValueError("乐句边界越界或非正时长")
        anchors = [a, *[seconds(v) for v in row["anchors"].split("|") if v.strip()], b]
        if any(y <= x for x, y in zip(anchors, anchors[1:])):
            raise ValueError("乐句内部锚点必须递增并位于首尾之间")
        if row["reference"] not in {"yes", "no", ""}:
            raise ValueError("reference仅接受yes或no")
        if row["reference"] == "yes":
            if row["group"] in references:
                raise ValueError("同一乐句组只能选择一个参考，其他乐句可以另选参考")
            if not row["evidence"] or row["evidence"].endswith("待音频核对"):
                raise ValueError("选择参考前须记录实际歌词和音频对应依据")
            references.add(row["group"])
        if row["voice_mode"] not in {"", "solo", "group", "unknown"}:
            raise ValueError("演唱模式必须为solo、group或unknown")
        if row["voice_status"] not in {"", "candidate", "confirmed"}:
            raise ValueError("演唱归属状态无效")
        if row["voice_status"] == "confirmed" and (
            not row["voice_evidence"] or row["voice_mode"] in {"", "unknown"}
            or (row["voice_mode"] == "solo" and not row["performer"])
        ):
            raise ValueError("确认演唱归属需要本次音画或人工纠正依据，独唱还需稳定歌者ID")
        if row["voice_mode"] == "solo" and "|" in row["performer"]:
            raise ValueError("独唱只能记录一位歌者")
        result.append(row | dict(ids=ids, start=a, end=b, points=anchors))
    if len({r["group"] for r in result}) > 300:
        raise ValueError("相似组超过现有编辑器的300组上限")
    for group in group_rows(result).values():
        if len(group) > 16:
            raise ValueError("一个相似组超过现有编辑器的16个区间上限")
    return result


def group_rows(rows: list[dict]) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        groups[row["group"]].append(row)
    return dict(groups)


def pair_points(source: dict, target: dict, audio: dict) -> tuple[list[float], list[float], str]:
    key = (source["group"], source["occurrence"], target["occurrence"])
    if key in audio:
        a, b = audio[key]
        return a, b, getattr(audio, "methods", {}).get(key, "audio_dtw")
    if len(source["points"]) == len(target["points"]) and len(source["points"]) > 2:
        return source["points"], target["points"], "audio_phrase_anchors"
    return [source["start"], source["end"]], [target["start"], target["end"]], "boundary_ratio_only"


def map_edge(value, a, b, edge):
    # A gap has two answers at a shared cut. Use the preceding island for
    # an out-point, the following one for an in-point. Never blend the jump.
    for i in range(1,len(a)):
        dx,dy=a[i]-a[i-1],b[i]-b[i-1]
        if min(dx,dy)>.025 or max(dx,dy)<.20:
            continue
        if a[i-1]<=value<=a[i]:
            k=i if edge=="start" else i-1
            return b[k]+value-a[k]
    return interpolate(value,a,b)


def map_event(event: dict, source: dict, target: dict, audio: dict) -> tuple[dict, str]:
    a, b, basis = pair_points(source, target, audio)
    if basis == "dual-spectrum-v1" and (event["start"] < a[0] or event["end"] > a[-1]):
        raise ValueError("超出已核实的音频区间")
    if basis == "dual-spectrum-v1":
        return event | dict(start=round(map_edge(event["start"],a,b,"start"),6),
                            end=round(map_edge(event["end"],a,b,"end"),6)), basis
    return event | dict(start=round(interpolate(event["start"], a, b), 6),
                        end=round(interpolate(event["end"], a, b), 6)), basis


def crosscheck(events: list[dict], rows: list[dict], audio: dict) -> list[dict]:
    """Leave each occurrence out; never compare copied predictions to themselves."""
    by_id = {e["id"]: e for e in events}
    result = []
    for name, occurrences in group_rows(rows).items():
        for target in occurrences:
            for slot, cue_id in enumerate(target["ids"]):
                if cue_id is None:
                    continue
                predictions, bases = [], set()
                for source in occurrences:
                    if source is target or not source["evidence"] or not target["evidence"]:
                        continue
                    if slot >= len(source["ids"]) or source["ids"][slot] is None:
                        continue
                    try:
                        prediction, basis = map_event(by_id[source["ids"][slot]], source, target, audio)
                    except ValueError:
                        continue
                    if prediction["end"] <= prediction["start"]:
                        continue
                    predictions.append(prediction)
                    bases.add(basis)
                if not predictions:
                    continue
                event = by_id[cue_id]
                a = statistics.median(p["start"] for p in predictions)
                b = statistics.median(p["end"] for p in predictions)
                spread = max(max(p[k] for p in predictions) - min(p[k] for p in predictions) for k in ("start", "end"))
                result.append(dict(group=name, occurrence=target["occurrence"], line=cue_id,
                    peer_count=len(predictions), original_start=timestamp(event["start"]),
                    original_end=timestamp(event["end"]), peer_start=timestamp(a), peer_end=timestamp(b),
                    start_difference=round(event["start"]-a, 6), end_difference=round(event["end"]-b, 6),
                    peer_spread=round(spread, 6), basis="|".join(sorted(bases))))
    return result


def transfer_phrases(events: list[dict], edited: list[dict], rows: list[dict], audio: dict) -> tuple[list[dict], list[dict]]:
    result = [dict(e) for e in edited]
    indices = {e["id"]: i for i, e in enumerate(events)}
    usage = [dict(line=e["id"], group="", reference="", status="local_review", reason="unique_or_unmatched") for e in events]
    for name, occurrences in group_rows(rows).items():
        reference = next((r for r in occurrences if r["reference"] == "yes"), None)
        if reference:
            selected = [edited[indices[cue_id]] for cue_id in reference["ids"] if cue_id]
            if any(right["start"] < left["end"]-.001 for left, right in zip(selected, selected[1:])):
                raise ValueError("参考乐句自身存在重叠或倒序，先校正参考再推广")
        for target in occurrences:
            for slot, cue_id in enumerate(target["ids"]):
                if cue_id is None:
                    continue
                index = indices[cue_id]
                item = usage[index]
                item["group"] = name
                if target is reference:
                    item.update(status="reference", reference=cue_id, reason="selected_phrase_reference")
                    continue
                if any(abs(edited[index][k]-events[index][k]) > .001 for k in ("start", "end")):
                    item.update(status="manual", reason="preserved_target_edit")
                    continue
                if reference is None or not target["evidence"] or target["evidence"].endswith("待音频核对"):
                    item["reason"] = "correspondence_or_reference_pending"
                    continue
                if slot >= len(reference["ids"]) or reference["ids"][slot] is None:
                    item["reason"] = "extra_phrase_has_no_reference"
                    continue
                source_id = reference["ids"][slot]
                item["reference"] = source_id
                try:
                    mapped, basis = map_event(edited[indices[source_id]], reference, target, audio)
                except ValueError:
                    item["reason"] = "reference_outside_audio_region"
                    continue
                if mapped["end"] <= mapped["start"]:
                    item["reason"] = "invalid_audio_mapping"
                    continue
                result[index].update(start=mapped["start"], end=mapped["end"])
                item.update(status="mapped", reason=basis)
    for i, (left, right) in enumerate(zip(result, result[1:])):
        if right["start"] < left["end"]-.001:
            for j in (i, i+1):
                usage[j]["reason"] += ";overlap_needs_local_review"
    return result, usage


def prepare_phrases(events: list[dict], plan: Path, duration: float, output: Path) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    if (output / "selection.tsv").exists() and not phrase_mode(output):
        raise ValueError("已有旧整轮参考，请保留旧结构目录后再建立乐句版本")
    if not plan.exists():
        from phrase_discovery import discover
        write_tsv(plan, discover(events, duration, plan.parent.parent/"work/vocals.wav"), PHRASE_FIELDS + COMPARISON_FIELDS)
    rows = load_phrases(plan, events, duration)
    original = output / "source-events.tsv"
    if original.exists():
        if normalized_events(read_tsv(original)) != normalized_events(events):
            raise ValueError("初稿已经变化，请保留原编辑稿并重新核对乐句对应关系")
    else:
        write_tsv(original, events, EVENT_FIELDS)
    reference = output / "reference.srt"
    if not reference.exists():
        write_srt(reference, events)
    else:
        read_srt_against(reference, events)
    (output / "mode.txt").write_text("phrases-v1\n", encoding="utf-8")
    report = output / "review.txt"
    report.write_text("\n".join([
        "整曲结构与乐句复用", f"共{len(events)}句，{len(group_rows(rows))}组对应乐句",
        "先核对整曲完整分组与变体，默认reference=no；各遍原始SOFA和音频锚点交给现有编辑器并列查看及平均预览",
        "草拟分组需核对音频、变词及遗漏，确认后补充evidence和区间边界，核实全曲后填写group_complete=yes",
        "reference.srt保留整曲，不截短媒体；现有编辑器的校对ASS由structure-editor-export生成",
        "时间和演唱归属分别保存；演唱者不随重复结构自动复制",
        "校对保存后导回，生成整曲候选；全曲只沿用原有一次人工确认", "",
    ]), encoding="utf-8")
    return dict(reference=reference, report=report)


class AudioMaps(dict):
    def __init__(self):
        super().__init__()
        self.methods = {}


def audio_maps(output: Path, plan: Path, source: Path) -> dict:
    table = output / "audio-pairs.tsv"
    if not table.exists():
        return {}
    meta = {r["key"]: r["value"] for r in read_tsv(output / "audio-input.tsv")}
    stat = source.stat()
    if meta != {"plan": fingerprint(plan), "source": str(source.resolve()),
                "size": str(stat.st_size), "mtime_ns": str(stat.st_mtime_ns)}:
        raise ValueError("音频对应关系已过期，请重新运行structure-audio或明确停用旧audio-pairs.tsv")
    result = AudioMaps()
    for row in read_tsv(table):
        a = [seconds(v) for v in row["source_points"].split("|")]
        b = [seconds(v) for v in row["target_points"].split("|")]
        if len(a) != len(b) or len(a) < 2 or any(y <= x for p in (a, b) for x, y in zip(p, p[1:])):
            raise ValueError("音频对应锚点无效")
        key = (row["group"], row["source"], row["target"])
        result[key] = (a, b)
        reverse = (key[0], key[2], key[1])
        result[reverse] = (b, a)
        if row.get("quality_method")=="dual-spectrum-v1":
            result.methods[key] = result.methods[reverse] = "dual-spectrum-v1"
    return result


def proposed_phrases(events: list[dict], plan: Path, duration: float, output: Path,
                     source: Path, *, write: bool = True) -> tuple[list[dict], list[dict]]:
    original = normalized_events(read_tsv(output / "source-events.tsv"))
    if normalized_events(events) != original:
        raise ValueError("初稿已变化，旧编辑器映射不能继续应用")
    rows = load_phrases(plan, original, duration)
    edited = read_srt_against(output / "reference.srt", original)
    audio = audio_maps(output, plan, source)
    result, usage = transfer_phrases(original, edited, rows, audio)
    from vocal_refine import apply_refinement
    apply_refinement(output, original, result, usage, duration)
    target = output / "structure-candidate.srt"
    baseline = output / "candidate-events.tsv"
    if write:
        # A user may have edited the final candidate since the last propagation.
        # Keep both manually changed boundaries, rather than replacing the file.
        if target.exists():
            if not baseline.exists():
                raise ValueError("已有整曲候选缺少制作基线，不能覆盖")
            old = normalized_events(read_tsv(baseline))
            manual = read_srt_against(target, old)
            previous_usage = {r["line"]: r for r in read_tsv(output / "usage.tsv")}
            for i, (before, after) in enumerate(zip(old, manual)):
                if previous_usage.get(after["id"], {}).get("status") == "manual" or any(abs(before[k]-after[k]) > .001 for k in ("start", "end")):
                    result[i].update(start=after["start"], end=after["end"])
                    usage[i].update(status="manual", reason="preserved_final_candidate_edit")
        for i in range(len(result)-1):
            if usage[i]["reason"]=="local_sofa_checked_shared_end" and usage[i+1]["status"]=="manual":
                result[i] = dict(original[i])
                usage[i]["reason"] = "manual_neighbour_conflict"
            if result[i]["end"] > result[i+1]["start"]:
                for j in (i,i+1):
                    if usage[j]["reason"].startswith("local_sofa_checked"):
                        result[j] = dict(original[j])
                        usage[j]["reason"] = "manual_neighbour_conflict"
        write_srt(target, result)
        write_tsv(baseline, result, EVENT_FIELDS)
        write_tsv(output / "usage.tsv", usage, USAGE_FIELDS)
        checks = crosscheck(original, rows, audio)
        write_tsv(output / "crosscheck.tsv", checks, CROSS_FIELDS)
        write_tsv(output / "proposal-input.tsv", [dict(key=k, value=v) for k, v in {
            "plan": fingerprint(plan), "reference": fingerprint(output / "reference.srt"),
            "audio": fingerprint(output / "audio-pairs.tsv") if (output / "audio-pairs.tsv").exists() else "",
            **({"edges": fingerprint(output / "edge-review.tsv")} if (output / "edge-review.tsv").exists() else {}),
        }.items()], ("key", "value"))
        counts = {s: sum(u["status"] == s for u in usage) for s in ("reference", "mapped", "manual", "local_review")}
        differences = sorted(checks, key=lambda r: max(abs(r["start_difference"]), abs(r["end_difference"])), reverse=True)
        lines = ["乐句复用与交叉检查", f"参考{counts['reference']}句，映射{counts['mapped']}句，保留人工调整{counts['manual']}句，独有或待核对{counts['local_review']}句",
            "交叉检查只使用不可变初稿与其他出现位置的音频对应，不用复制后的结果验证自身",
            "下面列出偏差较大的位置，偏差是复查线索，不自动判定某遍唱错或字幕错误"]
        lines += [f"第{r['line']}句 {r['original_start']}至{r['original_end']}，其他{r['peer_count']}处预测起止偏差{r['start_difference']:+.3f}/{r['end_difference']:+.3f}秒，依据{r['basis']}" for r in differences[:12]]
        if (output / "edge-review.tsv").exists():
            lines.append("局部复核，原始时点和建议均按完整视频秒数记录")
            for r in read_tsv(output / "edge-review.tsv"):
                i = next(i for i,e in enumerate(result) if e["id"]==r["line"])
                edge = {"start":"开始","end":"结束","interval":"区间"}[r["edge"]]
                adopted = usage[i]["reason"].startswith("local_sofa_checked") and r["proposed"]
                detail = ("初稿检测" if r["edge"]=="interval" else
                          f'{r["original"]} → {r["proposed"]}' if adopted else "保留原值或人工调整")
                lines.append(f'第{r["line"]}句{edge}　{detail}　{r["basis"]}')
        for name, occurrences in group_rows(rows).items():
            singers = {r["performer"] for r in occurrences if r["performer"]}
            if len(singers) > 1:
                lines.append(f"{name}出现不同歌者标记，各次归属独立保留，请核对换人或误认")
        (output / "transfer.txt").write_text("\n".join(lines)+"\n", encoding="utf-8")
    else:
        expected = {"plan": fingerprint(plan), "reference": fingerprint(output / "reference.srt"),
                    "audio": fingerprint(output / "audio-pairs.tsv") if (output / "audio-pairs.tsv").exists() else "",
            **({"edges": fingerprint(output / "edge-review.tsv")} if (output / "edge-review.tsv").exists() else {})}
        if {r["key"]: r["value"] for r in read_tsv(output / "proposal-input.tsv")} != expected:
            raise ValueError("乐句、参考或音频映射已变化，请重新生成整曲候选，人工调整将保留")
        result = normalized_events(read_tsv(baseline))
        usage = read_tsv(output / "usage.tsv")
        read_srt_against(target, result)
    return result, usage
