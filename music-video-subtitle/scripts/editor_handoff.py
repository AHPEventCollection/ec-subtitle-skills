"""MV candidate handoff to the existing mv-review local ASS editor.

Creates its native embedded review record, verified against the real JS parser
in integration tests. Formal/manual master.ass is never an input or output.
"""
from __future__ import annotations

import copy
import json
import math
import os
import shutil
from pathlib import Path
from urllib.parse import quote, unquote

from phrase_structure import fingerprint, group_rows, load_phrases
from structure_timing import normalized_events, read_srt_against, read_tsv, write_srt, write_tsv

MARK = "; EC-SUBTITLE-REVIEW-V1 "
FORMAT = ["layer", "start", "end", "style", "name", "marginl", "marginr", "marginv", "effect", "text"]
HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Bilingual,Arial,57,&H00FFFFFF,&H0000FFFF,&H00101010,&H80000000,0,0,0,0,100,100,0,0,1,3,1,2,80,80,58,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def centiseconds(value: float) -> float:
    return math.floor(value*100+.5)/100


def ass_time(value: float) -> str:
    cs = math.floor(value*100+.5)
    return f"{cs//360000}:{cs//6000%60:02d}:{cs//100%60:02d}.{cs%100:02d}"


def editor_groups(rows: list[dict], mapping: dict[str, str], song: str) -> list[dict]:
    return [dict(id=name, label=occurrences[0]["label"] or name, song_id=song,
                 provenance="MVSkill乐句对应候选，音频和演唱归属依据保留在原工程", confirmed=False,
                 regions=[dict(label=r["label"] or r["occurrence"], start=r["start"], end=r["end"],
                               cue_ids=[mapping[value] if value else None for value in r["ids"]]) for r in occurrences])
            for name, occurrences in group_rows(rows).items() if len(occurrences) > 1]


def make_editor_state(events: list[dict], rows: list[dict], digest: str, song: str,
                      identity_digest: str | None = None) -> dict:
    lines = HEADER.splitlines(keepends=True)
    cues, mapping = [], {}
    voice_rows = {value: r for r in rows for value in r["ids"] if value}
    for number, event in enumerate(events, 1):
        if any(c in event[k] for k in ("source_text", "translation") for c in ("{", "}", "\\", "\n", "\r")):
            raise ValueError("候选含ASS控制符或行内换行，需要先明确断句，不能有损转换")
        a, b = centiseconds(event["start"]), centiseconds(event["end"])
        if b <= a:
            raise ValueError("候选精度转为ASS后非正时长，请先核对短句")
        values = [event["translation"], event["source_text"]]
        raw_parts = [r"{\fs80\c&H007AD7FF&}"+values[0], r"{\fs57\c&H00FFFFFF&}"+values[1]]
        raw_text = r"\N".join(raw_parts)
        fields = ["0", ass_time(a), ass_time(b), "Bilingual", "", "0", "0", "0", "", raw_text]
        source_line = len(lines)
        lines.append("Dialogue: "+",".join(fields)+"\n")
        cue_id = f"mv-{(identity_digest or digest)[:16]}-{event['id']}"
        mapping[event["id"]] = cue_id
        voice = voice_rows.get(event["id"], {})
        role = voice.get("performer", "")
        if role and voice.get("voice_status") != "confirmed":
            role = "候选/"+role
        if any(c in role for c in ",\r\n"):
            raise ValueError("歌者标记含ASS角色不支持的字符")
        cues.append(dict(id=cue_id, index=number, sourceLine=source_line, prefix="Dialogue: ",
            format=FORMAT, fields=fields, originalText=raw_text, style="Bilingual",
            originalStart=a, originalEnd=b, flags=[], note=voice.get("voice_evidence", ""), role=role,
            lines=[dict(raw=raw, text=text, start=a, end=b, rerecognize=False) for raw, text in zip(raw_parts, values)],
            start=a, end=b, zh=values[0], ja=values[1], text="\n".join(values)))
    style = dict(primarycolour="&H00FFFFFF", secondarycolour="&H0000FFFF",
                 outlinecolour="&H00101010", backcolour="&H80000000")
    return dict(format="ec-ass-review", schema=1, version="1.3.0", revision="local-"+digest,
        source_sha256=digest, cues=cues, groups=editor_groups(rows, mapping, song),
        assDocument=dict(lines=lines, styles={"Bilingual": style}, eventFormat=FORMAT, newline="\n"))


def serialize_body(state: dict) -> str:
    lines = list(state["assDocument"]["lines"])
    for cue in state["cues"]:
        # These generated two-line candidates use one common range. Complex
        # authored ASS remains owned by the existing ASS workflow.
        parts = cue["lines"]
        if len(parts) != 2 or any(p["text"] != cue[k] for p, k in zip(parts, ("zh", "ja"))):
            raise ValueError("编辑器双语正文与校对记录不一致")
        if any(p["start"] != cue["start"] or p["end"] != cue["end"] for p in parts):
            raise ValueError("上下行独立时间需要人工合并后再回灌本次乐句候选")
        if cue["start"] == cue["originalStart"] and cue["end"] == cue["originalEnd"] and cue["role"] == cue["fields"][4]:
            continue
        fields = list(cue["fields"])
        fields[1], fields[2], fields[4] = ass_time(cue["start"]), ass_time(cue["end"]), cue["role"]
        lines[cue["sourceLine"]] = cue["prefix"]+",".join(fields)+"\n"
    return "".join(lines)


def serialize_editor(state: dict) -> str:
    body = serialize_body(state)
    record = json.dumps(dict(schema=1, state=state), ensure_ascii=False, separators=(",", ":"))
    return body+"\n"+MARK+quote(record, safe="~()*!.'-")+"\n"


def export_editor(mv_dir: Path, source_video: Path, duration: float, *, target: str = "reference") -> Path:
    output = mv_dir / "review" / "structure"
    filename = "reference.srt" if target == "reference" else "structure-candidate.srt"
    source = output / filename
    original = normalized_events(read_tsv(output / "source-events.tsv"))
    events = read_srt_against(source, original)
    plan = mv_dir / "review" / "phrases.tsv"
    rows = load_phrases(plan, original, duration)
    digest = fingerprint(source)
    state = make_editor_state(events, rows, digest, mv_dir.name, fingerprint(output / "source-events.tsv"))
    from repeat_evidence import attach_comparison, immutable_groups
    report = attach_comparison(mv_dir, source_video, original, rows, state["groups"],
                               {e["id"]: c["id"] for e, c in zip(events, state["cues"])})
    # Continue editor-owned annotations and adoption records after time import.
    previous_return = output / f"editor-{target}-last-return.json"
    if previous_return.exists():
        previous = json.loads(previous_return.read_text(encoding="utf-8"))
        if previous["candidate_sha256"] != digest:
            raise ValueError("上次编辑器回灌后候选又有变化，先合并人工记录再导出")
        old = previous["state"]
        if immutable_groups(old["groups"]) != immutable_groups(state["groups"]):
            raise ValueError("上次回灌后原始分组资料变化，须先合并人工参与和采用记录")
        state["groups"] = old["groups"]
        for cue, prior in zip(state["cues"], old["cues"]):
            if cue["id"] != prior["id"]:
                raise ValueError("回灌后稳定句ID已变化")
            for key in ("flags", "note", "role"):
                cue[key] = prior[key]
    preview = mv_dir / "review" / "editor" / target
    preview.mkdir(parents=True, exist_ok=True)
    target_file = preview / f"{source_video.stem}.ass"
    rendered = serialize_editor(state)
    packet = dict(source_sha256=digest, groups=state["groups"])
    packet_text = json.dumps(packet, ensure_ascii=False, indent=2)+"\n"
    if len(packet_text.encode("utf-8")) > 1024*1024:
        raise ValueError("重复段资料超过编辑器1MB上限，请缩减音频锚点密度")
    if target_file.exists() and target_file.read_text(encoding="utf-8-sig") != rendered:
        previous_meta = output / f"editor-{target}.tsv"
        previous = {r["key"]: r["value"] for r in read_tsv(previous_meta)} if previous_meta.is_file() else {}
        if fingerprint(target_file) != previous.get("export_sha256"):
            raise FileExistsError(f"已有编辑器稿已被改动，先回读并保留人工文件，不能覆盖：{target_file}")
    # Same-volume hard links bind the existing media without a second physical
    # source copy or transcoding. They live outside the unique preview source.
    for asset in (source_video, source_video.with_suffix(".waveform.json")):
        if not asset.is_file():
            raise FileNotFoundError(f"编辑器缺少同时间基准素材：{asset}")
        destination = preview / asset.name
        if destination.exists():
            if not os.path.samefile(asset, destination):
                raise FileExistsError(f"编辑器素材已另有内容，不能覆盖：{destination}")
        else:
            os.link(asset, destination)
    target_file.write_text(rendered, encoding="utf-8", newline="")
    baseline = output / f"editor-{target}-baseline.json"
    baseline.write_text(json.dumps(state, ensure_ascii=False)+"\n", encoding="utf-8")
    (preview / "groups.json").write_text(packet_text, encoding="utf-8")
    (output / "重复段资料说明.txt").write_text("\n".join(report)+"\n", encoding="utf-8")
    write_tsv(output / f"editor-{target}.tsv", [dict(key=k, value=v) for k, v in {
        "source": filename, "source_sha256": digest, "plan_sha256": fingerprint(plan),
        "video": str(source_video.resolve()), "duration": str(duration),
        "export_sha256": fingerprint(target_file),
        "baseline_sha256": fingerprint(baseline),
    }.items()], ("key", "value"))
    (output / "编辑器交接.txt").write_text("\n".join([
        "使用现有字幕编辑器的本地ASS入口", f"本轮字幕 {target_file}", f"视频 {source_video}",
        "波形使用与视频同名的waveform.json，全部保持完整视频的时间基准",
        "校对ASS内含对应句、稳定ID及可验证的原始SOFA和音频锚点；groups.json供原编辑器补充资料入口使用，不作用户报告",
        "本轮目录内字幕、视频和波形同名，媒体为原片硬链接，不额外复制片源；重新打开时优先选择已保存的reviewed.ass",
        "F2保存后由助手读取实际reviewed.ass，用structure-editor-import回灌，不把浏览器缓存当成保存",
        "本次自动回灌只更新时间，改字、增删句或重分组须先回读并更新对应关系，原校对稿保留",
        "文件和协议检查不替代用户听校，未自动播放或批准", "",
    ]), encoding="utf-8")
    return target_file


def import_editor(mv_dir: Path, reviewed: Path, *, target: str = "reference") -> Path:
    output = mv_dir / "review" / "structure"
    meta = {r["key"]: r["value"] for r in read_tsv(output / f"editor-{target}.tsv")}
    source = output / meta["source"]
    plan = mv_dir / "review" / "phrases.tsv"
    if fingerprint(source) != meta["source_sha256"] or fingerprint(plan) != meta["plan_sha256"]:
        raise ValueError("制作候选或乐句关系已经变化，旧编辑器稿须先合并，不能覆盖")
    original = normalized_events(read_tsv(output / "source-events.tsv"))
    events = read_srt_against(source, original)
    rows = load_phrases(plan, original, float(meta["duration"]))
    baseline_file = output / f"editor-{target}-baseline.json"
    if "baseline_sha256" in meta:
        if fingerprint(baseline_file) != meta["baseline_sha256"]:
            raise ValueError("编辑器导出基线已变化")
        expected = json.loads(baseline_file.read_text(encoding="utf-8"))
    else:
        expected = make_editor_state(events, rows, meta["source_sha256"], mv_dir.name)
    raw = reviewed.read_text(encoding="utf-8-sig")
    position = raw.rfind("\n"+MARK)
    if position < 0:
        raise ValueError("校对ASS缺少现有编辑器的稳定ID记录")
    record = json.loads(unquote(raw[position+1+len(MARK):].strip()))
    state = record["state"]
    if record.get("schema") != 1 or state.get("source_sha256") != meta["source_sha256"]:
        raise ValueError("校对稿来源版本不一致")
    from repeat_evidence import immutable_groups
    if state.get("assDocument") != expected["assDocument"] or immutable_groups(state.get("groups", [])) != immutable_groups(expected["groups"]):
        raise ValueError("校对稿增删句、样式或分组已变化，请保留校对稿并先重新建立对应关系")
    cues = state.get("cues", [])
    if [c.get("id") for c in cues] != [c["id"] for c in expected["cues"]]:
        raise ValueError("校对稿句ID或顺序变化，需要先重新匹配")
    result = copy.deepcopy(events)
    for i, (cue, baseline) in enumerate(zip(cues, expected["cues"])):
        for key in ("sourceLine", "prefix", "format", "fields", "originalText", "style", "originalStart", "originalEnd", "zh", "ja", "text"):
            if cue.get(key) != baseline.get(key):
                raise ValueError("校对稿正文或原始映射变化，需要先回读文字修改，不能静默丢弃")
        if len(cue.get("lines", [])) != 2 or any(a.get(k) != b[k] for a, b in zip(cue["lines"], baseline["lines"]) for k in ("raw", "text")):
            raise ValueError("校对稿分行正文变化，需要重新匹配")
        if any(c in cue.get("role", "") for c in ",\r\n"):
            raise ValueError("校对稿角色字段无效")
        a, b = float(cue["start"]), float(cue["end"])
        if not math.isfinite(a+b) or a < 0 or b <= a or b > float(meta["duration"])+.001:
            raise ValueError("校对稿时间无效或超过完整视频")
        if any(cue[k] != baseline[k] for k in ("start", "end")):
            result[i].update(start=a, end=b)
    if serialize_body(state) != raw[:position]:
        raise ValueError("校对ASS可见正文与内嵌记录不一致，拒绝旧记录覆盖")
    # Preserve the human file, including flags and role notes, before changing a
    # derived candidate. It is evidence, not a new approval flag.
    number = 1
    while (output / f"editor-return.v{number:02d}.ass").exists():
        number += 1
    saved = output / f"editor-return.v{number:02d}.ass"
    shutil.copy2(reviewed, saved)
    write_tsv(output / f"editor-notes.v{number:02d}.tsv", [dict(
        line=event["id"], role=cue["role"], flags="|".join(cue.get("flags", [])), note=cue.get("note", ""),
    ) for event, cue in zip(events, cues)], ("line", "role", "flags", "note"))
    write_srt(source, result)
    (output / f"editor-{target}-last-return.json").write_text(json.dumps(dict(
        candidate_sha256=fingerprint(source), state=state), ensure_ascii=False)+"\n", encoding="utf-8")
    return source
