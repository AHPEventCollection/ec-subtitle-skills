"""Portable sentence timing exchange. Standard library only; no media upload.

This file is intentionally copied into each independently installable subtitle skill.
"""
from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import io
import json
import math
import os
import re
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = "ec-retime/1"
SRT = re.compile(r"(?m)^(\d{2,}:\d{2}:\d{2}[,.]\d{3})([ \t]*-->[ \t]*)(\d{2,}:\d{2}:\d{2}[,.]\d{3})([^\r\n]*)(?=\r?$)")


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def digest(value):
    return hashlib.sha256(value).hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def safe(root, relative):
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()) or path == root.resolve():
        raise ValueError("路径必须位于所选工程内")
    return path


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".retime-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def milliseconds(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("时间必须是有限数值")
    return round(value * 1000)


def parse_time(text):
    h, m, s = text.strip().replace(",", ".").split(":")
    if int(m) >= 60 or float(s) >= 60:
        raise ValueError("非法时间戳")
    return round((int(h) * 3600 + int(m) * 60 + float(s)) * 1000)


def timestamp(ms, ass=False):
    h, rest = divmod(ms, 3600000)
    m, rest = divmod(rest, 60000)
    s, fraction = divmod(rest, 1000)
    return f"{h}:{m:02}:{s:02}.{fraction // 10:02}" if ass else f"{h:02}:{m:02}:{s:02},{fraction:03}"


def validate(cues, duration, quantum=1):
    if type(duration) is not int or duration <= 0 or not cues:
        raise ValueError("需要正数时长与至少一句字幕")
    seen = set()
    previous = -1
    for cue in cues:
        a, b = cue["start_ms"], cue["end_ms"]
        if type(a) is not int or type(b) is not int or a % quantum or b % quantum:
            raise ValueError("时间精度非法")
        if not 0 <= a < b <= duration:
            raise ValueError("起止时间非法或越界")
        if a < previous:
            raise ValueError("字幕时间重叠或顺序错误")
        if not isinstance(cue["id"], str) or cue["id"] in seen:
            raise ValueError("字幕ID无效或重复")
        seen.add(cue["id"])
        previous = b


def rows(data):
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig")), delimiter="\t")
    return reader.fieldnames, list(reader)


def subtitle(data, kind):
    text = data.decode("utf-8-sig")
    result, refs = [], []
    if kind == "ass":
        format_fields = None
        in_events = False
        groups = {}
        for line_number, line in enumerate(text.splitlines(keepends=True)):
            if line.strip().startswith("["):
                in_events = line.strip().lower() == "[events]"
            if in_events and line.startswith("Format:"):
                format_fields = [x.strip().lower() for x in line.split(":", 1)[1].split(",")]
            if in_events and line.startswith("Dialogue:"):
                if not format_fields or format_fields[-1] != "text":
                    raise ValueError("ASS需要明确的Events Format，Text必须是末列")
                fields = line.split(":", 1)[1].split(",", len(format_fields) - 1)
                si, ei = format_fields.index("start"), format_fields.index("end")
                key = (parse_time(fields[si]), parse_time(fields[ei]))
                if key not in groups:
                    groups[key] = len(result)
                    result.append({"id": f"cue-{len(result)+1}", "start_ms": key[0], "end_ms": key[1], "source_text": "", "translation": ""})
                i = groups[key]
                display = re.sub(r"\{[^}]*\}", "", fields[-1].strip()).replace(r"\N", "\n").replace(r"\n", "\n")
                result[i]["source_text"] += ("\n" if result[i]["source_text"] else "") + display
                refs.append((line_number, i, si, ei, len(format_fields)))
    else:
        for i, match in enumerate(SRT.finditer(text)):
            body = text[match.end():].lstrip("\r\n").split("\n\n", 1)[0].split("\r\n\r\n", 1)[0].strip()
            parts = body.splitlines()
            result.append({"id": f"cue-{i+1}", "start_ms": parse_time(match[1]), "end_ms": parse_time(match[3]), "source_text": "\n".join(parts[1:]) if len(parts)>1 else body, "translation": parts[0] if len(parts)>1 else ""})
    return result, refs


def replace_subtitle(data, kind, cues):
    text = data.decode("utf-8-sig")
    if kind == "ass":
        _, refs = subtitle(data, kind)
        lines = text.splitlines(keepends=True)
        for line_num, cue_num, si, ei, count in refs:
            head, body = lines[line_num].split(":", 1)
            fields = body.split(",", count - 1)
            for fi, field in [(si, "start_ms"), (ei, "end_ms")]:
                old = fields[fi]
                fields[fi] = old[:len(old)-len(old.lstrip())] + timestamp(cues[cue_num][field], True) + old[len(old.rstrip()):]
            lines[line_num] = head + ":" + ",".join(fields)
        text = "".join(lines)
    else:
        iterator = iter(cues)
        def replace(match):
            cue = next(iterator)
            return timestamp(cue["start_ms"]) + match[2] + timestamp(cue["end_ms"]) + match[4]
        text = SRT.sub(replace, text)
    return (b"\xef\xbb\xbf" if data.startswith(b"\xef\xbb\xbf") else b"") + text.encode("utf-8")


def snapshot(root, config):
    kind = config["kind"]
    files = {}
    def read(relative, optional=False):
        path = safe(root, relative)
        data = path.read_bytes() if path.exists() else None
        if data is None and not optional:
            raise ValueError(f"缺少文件：{relative}")
        files[relative] = data
        return data
    target = config["target"]
    data = read(target)
    duration = config["duration_ms"]
    section_start = 0
    context_offset = 0
    if kind == "concert":
        package = json.loads(read("input.json"))
        # Include approval/report state so a review performed after export conflicts too.
        for path in ["report.json", "review_decision.json", "gate_report.json", "status.json"]:
            read(path, True)
        section_start = milliseconds(package["section_start"])
        duration = milliseconds(package["section_end"]) - section_start
        context_offset = section_start - milliseconds(package["audio_context_origin"])
        doc = json.loads(data)
        events = doc if isinstance(doc, list) else doc["events"]
        cues = [{"id": e["id"], "start_ms": milliseconds(e["start"]), "end_ms": milliseconds(e["end"]), "source_text": e.get("source_text", e.get("text", "")), "translation": e.get("translation", ""), "role": e.get("role", "")} for e in events]
    else:
        cues, _ = subtitle(data, "ass" if kind == "ass" else "srt")
        if kind == "official":
            _, frozen = rows(read("review/official-subtitle/source-cues.tsv"))
            _, translated = rows(read("review/official-subtitle/translation.tsv"))
            if len(frozen) != len(cues) or len(translated) != len(cues):
                raise ValueError("官方候选与冻结事件数量不同")
            for cue, source, row in zip(cues, frozen, translated):
                if any(source[k] != row[k] for k in ["line", "japanese"]):
                    raise ValueError("官方冻结行或原文被修改")
                if (cue["start_ms"], cue["end_ms"], cue["source_text"], cue["translation"]) != (int(row["start_ms"]), int(row["end_ms"]), row["japanese"], row["chinese"].strip()):
                    raise ValueError("候选与translation.tsv不一致，请先使用官方候选流程修复")
    quantum = 10 if kind == "ass" else 1
    validate(cues, duration, quantum)
    source_key = digest(encoded({k: config[k] for k in ["kind", "target"]}))[:24]
    revision_path = f".retime/{source_key}.json"
    state = read(revision_path, True)
    revision = json.loads(state)["revision"] if state else 0
    hashes = {k: digest(v) if v is not None else None for k,v in files.items()}
    if config.get("media"):
        with safe(root, config["media"]).open("rb") as media:
            hashes["media:" + config["media"]] = hashlib.file_digest(media, "sha256").hexdigest()
    source_hash = digest(encoded({"config":config, "files":hashes}))
    bundle = {"schema": SCHEMA, "bundle_id":source_hash, "source_hash":source_hash, "base_revision": revision, "title":config["title"], "kind": kind, "duration_ms":duration, "section_start_ms":section_start, "context_audio_offset_ms":context_offset, "quantum_ms":quantum, "cues":cues}
    return bundle, files, revision_path


def export_bundle(root, config, out):
    if config["kind"] == "concert":
        from song_sofa import require_song_sofa
        require_song_sofa(root)
    if safe(root, ".retime/import.lock").exists():
        raise ValueError("工程存在进行中或中断的导入，请先检查事务备份")
    config = dict(config)
    for name in ["target", "media"]:
        if config.get(name):
            config[name] = safe(root, config[name]).relative_to(root.resolve()).as_posix()
    bundle, files, _ = snapshot(root, config)
    protected = {safe(root, name) for name in files}
    if out.suffix.lower() != ".json" or out.resolve() in protected or out.with_suffix(".source.json").resolve() in protected:
        raise ValueError("审核包必须使用独立JSON路径，不能覆盖任何工程输入")
    atomic(out, encoded(bundle))
    # Never upload this companion; it resolves task files only at explicit import.
    atomic(out.with_suffix(".source.json"), encoded({"config": config, "bundle": bundle}))
    return bundle


def apply_patch(root, source_path, patch_path, allow_ass=False, dry_run=False):
    source, patch = read_json(source_path), read_json(patch_path)
    config, original = source["config"], source["bundle"]
    lock = safe(root, ".retime/import.lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as error:
        raise ValueError("存在进行中或中断的导入；检查.retime事务和备份后再恢复，不能并发写回") from error
    keep_lock = False
    try:
        os.close(fd)
        current, files, revision_path = snapshot(root, config)
        if current != original:
            raise ValueError("源版本不匹配：任务文件、审核或时间基准已变化，请重新导出")
        for key in ["schema", "bundle_id", "source_hash", "base_revision"]:
            if patch.get(key) != current[key]:
                raise ValueError(f"补丁源版本不匹配：{key}")
        if set(patch) - {"schema", "bundle_id", "source_hash", "base_revision", "web_revision", "cues"}:
            raise ValueError("补丁含非时间字段")
        updates = patch.get("cues")
        if not isinstance(updates, list) or len(updates) != len(current["cues"]):
            raise ValueError("补丁必须包含完整有序字幕ID")
        revised = copy.deepcopy(current["cues"])
        for cue, change in zip(revised, updates):
            if set(change) != {"id", "start_ms", "end_ms"} or change["id"] != cue["id"]:
                raise ValueError("补丁不可修改正文、ID或顺序")
            cue.update(change)
        validate(revised, current["duration_ms"], current["quantum_ms"])
        changed = revised != current["cues"]
        if not changed:
            return {"applied":False, "reason":"no_changes"}
        if config["kind"] == "ass" and not allow_ass:
            raise ValueError("已有ASS受保护；明确使用--allow-existing-ass才会仅改Dialogue时间")
        writes = {}
        target = config["target"]
        now = datetime.now(timezone.utc).isoformat()
        if config["kind"] == "concert":
            doc = json.loads(files[target])
            events = doc if isinstance(doc, list) else doc["events"]
            for event, cue in zip(events, revised):
                event["start"], event["end"] = cue["start_ms"]/1000, cue["end_ms"]/1000
            writes[target] = encoded(doc)
            status = json.loads(files["status.json"]) if files["status.json"] else {}
            entry = {"status":"needs_review", "reason":"retime_patch_applied", "at": now}
            status.update(entry, updated_at=now, history=status.get("history", [])+[entry])
            writes["status.json"] = encoded(status)
            if files["review_decision.json"]:
                decision = json.loads(files["review_decision.json"])
                decision.update(decision="stale", invalidated_at=now, invalidated_reason="retime_patch_applied")
                writes["review_decision.json"] = encoded(decision)
        else:
            writes[target] = replace_subtitle(files[target], "ass" if config["kind"] == "ass" else "srt", revised)
            if config["kind"] == "official":
                relative = "review/official-subtitle/translation.tsv"
                fields, translated = rows(files[relative])
                for row, cue in zip(translated, revised):
                    row["start_ms"], row["end_ms"] = str(cue["start_ms"]), str(cue["end_ms"])
                output = io.StringIO(newline="")
                writer = csv.DictWriter(output, fieldnames=fields, delimiter="\t", lineterminator="\n")
                writer.writeheader()
                writer.writerows(translated)
                writes[relative] = output.getvalue().encode("utf-8")
        receipt = {"schema":SCHEMA, "applied":True, "source_hash":current["source_hash"], "base_revision":current["base_revision"], "revision":current["base_revision"]+1, "at":now, "approval":"needs_review", "changed_cues":sum(a!=b for a,b in zip(revised,current["cues"]))}
        writes[revision_path] = encoded(receipt)
        if dry_run:
            return {**receipt, "applied":False, "dry_run":True, "files":list(writes)}
        transaction = ".retime/transactions/" + uuid.uuid4().hex
        originals = {name:safe(root,name).read_bytes() if safe(root,name).exists() else None for name in writes}
        for name,data in originals.items():
            if data is not None:
                atomic(safe(root, transaction+"/backup/"+name), data)
        journal = {"state":"prepared", "files":{k:v is not None for k,v in originals.items()}, "receipt":receipt}
        atomic(safe(root,transaction+"/journal.json"),encoded(journal))
        # A failed preflight must never roll back another editor's newer bytes.
        for name,data in files.items():
            path = safe(root,name)
            if (path.read_bytes() if path.exists() else None) != data:
                atomic(safe(root,transaction+"/journal.json"),encoded({**journal,"state":"aborted_before_write"}))
                raise ValueError("写入前发现源文件变化")
        try:
            for name,data in writes.items():
                atomic(safe(root,name),data)
            atomic(safe(root,transaction+"/journal.json"),encoded({**journal,"state":"committed"}))
        except BaseException:
            try:
                for name,data in originals.items():
                    if data is None:
                        safe(root,name).unlink(missing_ok=True)
                    else:
                        atomic(safe(root,name),data)
                atomic(safe(root,transaction+"/journal.json"),encoded({**journal,"state":"rolled_back"}))
            except BaseException:
                keep_lock = True
            raise
        return {**receipt, "backup":transaction+"/backup", "refresh_required":True}
    finally:
        if not keep_lock:
            lock.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    export = subs.add_parser("export")
    export.add_argument("--root", type=Path, required=True)
    export.add_argument("--kind", choices=["official","srt","ass","concert"], required=True)
    export.add_argument("--target", help="工程内相对路径")
    export.add_argument("--duration-ms", type=int, default=0, help="MV媒体准确时长；concert从input.json读取")
    export.add_argument("--title", default="字幕调轴")
    export.add_argument("--media", help="可选：工程内相对媒体路径；将媒体SHA256纳入源版本（不上传）")
    export.add_argument("--out", type=Path, required=True)
    apply = subs.add_parser("import")
    apply.add_argument("--root", type=Path, required=True)
    apply.add_argument("--source", type=Path, required=True)
    apply.add_argument("--patch", type=Path, required=True)
    apply.add_argument("--allow-existing-ass", action="store_true")
    apply.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "export":
            defaults = {"official":"review/alignment/candidates/official-subtitle.srt", "ass":"subtitle/master.ass", "concert":"events.json"}
            target = args.target or defaults.get(args.kind)
            if not target:
                raise ValueError("普通候选SRT需要--target")
            if args.kind == "srt" and Path(target).name == "official-subtitle.srt":
                raise ValueError("官方候选必须用--kind official同步translation.tsv")
            config = {"kind":args.kind,"target":target,"duration_ms":args.duration_ms,"title":args.title}
            if args.media:
                config["media"] = args.media
            result = export_bundle(args.root.resolve(),config,args.out.resolve())
            print(json.dumps({"bundle":str(args.out),"source_hash":result["source_hash"],"cues":len(result["cues"])},ensure_ascii=False))
        else:
            print(json.dumps(apply_patch(args.root.resolve(),args.source,args.patch,args.allow_existing_ass,args.dry_run),ensure_ascii=False))
    except (ValueError, KeyError, OSError) as error:
        parser.exit(2, str(error)+"\n")


if __name__ == "__main__":
    main()
