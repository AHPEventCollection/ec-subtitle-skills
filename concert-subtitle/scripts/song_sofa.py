"""Run and verify song SOFA evidence; never infer timing from ASR or status flags."""
from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

from common import (VERSION, file_sha256, load_events, load_manifest, package_input_hash,
                    read_json, section_directory, update_status, utc_now, write_json)
from sofa_phone_evidence import diagnose_silence, line_phone_record, read_htk

SCHEMA = "concert-song-sofa/v2"
LEGACY_SCHEMA = "concert-song-sofa/v1"
SINGING = {"lyric", "lyric_adlib"}
# Every section with sung lyrics gets SOFA timing; a medley is sung lyrics too
SOFA_TYPES = {"song", "medley"}
DEFAULT_AP_DETECTOR = "LoudnessSpectralcentroidAPDetector"
# The second rung only drops breath detection; it never changes lyrics, audio or timing inputs
AP_LADDERS = {"default": (DEFAULT_AP_DETECTOR,), "none": ("None",),
              "ladder": (DEFAULT_AP_DETECTOR, "None")}
LONG_LINE_SECONDS = 12.0
SHORT_LINE_SECONDS = 0.3


def singing(events):
    return [e for e in events if e.get("role", "lyric") in SINGING]


def rows_from_plan(plan):
    rows = plan["lines"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("SOFA需要完整的已确认现场唱词与无时间音素")
    ids = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"id", "source_text", "phones"}:
            raise ValueError("每行只接受id、source_text、phones，禁止输入旧时间轴")
        if not isinstance(row["id"], str) or not row["id"] or row["id"] in ids:
            raise ValueError("SOFA歌词ID缺失或重复")
        ids.add(row["id"])
        if not isinstance(row["source_text"], str) or not row["source_text"].strip():
            raise ValueError("SOFA歌词正文为空")
        phones = row["phones"]
        if not isinstance(phones, list) or not phones or any(
            not isinstance(p, str) or not p or any(c.isspace() for c in p)
            or p in {"SP", "AP"} for p in phones
        ):
            raise ValueError("SOFA每句需要非空音素序列，静音由执行器插入")
    return rows


def read_alignment_evidence(path, rows, duration):
    phones, _ = read_htk(path, max_end=duration + .001)
    if [p[2] for p in phones] != [p for r in rows for p in r["phones"]]:
        raise ValueError("SOFA实际输出音素与本次完整唱词不一致")
    aligned, line_phones, cursor = [], [], 0
    for row in rows:
        group = phones[cursor:cursor + len(row["phones"])]
        cursor += len(group)
        record = line_phone_record(row["id"], row["source_text"], group, lambda value: round(value, 3))
        line_phones.append(record)
        aligned.append({key: record[key] for key in ("id", "source_text", "start", "end")})
    return aligned, {"schema": 1, "phone_count": len(phones), "lines": line_phones}


def read_alignment(path, rows, duration):
    return read_alignment_evidence(path, rows, duration)[0]


def lyric_inputs(package):
    """The known-lyric files a SOFA run is bound to: one for a song, one per medley source."""
    if package.get("section_type") == "medley":
        return {f"lyrics_{number:02d}": source["lyrics_file"]
                for number, source in enumerate(package.get("medley_sources") or [], start=1)
                if source.get("lyrics_file")}
    return {"lyrics": package["lyrics_file"]}


def needs_sofa(package, events):
    """Songs always do. A medley does once anything in it is sung rather than only played."""
    if package.get("section_type") == "song":
        return True
    return package.get("section_type") == "medley" and bool(singing(events))


def inside(root, value):
    path = (root / value).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError(f"SOFA证据缺失或路径越界：{value}")
    return path


def artifact(path, base):
    return {"path": path.relative_to(base).as_posix(), "sha256": file_sha256(path)}


def checked_artifact(base, entry):
    path = inside(base, entry["path"])
    if file_sha256(path) != entry["sha256"]:
        raise ValueError(f"SOFA证据已变化：{entry['path']}")
    return path


def verified_alignment(section_dir, package, report):
    """Reopen inputs, execution receipts, raw HTK and derived output every time."""
    ref = report.get("sofa_alignment")
    if not isinstance(ref, dict):
        raise ValueError("歌曲未完成SOFA对齐与实际输出核验")
    receipt_path = checked_artifact(section_dir, ref)
    receipt = read_json(receipt_path)
    if (receipt.get("schema") not in {SCHEMA, LEGACY_SCHEMA}
            or receipt.get("input_hash") != package.get("input_hash")
            or package.get("input_hash") != package_input_hash(package)):
        raise ValueError("SOFA记录与当前工作包不一致")
    inputs = {"audio": package["audio_path"], **lyric_inputs(package)}
    required = {*inputs, "plan", "lab", "htk", "aligned", "mix", "vocals",
                "sofa_audio", "separation_run", "sofa_run"}
    if receipt["schema"] == SCHEMA:
        required.add("line_phones")
    if not required <= receipt.get("files", {}).keys():
        raise ValueError("SOFA实际执行材料不完整")
    for name, expected in inputs.items():
        path = checked_artifact(section_dir, receipt["files"][name])
        if path != inside(section_dir, expected):
            raise ValueError(f"SOFA使用了错误的{name}输入")
    files = {key: checked_artifact(section_dir, val) for key, val in receipt["files"].items()}
    for key in ("separation_run", "sofa_run"):
        run = read_json(files[key])
        if (run.get("status") != "completed" or run.get("returncode") != 0
                or run.get("command") != receipt["commands"][key]):
            raise ValueError(f"缺少成功的真实执行回执：{key}")
    duration = float(package["section_end"]) - float(package["section_start"])
    plan = read_json(files["plan"])
    if plan.get("input_hash") != package["input_hash"]:
        raise ValueError("SOFA音素输入已过期")
    rows = rows_from_plan(plan)
    lab = " SP ".join(" ".join(r["phones"]) for r in rows).split()
    if files["lab"].read_text(encoding="utf-8").split() != ["SP", *lab, "SP"]:
        raise ValueError("SOFA执行输入音素与逐句映射不一致")
    actual, line_phones = read_alignment_evidence(files["htk"], rows, duration)
    if read_json(files["aligned"]) != actual:
        raise ValueError("SOFA逐句结果与原始音素输出不一致")
    if "line_phones" in files and read_json(files["line_phones"]) != line_phones:
        raise ValueError("SOFA句内音素侧车与原始音素输出不一致")
    return actual


def require_song_sofa(section_dir, package=None, events=None, report=None):
    section_dir = section_dir.resolve()
    package = package if package is not None else read_json(section_dir / "input.json")
    if package.get("section_type") not in SOFA_TYPES:
        return
    events = events if events is not None else load_events(section_dir / "events.json")
    if not needs_sofa(package, events):
        return
    if report is None:
        path = section_dir / "report.json"
        report = read_json(path) if path.is_file() else {}
    if "source_caption_timing" in report:
        from source_caption import verify
        verify(section_dir, package, events, report)
        return
    actual = verified_alignment(section_dir, package, report)
    correction = report.get("sofa_human_retime")
    if correction is not None:
        if correction.get("sofa_receipt_sha256") != report["sofa_alignment"]["sha256"]:
            raise ValueError("人工改轴与SOFA基线不一致")
        reviewed = checked_artifact(section_dir, correction["subtitle"])
        original = load_events(checked_artifact(section_dir, correction["basis_events"]))
        corrected = reviewed_times(reviewed, original, actual)
        actual = [dict(row, start=times[0], end=times[1]) for row, times in zip(actual, corrected)]
    delivered = singing(events)
    if len(actual) != len(delivered):
        raise ValueError("交付歌词没有完整覆盖SOFA逐句结果")
    for expected, event in zip(actual, delivered):
        if any(event.get(k) != expected[k] for k in ("id", "source_text")):
            raise ValueError("交付唱词或顺序与SOFA输入不一致")
        for key in ("start", "end"):
            value = float(event[key])
            if not math.isfinite(value) or abs(value - expected[key]) > .001:
                raise ValueError(f"{event.get('id')}的{key}不是已核验的SOFA输出")


def reviewed_times(path, events, aligned):
    """Human timing changes must preserve every displayed line, not just a flag."""
    from merge_concert_subtitles import render_ass
    from retime_adapter import subtitle, validate
    baseline = [dict(e) for e in events]
    by_id = {row["id"]: row for row in aligned}
    for event in singing(baseline):
        row = by_id.get(event.get("id"))
        if not row or event.get("source_text") != row["source_text"]:
            raise ValueError("人工改轴不得替换SOFA唱词或ID")
        event.update(start=row["start"], end=row["end"])
    expected, _ = subtitle(render_ass(baseline, "baseline").encode("utf-8"), "ass")
    actual, _ = subtitle(path.read_bytes(), "ass")
    if [r["source_text"] for r in actual] != [r["source_text"] for r in expected]:
        raise ValueError("人工改轴ASS正文、顺序或句数改变，请单独处理内容修订")
    if len(actual) != len(events):
        raise ValueError("人工改轴ASS事件数不匹配")
    if not actual:
        raise ValueError("人工改轴ASS为空")
    validate(actual, max(r["end_ms"] for r in actual))
    return [(r["start_ms"] / 1000, r["end_ms"] / 1000)
            for e, r in zip(events, actual) if e.get("role", "lyric") in SINGING]


def accept_retime(section_dir, reviewed_ass):
    """Only invoke following an explicit human timing-correction handoff."""
    section_dir = section_dir.resolve()
    package = read_json(section_dir / "input.json")
    events = load_events(section_dir / "events.json")
    report = read_json(section_dir / "report.json")
    aligned = verified_alignment(section_dir, package, report)
    times = reviewed_times(reviewed_ass, events, aligned)
    duration = float(package["section_end"]) - float(package["section_start"])
    if any(not 0 <= a < b <= duration for a, b in times):
        raise ValueError("人工改轴超出正式歌曲区间")
    folder = section_dir / "evidence" / f"human-retime-{uuid.uuid4().hex}"
    folder.mkdir(parents=True)
    saved = folder / "reviewed.ass"
    shutil.copy2(reviewed_ass, saved)
    for name in ("events.json", "report.json"):
        shutil.copy2(section_dir / name, folder / name)
    for event, (a, b) in zip(singing(events), times):
        event.update(start=a, end=b)
    report["sofa_human_retime"] = {
        "sofa_receipt_sha256": report["sofa_alignment"]["sha256"],
        "subtitle": artifact(saved, section_dir),
        "basis_events": artifact(folder / "events.json", section_dir), "accepted_at": utc_now(),
    }
    require_song_sofa(section_dir, package, events, report)
    save_events(section_dir, events)
    write_json(section_dir / "report.json", report)
    update_status(section_dir, "stale", "human_timing_imported_after_sofa")


def check_song_sofa(section_dir, package, events, report):
    try:
        require_song_sofa(section_dir, package, events, report)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        code = "source_caption_unverified" if "source_caption_timing" in (report or {}) else "song_sofa_unverified"
        return [{"code": code, "detail": str(error)}]
    return []


def save_events(section_dir, events):
    path = section_dir / "events.json"
    original = read_json(path)
    write_json(path, {**original, "events": events} if isinstance(original, dict) else events)


def timing_anomalies(aligned):
    """SOFA passing its own checks does not make a 30 second line plausible."""
    rows = []
    for row in aligned:
        length = round(float(row["end"]) - float(row["start"]), 3)
        if length > LONG_LINE_SECONDS or length < SHORT_LINE_SECONDS:
            rows.append({"id": row["id"], "source_text": row["source_text"], "start": row["start"],
                         "end": row["end"], "seconds": length,
                         "kind": "long" if length > LONG_LINE_SECONDS else "short"})
    return rows


def build_plan(section_dir, readings_path=None):
    """Turn confirmed live lyric events into timing-free phonemes; never guess a reading."""
    from sofa_phonemes import apply_readings, load_readings, phones, to_hiragana, unresolved_words

    section_dir = section_dir.resolve()
    package = read_json(section_dir / "input.json")
    if package.get("section_type") not in SOFA_TYPES or package.get("input_hash") != package_input_hash(package):
        raise ValueError("需要当前有效的歌曲或串烧工作包")
    readings = load_readings(readings_path)
    rows, problems = [], []
    for event in singing(load_events(section_dir / "events.json")):
        entry = {"id": event.get("id"), "source_text": event.get("source_text")}
        text = apply_readings(str(event.get("source_text") or ""), readings)
        words = unresolved_words(text)
        if words:
            problems.append({**entry, "unresolved": words})
            continue
        try:
            reading = to_hiragana(text)
            row_phones = phones(reading)
        except ValueError as error:
            problems.append({**entry, "error": str(error)})
            continue
        if not row_phones:
            problems.append({**entry, "error": "没有可发声音素"})
            continue
        rows.append({**entry, "reading": reading, "phones": row_phones})
    folder = section_dir / "evidence" / "sofa-plan"
    unresolved = folder / "unresolved.json"
    if problems:
        # Collect every open reading at once so they are settled in one pass
        write_json(unresolved, {"input_hash": package["input_hash"], "problems": problems})
        raise ValueError(f"{len(problems)}句读音未确定，逐句清单见{unresolved}；核实唱法并补充读音表后重跑")
    plan = {"input_hash": package["input_hash"],
            "lines": [{key: row[key] for key in ("id", "source_text", "phones")} for row in rows]}
    rows_from_plan(plan)
    write_json(folder / "plan.json", plan)
    write_json(folder / "readings.json", {"input_hash": package["input_hash"], "lines": [
        {key: row[key] for key in ("id", "source_text", "reading")} for row in rows]})
    unresolved.unlink(missing_ok=True)
    return folder / "plan.json"


def ensure_plan(section_dir, readings_path=None):
    """Kana conversion lives in the whisper profile; re-enter there when called from base Python."""
    try:
        import pykakasi  # noqa: F401
    except ImportError:
        from runtime_manager import dispatch_script_in_profile

        argv = ["plan", "--section-dir", str(section_dir)]
        if readings_path:
            argv += ["--readings", str(readings_path)]
        code = dispatch_script_in_profile("song", "whisper", Path(section_dir).resolve(),
                                          Path(__file__), argv)
        if code is None:
            raise RuntimeError("当前whisper Profile缺少pykakasi")
        if code:
            raise ValueError("音素计划未生成，先处理上面列出的读音或运行时问题")
        return Path(section_dir).resolve() / "evidence" / "sofa-plan" / "plan.json"
    return build_plan(section_dir, readings_path)


def reusable_separation(section_dir, contract):
    """Reuse only a completed separation of the same audio window that still hashes the same."""
    markers = sorted((section_dir / "evidence" / "sofa").glob("*/separation.json"),
                     key=lambda path: path.stat().st_mtime, reverse=True)
    for marker_path in markers:
        try:
            marker = read_json(marker_path)
            if any(marker.get(key) != value for key, value in contract.items()):
                continue
            run = read_json(checked_artifact(section_dir, marker["separation_run"]))
            if (run.get("status") != "completed" or run.get("returncode") != 0
                    or run.get("command") != marker["command"]):
                continue
            return {"mix": checked_artifact(section_dir, marker["mix"]),
                    "vocals": checked_artifact(section_dir, marker["vocals"]),
                    "command": marker["command"], "separation_run": marker["separation_run"],
                    "marker": artifact(marker_path, section_dir)}
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return None


def run_alignment(section_dir, plan_path, ap_detector="ladder", reuse_separation=True):
    from gpu_queue import run_queued
    from runtime_manager import (choose_runtime_root, doctor_state, load_json,
                                 profile_environment, resolve_relative)

    if ap_detector not in AP_LADDERS:
        raise ValueError(f"未知气声检测档位：{ap_detector}")
    section_dir = section_dir.resolve()
    package = read_json(section_dir / "input.json")
    if package.get("section_type") not in SOFA_TYPES or package.get("input_hash") != package_input_hash(package):
        raise ValueError("需要当前有效的歌曲或串烧工作包")
    plan = read_json(plan_path)
    rows = rows_from_plan(plan)
    if plan.get("input_hash") != package["input_hash"]:
        raise ValueError("唱词输入与当前工作包不一致")
    root, _ = choose_runtime_root(None, str(section_dir))
    if root is None:
        raise RuntimeError("缺少唯一可用的共享运行时，不能自动安装")
    # Short, sortable names: these folders nest GPU logs deep enough to near the Windows path limit
    run_dir = section_dir / "evidence" / "sofa" / f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"
    run_dir.mkdir(parents=True)
    state = {}
    # doctor instantiates the CUDA model; its probe also belongs in the single slot
    run_queued(run_dir, f"probe-{run_dir.name}", [sys.executable, "--version"],
               queue_dir_override=root / "locks" / "concert-subtitle-gpu-queue",
               on_acquired=lambda: state.update(doctor_state(
                   "song-sofa", runtime_root=str(root), project_root=str(section_dir))))
    write_json(run_dir / "runtime-check.json", state)
    if not state["ready"]:
        raise RuntimeError(f"SOFA运行时未就绪：{state.get('issues', state.get('status'))}")
    root = Path(state["runtime_root"])
    runtime = load_json(root / "runtime.json")
    audio = inside(section_dir, package["audio_path"])
    before = {name: artifact(inside(section_dir, value), section_dir)
              for name, value in {"audio": package["audio_path"], **lyric_inputs(package)}.items()}
    duration = float(package["section_end"]) - float(package["section_start"])
    offset = float(package["section_start"]) - float(package["audio_context_origin"])
    if not math.isfinite(duration) or duration <= 0 or not math.isfinite(offset) or offset < 0:
        raise ValueError("歌曲区间或独立音频原点非法")
    write_json(run_dir / "plan.json", plan)
    queue = root / "locks" / "concert-subtitle-gpu-queue"
    commands, evidence = {}, dict(before)

    def queued(profile_name, task, command):
        code = run_queued(run_dir, task, command, queue_dir_override=queue,
                          environment=profile_environment(root, runtime, profile_name))
        if code:
            raise RuntimeError(f"{profile_name}失败，保留证据，不回退Whisper时间轴")
        return artifact(run_dir / "gpu-runs" / f"{task}.last.json", section_dir)

    separator = runtime["profiles"]["separator"]
    separator_model = resolve_relative(root, separator["artifacts"]["separator_model"])
    contract = {"audio": before["audio"], "offset": offset, "duration": duration,
                "model": separator_model.name}
    reused = reusable_separation(section_dir, contract) if reuse_separation else None
    if reused:
        mix, vocals = reused["mix"], reused["vocals"]
        commands["separation_run"] = reused["command"]
        evidence["separation_run"] = reused["separation_run"]
    else:
        if not separator_model.with_suffix(".yaml").is_file():
            raise RuntimeError("人声分离模型配置缺失，停止而非自动下载")
        mix, vocals = run_dir / "mix.wav", run_dir / "vocals.wav"
        subprocess.run([state["executables"]["ffmpeg"], "-nostdin", "-v", "error", "-n",
                        "-ss", str(offset), "-i", str(audio), "-t", str(duration),
                        "-ac", "2", "-ar", "44100", str(mix)], check=True)
        command = [str(resolve_relative(root, separator["python"])),
                   str(Path(__file__).with_name("separator_cli.py")),
                   "--model_filename", separator_model.name,
                   "--model_file_dir", str(separator_model.parent),
                   "--output_dir", str(run_dir), "--output_format", "WAV", "--single_stem", "Vocals",
                   "--custom_output_names", '{"Vocals":"vocals"}', str(mix)]
        commands["separation_run"] = command
        evidence["separation_run"] = queued("separator", f"separator-{run_dir.name}", command)
        if not vocals.is_file() or not vocals.stat().st_size:
            raise RuntimeError("分离器未输出人声")
        write_json(run_dir / "separation.json", {
            **contract, "command": command, "mix": artifact(mix, section_dir),
            "vocals": artifact(vocals, section_dir), "separation_run": evidence["separation_run"]})

    def checked_length(path):
        probe = subprocess.run([state["executables"]["ffprobe"], "-v", "error", "-show_entries",
                                "format=duration", "-of", "json", str(path)],
                               check=True, capture_output=True, text=True)
        length = float(json.loads(probe.stdout)["format"]["duration"])
        if not math.isfinite(length) or abs(length - duration) > .1:
            raise ValueError("SOFA音频与正式歌曲区间时长不一致")

    for path in (mix, vocals):
        checked_length(path)
    sofa = runtime["profiles"]["sofa"]
    sofa_model = resolve_relative(root, sofa["artifacts"]["sofa_model"])
    tool = resolve_relative(root, sofa["artifacts"]["sofa_tool"])
    lab_text = "SP " + " SP ".join(" ".join(r["phones"]) for r in rows) + " SP\n"
    aligned, line_phones, attempts, inference = None, None, [], None
    for number, detector in enumerate(AP_LADDERS[ap_detector], start=1):
        suffix = "" if number == 1 else f"-{number}"
        # SOFA scans its folder, so the mix must not be a second inference input
        inference = run_dir / f"inference{suffix}"
        inference.mkdir()
        shutil.copy2(vocals, inference / "vocals.wav")
        (inference / "vocals.lab").write_text(lab_text, encoding="utf-8")
        checked_length(inference / "vocals.wav")
        command = [str(resolve_relative(root, sofa["python"])), str(tool / "onnx_infer.py"),
                   "--onnx", str(sofa_model), "--folder", str(inference), "--g2p", "None",
                   "--in_format", "lab", "--ap_detector", detector, "--out_formats", "htk"]
        task = f"sofa-{run_dir.name}{suffix}"
        record = queued("sofa", task, command)
        try:
            aligned, line_phones = read_alignment_evidence(
                inference / "htk/words/vocals.lab", rows, duration)
        except (OSError, ValueError) as error:
            # A rejected attempt stays on disk as evidence and is never promoted to a receipt
            attempts.append({"ap_detector": detector, "task": task, "rejected": str(error)})
            continue
        attempts.append({"ap_detector": detector, "task": task, "accepted": True})
        commands["sofa_run"], evidence["sofa_run"] = command, record
        break
    write_json(run_dir / "attempts.json", attempts)
    if aligned is None:
        raise ValueError("SOFA实际输出未通过核验：" + "；".join(
            f"{row['ap_detector']}：{row['rejected']}" for row in attempts))
    write_json(run_dir / "aligned.json", aligned)
    write_json(run_dir / "line_phones.json", line_phones)
    silence_scan, silence_anomalies = diagnose_silence(vocals, aligned)
    for key, path in {"plan": run_dir / "plan.json", "mix": mix, "vocals": vocals,
                      "sofa_audio": inference / "vocals.wav", "lab": inference / "vocals.lab",
                      "htk": inference / "htk/words/vocals.lab",
                      "aligned": run_dir / "aligned.json", "line_phones": run_dir / "line_phones.json"}.items():
        evidence[key] = artifact(path, section_dir)
    receipt = run_dir / "receipt.json"
    write_json(receipt, {"schema": SCHEMA, "version": VERSION, "created_at": utc_now(),
                         "input_hash": package["input_hash"], "commands": commands, "files": evidence,
                         "attempts": attempts,
                         "reused_separation": reused["marker"] if reused else None,
                         "timing_anomalies": timing_anomalies(aligned), "silence_scan": silence_scan,
                         "silence_overlap_anomalies": silence_anomalies})
    report = {"sofa_alignment": artifact(receipt, section_dir)}
    verified_alignment(section_dir, read_json(section_dir / "input.json"), report)
    write_json(run_dir / "report-fragment.json", report)
    return receipt


def adopt(section_dir, receipt):
    """Explicitly apply machine timing only to an internal, unapproved draft."""
    section_dir = section_dir.resolve()
    status_path = section_dir / "status.json"
    if status_path.is_file() and read_json(status_path).get("status") == "approved":
        raise ValueError("已批准字幕不得自动覆盖")
    package = read_json(section_dir / "input.json")
    events = load_events(section_dir / "events.json")
    report = read_json(section_dir / "report.json")
    if report.get("sofa_human_retime"):
        raise ValueError("已有人工改轴，不得用机器时间覆盖")
    report["sofa_alignment"] = artifact(receipt.resolve(), section_dir)
    aligned = verified_alignment(section_dir, package, report)
    targets = singing(events)
    if [(r["id"], r["source_text"]) for r in aligned] != [(e.get("id"), e.get("source_text")) for e in targets]:
        raise ValueError("先核实现场唱词与完整事件对应，不按近似文本强行采用")
    backup = section_dir / "evidence" / f"pre-sofa-{uuid.uuid4().hex}"
    backup.mkdir(parents=True)
    for name in ("events.json", "report.json"):
        shutil.copy2(section_dir / name, backup / name)
    for event, row in zip(targets, aligned):
        event.update(start=row["start"], end=row["end"])
    require_song_sofa(section_dir, package, events, report)
    save_events(section_dir, events)
    write_json(section_dir / "report.json", report)
    update_status(section_dir, "stale", "sofa_timing_adopted")


def batch(concert_dir, section_ids=None, readings_path=None, adopt_results=False,
          ap_detector="ladder", reuse_separation=True):
    """Plan, align and optionally adopt each song in turn; one failure never hides the others."""
    concert_dir = concert_dir.resolve()
    manifest = load_manifest(concert_dir)
    songs = [s for s in manifest["sections"] if s["type"] in SOFA_TYPES]
    unknown = set(section_ids or ()) - {s["id"] for s in songs}
    if unknown:
        raise ValueError(f"不是Manifest中的歌曲或串烧分段：{', '.join(sorted(unknown))}")
    rows = []
    for section in songs:
        if section_ids and section["id"] not in section_ids:
            continue
        section_dir = section_directory(concert_dir, section["id"])
        row = {"section_id": section["id"], "title": section.get("title", "")}
        try:
            if not (section_dir / "events.json").is_file():
                raise ValueError("缺少events.json，先用draft_song.py生成完整歌曲事件")
            report_path = section_dir / "report.json"
            current_report = read_json(report_path) if report_path.is_file() else {}
            if "source_caption_timing" in current_report:
                require_song_sofa(section_dir, report=current_report)
                row.update(skipped="verified_source_captions")
                rows.append(row)
                print(f"{section['id']}: 已采用画面歌词，跳过SOFA", flush=True)
                continue
            receipt = run_alignment(section_dir, ensure_plan(section_dir, readings_path),
                                    ap_detector, reuse_separation)
            record = read_json(receipt)
            row.update(receipt=str(receipt), lines=len(read_json(receipt.parent / "aligned.json")),
                       attempts=record["attempts"], timing_anomalies=record["timing_anomalies"],
                       silence_scan=record["silence_scan"],
                       silence_overlap_anomalies=record["silence_overlap_anomalies"],
                       reused_separation=bool(record["reused_separation"]))
            if adopt_results:
                adopt(section_dir, receipt)
                row["adopted"] = True
        except Exception as error:  # noqa: BLE001 - every song reports its own outcome
            row["error"] = f"{type(error).__name__}: {error}"
        rows.append(row)
        print(f"{row['section_id']}: " + (row.get("error") or (
            f"{row['lines']}句，异常长短句{len(row['timing_anomalies'])}处"
            + f"，静音重叠{len(row['silence_overlap_anomalies'])}处（{row['silence_scan']['status']}）"
            + ("，已采用" if row.get("adopted") else "，未采用"))), flush=True)
    summary = concert_dir / "run" / "evidence" / "sofa-batch" / f"{uuid.uuid4().hex}.json"
    write_json(summary, {"version": VERSION, "created_at": utc_now(), "adopt": adopt_results,
                         "ap_detector": ap_detector, "sections": rows})
    print(f"summary={summary}")
    return rows


def main():
    parser = argparse.ArgumentParser(description="歌曲SOFA音素计划、执行、采用与实际输出核验")
    parser.add_argument("action", choices=("plan", "run", "adopt", "verify", "accept-retime", "batch"))
    parser.add_argument("--section-dir", type=Path)
    parser.add_argument("--concert-dir", type=Path)
    parser.add_argument("--section", action="append", dest="sections")
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--readings", type=Path)
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--reviewed-ass", type=Path)
    parser.add_argument("--ap-detector", choices=sorted(AP_LADDERS), default="ladder")
    parser.add_argument("--no-reuse-separation", action="store_true")
    parser.add_argument("--adopt", action="store_true")
    args = parser.parse_args()
    if args.action == "batch":
        if args.concert_dir is None:
            parser.error("batch需要--concert-dir")
        rows = batch(args.concert_dir, set(args.sections or ()), args.readings, args.adopt,
                     args.ap_detector, not args.no_reuse_separation)
        raise SystemExit(2 if any("error" in row for row in rows) else 0)
    if args.section_dir is None:
        parser.error(f"{args.action}需要--section-dir")
    if args.action == "plan":
        print(ensure_plan(args.section_dir, args.readings))
    elif args.action == "run":
        if args.plan is None:
            parser.error("run需要--plan")
        print(run_alignment(args.section_dir, args.plan, args.ap_detector,
                            not args.no_reuse_separation))
    elif args.action == "adopt":
        if args.receipt is None:
            parser.error("adopt需要--receipt")
        adopt(args.section_dir, args.receipt)
    elif args.action == "accept-retime":
        if args.reviewed_ass is None:
            parser.error("accept-retime需要--reviewed-ass")
        accept_retime(args.section_dir, args.reviewed_ass)
    else:
        require_song_sofa(args.section_dir)
        print("SOFA实际输出与当前歌曲时间轴核验通过；人工听校未自动批准")


if __name__ == "__main__":
    main()
