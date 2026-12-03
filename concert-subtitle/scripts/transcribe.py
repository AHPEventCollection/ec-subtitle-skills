"""Whisper transcription as evidence: whole concert, one section, or slices of the concert.

The transcript locates songs and speech and drafts MC text. It never supplies lyric text
or song timing; those come from known lyrics and SOFA.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import unicodedata
from itertools import groupby
from pathlib import Path
from typing import Any

from common import (
    VERSION,
    console_version,
    ensure_audio_path,
    file_fingerprint,
    load_manifest,
    read_json,
    resolve_stored_path,
    section_directory,
    utc_now,
    write_json,
)

SCHEMA = "subsup.transcript.v2"
ROLE = "ASR evidence only; lyric text and song timing come from known lyrics and SOFA"
CLIP_SECONDS = 30.0
DEFAULT_OVERLAP_SECONDS = 3.0
_CJK = r"\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff"
_CJK_SPACE = re.compile(rf"(?<=[{_CJK}])\s+(?=[{_CJK}、。！？])|(?<=[、。！？])\s+(?=[{_CJK}])")


def transcription_windows(
    samples: int, sampling_rate: int, requested_duration: float,
    overlap_seconds: float = DEFAULT_OVERLAP_SECONDS,
) -> tuple[list[dict], dict]:
    """Use the very same decoded samples as Whisper, not container duration."""
    if sampling_rate <= 0:
        raise ValueError("采样率必须为正数")
    actual = samples / sampling_rate
    if not math.isfinite(requested_duration) or requested_duration <= 0 or actual <= 0:
        raise ValueError("转写需要有限正时长和非空解码音频")
    delta = actual - requested_duration
    if abs(delta) > 0.25:
        raise ValueError(f"解码音频与请求区间相差{delta:.3f}秒，先核对片源、切片和音频原点")
    # Leave two seek frames between starts, including float-to-frame truncation.
    if not math.isfinite(overlap_seconds) or not 0 <= overlap_seconds <= CLIP_SECONDS - 0.02:
        raise ValueError("重叠时长必须非负，并至少保留0.02秒步长")
    window = round(CLIP_SECONDS * sampling_rate)
    step = round((CLIP_SECONDS - overlap_seconds) * sampling_rate)
    clips = []
    for start in range(0, samples, step):
        end = min(start + window, samples)
        clips.append({"start": start / sampling_rate, "end": end / sampling_rate})
        if end == samples:
            break
    return clips, {"requested_duration": requested_duration, "decoded_duration": actual,
                   "duration_difference": delta, "sampling_rate": sampling_rate,
                   "decoded_samples": samples, "window_count": len(clips),
                   "overlap_seconds": (window - step) / sampling_rate}


def _compact_cjk(text: str) -> str:
    return _CJK_SPACE.sub("", text.strip())


def _whisper_batch_stride(clips: list[dict], sampling_rate: int) -> int:
    if len(clips) == 1:
        return 1
    window = round(clips[0]["end"] * sampling_rate)
    step = round(clips[1]["start"] * sampling_rate)
    # Even and odd windows are disjoint through 50% overlap. Higher overlap
    # needs more interleaved batches to keep each batch within decoded duration.
    return (window + step - 1) // step


def _text_key(text: str) -> str:
    return "".join(char for char in unicodedata.normalize("NFKC", text).casefold()
                   if char.isalnum())


def _timed_units(rows: list[dict]) -> list[tuple[int, int, dict]]:
    return [(row_index, word_index, word)
            for row_index, row in enumerate(rows)
            for word_index, word in enumerate(row["words"] or [row])]


def _same_audio(left: list[tuple], right: list[tuple]) -> bool:
    start_a, end_a = left[0][2]["start"], left[-1][2]["end"]
    start_b, end_b = right[0][2]["start"], right[-1][2]["end"]
    shared = min(end_a, end_b) - max(start_a, start_b)
    return shared > 0 and shared >= 0.5 * min(end_a - start_a, end_b - start_b)


def _duplicate_prefix(left: list[tuple], right: list[tuple]) -> int:
    """Find the longest timed suffix/prefix match, including different word tokenizations."""
    suffixes = {}
    suffix = ""
    for index in range(len(left) - 1, -1, -1):
        suffix = _text_key(left[index][2]["text"]) + suffix
        if suffix:
            suffixes[suffix] = index
    prefix, count = "", 0
    for index, (_, _, unit) in enumerate(right, start=1):
        prefix += _text_key(unit["text"])
        if prefix in suffixes and _same_audio(left[suffixes[prefix]:], right[:index]):
            count = index
    return count


def _join_text(left: str, right: str) -> str:
    return _compact_cjk(left.rstrip() + " " + right.lstrip())


def _replaceable_clip_tail(left: list[tuple], right: list[tuple], clip_end: float) -> bool:
    if not left or not right or left[-1][2]["end"] < clip_end - 0.15:
        return False
    fragment = _text_key(left[-1][2]["text"])
    if len(fragment) < 2:
        return False
    prefix = _duplicate_prefix(left[:-1], right)
    if prefix == len(right):
        return False
    whole = _text_key(right[prefix][2]["text"])
    return whole != fragment and whole.startswith(fragment) and _same_audio(left[-1:], right[prefix:prefix + 1])


def _merge_wordless(left: dict, right: dict) -> bool:
    if left["words"] or right["words"]:
        return False
    a, b = _text_key(left["text"]), _text_key(right["text"])
    common = min(len(a), len(b))
    if not common:
        return False
    for size in range(common, 0, -1):
        if a[-size:] != b[:size]:
            continue
        end = right["start"] + (right["end"] - right["start"]) * size / len(b)
        start = left["end"] - (left["end"] - left["start"]) * size / len(a)
        overlap = min(left["end"], end) - max(start, right["start"])
        if overlap <= 0 or overlap < 0.5 * min(left["end"] - start, end - right["start"]):
            continue
        positions = [i for i, char in enumerate(right["text"]) if _text_key(char)]
        if len(positions) != len(b):
            return False
        if size < len(b):
            left["text"] = _join_text(left["text"], right["text"][positions[size]:])
            left["end"] = max(left["end"], right["end"])
        return True
    return False


def _append_window(rows: list[dict], incoming: list[dict], clip: dict,
                   previous_clip: dict | None, stats: dict) -> None:
    if rows and incoming and previous_clip and previous_clip["end"] > clip["start"]:
        tail_index = len(rows)
        while tail_index and rows[tail_index - 1]["end"] > clip["start"]:
            tail_index -= 1
        left = _timed_units(rows[tail_index:])
        right = _timed_units([row for row in incoming if row["start"] < previous_clip["end"]])
        left = [entry for entry in left if entry[2]["end"] > clip["start"]]
        right = [entry for entry in right if entry[2]["start"] < previous_clip["end"]]
        if (rows[-1]["words"] and right and all(incoming[i]["words"] for i, _, _ in right)
                and _replaceable_clip_tail(left, right, previous_clip["end"])):
            old = rows[-1]
            old["words"].pop()
            if old["words"]:
                old["end"] = old["words"][-1]["end"]
                old["text"] = _compact_cjk("".join(word["text"] for word in old["words"]))
            else:
                rows.pop()
            left = left[:-1]
            stats["clipped_words_replaced"] += 1
        count = _duplicate_prefix(left, right)
        if count:
            row_index, word_index, _ = right[count - 1]
            tail = incoming[row_index]
            rest = tail["words"][word_index + 1:]
            stats["seams_deduplicated"] += 1
            stats["duplicate_units_removed"] += count
            incoming = incoming[row_index + 1:]
            if rest:
                joined = {**tail, "start": rest[0]["start"], "words": rest,
                          "text": _compact_cjk("".join(word["text"] for word in rest))}
                incoming = [joined, *incoming]
                if rows[-1]["words"]:
                    rows[-1]["end"] = rows[-1]["words"][-1]["end"]
                    previous_count = len(rows)
                    _append_rows(rows, incoming[:1], stats)
                    if len(rows) > previous_count:
                        continuation = rows.pop()
                        rows[-1]["text"] = _join_text(rows[-1]["text"], continuation["text"])
                        rows[-1]["end"] = continuation["end"]
                        rows[-1]["words"].extend(continuation["words"])
                        stats["segments_joined"] += 1
                    incoming = incoming[1:]
        elif rows and _merge_wordless(rows[-1], incoming[0]):
            stats["seams_deduplicated"] += 1
            stats["duplicate_units_removed"] += 1
            stats["segments_joined"] += 1
            incoming = incoming[1:]
    _append_rows(rows, incoming, stats)


def _append_rows(rows: list[dict], incoming: list[dict], stats: dict) -> None:
    for row in incoming:
        floor = rows[-1]["end"] if rows else 0.0
        words = []
        cursor = max(floor, row["start"])
        for word in row["words"]:
            start = max(cursor, word["start"])
            end = min(word["end"], row["end"])
            if end > start:
                words.append({**word, "start": start, "end": end})
                cursor = end
        stats["out_of_order_words_discarded"] += len(row["words"]) - len(words)
        start = max(floor, row["start"])
        if row["end"] <= start or (row["words"] and not words):
            continue
        if len(words) != len(row["words"]):
            row = {**row, "text": _compact_cjk("".join(word["text"] for word in words))}
        rows.append({**row, "start": start, "words": words})


def transcript_directory(concert_dir: Path) -> Path:
    return concert_dir.resolve() / "run" / "evidence" / "transcripts"


def concert_transcript_path(concert_dir: Path) -> Path:
    return transcript_directory(concert_dir) / "concert.transcript.json"


def section_transcript_path(concert_dir: Path, section_id: str) -> Path:
    return transcript_directory(concert_dir) / f"{section_id}.formal.transcript.json"


def slice_segments(
    segments: list[dict[str, Any]],
    start: float,
    end: float,
) -> list[dict[str, Any]]:
    """Cut absolute-time segments to one section and re-base them on the section start."""
    rows = []
    for segment in segments:
        if float(segment["end"]) <= start or float(segment["start"]) >= end:
            continue
        row = {**segment, "start": round(max(start, float(segment["start"])) - start, 3),
               "end": round(min(end, float(segment["end"])) - start, 3)}
        row["words"] = [
            {**word, "start": round(float(word["start"]) - start, 3),
             "end": round(min(end, float(word["end"])) - start, 3)}
            for word in segment.get("words", [])
            if start <= float(word["start"]) < end and float(word["end"]) > float(word["start"])
        ]
        if row["end"] > row["start"]:
            rows.append(row)
    return rows


def slice_sections(
    concert_dir: Path,
    section_ids: set[str] | None = None,
    force: bool = False,
) -> list[Path]:
    concert_dir = concert_dir.resolve()
    manifest = load_manifest(concert_dir)
    source = concert_transcript_path(concert_dir)
    if not source.is_file():
        raise FileNotFoundError(f"缺少整场转写，先运行transcribe.py concert：{source}")
    concert = read_json(source)
    written = []
    for section in manifest["sections"]:
        if section_ids and section["id"] not in section_ids:
            continue
        target = section_transcript_path(concert_dir, section["id"])
        if target.exists() and not force:
            continue
        write_json(target, {
            "schema": SCHEMA, "role": ROLE, "derived_from": "concert_slice",
            "source_transcript": str(source), "section_id": section["id"],
            "timeline_origin": float(section["start"]), "model": concert.get("model"),
            "segments": slice_segments(
                concert["segments"], float(section["start"]), float(section["end"])),
        })
        written.append(target)
    return written


def _worker(args: argparse.Namespace) -> int:
    """Runs inside the whisper profile; everything else here stays import-light."""
    from faster_whisper import BatchedInferencePipeline, WhisperModel
    from faster_whisper.audio import decode_audio

    audio, output = Path(args.audio), Path(args.output)
    partial = output.with_suffix(".partial.jsonl")
    started = utc_now()
    model_path = os.environ["SUBTITLE_RUNTIME_WHISPER_MODEL"]
    sampling_rate = 16000
    decoded = decode_audio(str(audio), sampling_rate=sampling_rate)
    clips, timing = transcription_windows(
        len(decoded), sampling_rate, args.duration,
        getattr(args, "overlap_seconds", DEFAULT_OVERLAP_SECONDS),
    )
    model = WhisperModel(model_path, device=args.device,
                         compute_type="int8_float16" if args.device == "cuda" else "int8",
                         cpu_threads=4, local_files_only=True)
    # The installed batch API truncates seconds to samples. Preserve the exact sample index.
    model_clips = [{key: math.nextafter(value, math.inf)
                    if int(value * sampling_rate) < round(value * sampling_rate) else value
                    for key, value in clip.items()} for clip in clips]
    fps = getattr(model, "frames_per_second", 100)
    seeks = [int(round(clip["start"] * sampling_rate) / sampling_rate * fps) for clip in clips]
    stride = min(len(clips), _whisper_batch_stride(clips, sampling_rate))
    timing["whisper_batch_count"] = stride
    pipeline = BatchedInferencePipeline(model=model)

    def transcribe_batch(batch: list[dict]):
        # Faster-whisper subtracts the sum of clip samples from decoded duration
        # for its VAD log even with VAD disabled. Each batch must be disjoint.
        segments, _ = pipeline.transcribe(
            decoded, language=args.language, beam_size=5, batch_size=4, word_timestamps=True,
            without_timestamps=False, vad_filter=False, clip_timestamps=batch)
        return groupby(segments, key=lambda segment: segment.seek)

    def ordered_windows():
        if stride == 1:
            by_seek = dict(zip(seeks, clips))
            for seek, group in transcribe_batch(model_clips):
                yield by_seek[seek], group
            return
        # Exhaust each iterator serially because the pipeline owns the last speech timestamp.
        # Collect by seek frame so inference order cannot affect reconciliation or the log.
        batches = {}
        for index in range(stride):
            for seek, group in transcribe_batch(model_clips[index::stride]):
                batches[seek] = list(group)
        for seek, clip in zip(seeks, clips):
            if seek in batches:
                yield clip, batches.pop(seek)

    stats = dict(seams_deduplicated=0, duplicate_units_removed=0, clipped_words_replaced=0,
                 segments_joined=0, out_of_order_words_discarded=0)
    rows = []
    previous_clip = None
    count = 0
    written = 0
    with partial.open("w", encoding="utf-8") as handle:
        for clip, group in ordered_windows():
            incoming = []
            for segment in group:
                row = {
                    "start": max(clip["start"], round(segment.start, 3)),
                    "end": min(clip["end"], round(segment.end, 3)),
                    "text": _compact_cjk(segment.text), "avg_logprob": segment.avg_logprob,
                    "no_speech_prob": segment.no_speech_prob,
                    "words": [{"start": round(word.start, 3), "end": round(word.end, 3),
                               "text": word.word, "probability": word.probability}
                              for word in (segment.words or [])],
                }
                incoming.append(row)
                count += 1
                if count % 50 == 0:
                    print(f"{count} segments through {segment.end:.1f}s", flush=True)
            _append_window(rows, incoming, clip, previous_clip, stats)
            previous_clip = clip
            # Later windows can only change the unfinished tail. Checkpoint the
            # merged rows that can no longer overlap one of those windows.
            while written < len(rows) and rows[written]["end"] <= clip["start"]:
                handle.write(json.dumps(rows[written], ensure_ascii=False) + "\n")
                written += 1
            handle.flush()
        for row in rows[written:]:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    timing["seam_merge"] = stats
    payload = {
        "schema": SCHEMA, "role": ROLE, "source_audio": str(audio),
        "source_audio_fingerprint": file_fingerprint(audio), "model": Path(model_path).name,
        "language": args.language, "vad_filter": False, "started_at": started,
        "finished_at": utc_now(), "duration": timing["decoded_duration"], "segments": rows,
        "audio_timing": timing,
    }
    if args.section_id:
        offset = args.section_offset
        payload.update(
            derived_from="section_audio", section_id=args.section_id,
            timeline_origin=args.timeline_origin, input_hash=args.input_hash,
            segments=slice_segments(rows, offset, offset + args.section_duration))
    write_json(output, payload)
    partial.unlink(missing_ok=True)
    print(f"completed {len(payload['segments'])} segments -> {output}", flush=True)
    return 0


def _queue_worker(concert_dir: Path, task: str, worker_args: list[str]) -> None:
    """Probe and run inside the single GPU slot shared with separation and SOFA."""
    from gpu_queue import run_queued
    from runtime_manager import (choose_runtime_root, doctor_state, load_json,
                                 profile_environment, resolve_relative)

    root, _ = choose_runtime_root(None, str(concert_dir))
    if root is None:
        raise RuntimeError("缺少唯一可用的共享运行时，不能自动安装")
    runtime_dir = concert_dir / "run" / "runtime"
    queue = root / "locks" / "concert-subtitle-gpu-queue"
    state: dict[str, Any] = {}
    run_queued(runtime_dir, f"probe-{task}", [sys.executable, "--version"], queue_dir_override=queue,
               on_acquired=lambda: state.update(doctor_state(
                   "mc", runtime_root=str(root), project_root=str(concert_dir))))
    if not state.get("ready"):
        raise RuntimeError(f"Whisper运行时未就绪：{state.get('issues', state.get('status'))}")
    runtime = load_json(root / "runtime.json")
    python = resolve_relative(root, runtime["profiles"]["whisper"]["python"])
    command = [str(python), "-B", str(Path(__file__).resolve()), "worker", *worker_args]
    if run_queued(runtime_dir, task, command, queue_dir_override=queue,
                  environment=profile_environment(root, runtime, "whisper")):
        raise RuntimeError(f"转写失败，执行记录见{runtime_dir / 'gpu-runs' / (task + '.last.json')}")


def transcribe_concert(concert_dir: Path, language: str, device: str, force: bool,
                       overlap_seconds: float = DEFAULT_OVERLAP_SECONDS) -> Path:
    concert_dir = concert_dir.resolve()
    preflight = read_json(concert_dir / "run" / "evidence" / "preflight.json")
    audio = ensure_audio_path(Path(preflight["audio_path"]))
    output = concert_transcript_path(concert_dir)
    if output.exists() and not force:
        raise FileExistsError(f"保留已有整场转写：{output}；确需重跑时加--force")
    output.parent.mkdir(parents=True, exist_ok=True)
    _queue_worker(concert_dir, "transcribe-concert", [
        "--audio", str(audio), "--output", str(output), "--language", language,
        "--device", device, "--duration", str(float(preflight["duration_seconds"])),
        "--overlap-seconds", str(overlap_seconds)])
    return output


def transcribe_section(
    concert_dir: Path, section_id: str, language: str, device: str, force: bool,
    overlap_seconds: float = DEFAULT_OVERLAP_SECONDS,
) -> Path:
    concert_dir = concert_dir.resolve()
    section_dir = section_directory(concert_dir, section_id)
    package = read_json(section_dir / "input.json")
    audio = ensure_audio_path(resolve_stored_path(package["audio_path"], section_dir))
    output = section_transcript_path(concert_dir, section_id)
    if output.exists() and not force:
        raise FileExistsError(f"保留已有分段转写：{output}；确需重跑时加--force")
    output.parent.mkdir(parents=True, exist_ok=True)
    context = float(package["context_end"]) - float(package["context_start"])
    _queue_worker(concert_dir, f"transcribe-{section_id}", [
        "--audio", str(audio), "--output", str(output), "--language", language,
        "--device", device, "--duration", str(context), "--section-id", section_id,
        "--overlap-seconds", str(overlap_seconds),
        "--section-offset", str(float(package["section_start"]) - float(package["audio_context_origin"])),
        "--section-duration", str(float(package["section_end"]) - float(package["section_start"])),
        "--timeline-origin", str(float(package["section_start"])),
        "--input-hash", package["input_hash"]])
    return output


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="整场或分段Whisper转写（仅作证据）")
    parser.add_argument("action", choices=("concert", "section", "slice", "worker"))
    parser.add_argument("--concert-dir", type=Path)
    parser.add_argument("--section", action="append", dest="sections")
    parser.add_argument("--language", default="ja")
    parser.add_argument("--device", choices=("cuda", "cpu"), default="cuda")
    parser.add_argument("--overlap-seconds", type=float, default=DEFAULT_OVERLAP_SECONDS)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    for name, kind in (("--audio", str), ("--output", str), ("--duration", float),
                       ("--section-id", str), ("--section-offset", float),
                       ("--section-duration", float), ("--timeline-origin", float),
                       ("--input-hash", str)):
        parser.add_argument(name, type=kind, help=argparse.SUPPRESS)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.action == "worker":
        return _worker(args)
    console_version("transcribe")
    if args.concert_dir is None:
        parser.error("需要--concert-dir")
    if args.action == "concert":
        print(transcribe_concert(args.concert_dir, args.language, args.device, args.force,
                                 args.overlap_seconds))
    elif args.action == "section":
        if not args.sections:
            parser.error("section需要至少一个--section")
        for section_id in args.sections:
            print(transcribe_section(args.concert_dir, section_id, args.language,
                                     args.device, args.force, args.overlap_seconds))
    else:
        for path in slice_sections(args.concert_dir, set(args.sections or ()), args.force):
            print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
