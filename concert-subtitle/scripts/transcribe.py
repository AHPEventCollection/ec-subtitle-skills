"""Whisper transcription as evidence: whole concert, one section, or slices of the concert.

The transcript locates songs and speech and drafts MC text. It never supplies lyric text
or song timing; those come from known lyrics and SOFA.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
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

    audio, output = Path(args.audio), Path(args.output)
    partial = output.with_suffix(".partial.jsonl")
    started = utc_now()
    model_path = os.environ["SUBTITLE_RUNTIME_WHISPER_MODEL"]
    model = WhisperModel(model_path, device=args.device,
                         compute_type="int8_float16" if args.device == "cuda" else "int8",
                         cpu_threads=4, local_files_only=True)
    clips, cursor = [], 0.0
    while cursor < args.duration:
        clips.append({"start": cursor, "end": min(cursor + CLIP_SECONDS, args.duration)})
        cursor += CLIP_SECONDS
    # Fixed windows with VAD off: singing and crowd noise must not be silently skipped
    segments, info = BatchedInferencePipeline(model=model).transcribe(
        str(audio), language=args.language, beam_size=5, batch_size=4, word_timestamps=True,
        without_timestamps=False, vad_filter=False, clip_timestamps=clips)
    rows = []
    with partial.open("w", encoding="utf-8") as handle:
        for segment in segments:
            row = {
                "start": round(segment.start, 3), "end": round(segment.end, 3),
                "text": segment.text.strip(), "avg_logprob": segment.avg_logprob,
                "no_speech_prob": segment.no_speech_prob,
                "words": [{"start": round(word.start, 3), "end": round(word.end, 3),
                           "text": word.word, "probability": word.probability}
                          for word in (segment.words or [])],
            }
            rows.append(row)
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            handle.flush()
            if len(rows) % 50 == 0:
                print(f"{len(rows)} segments through {segment.end:.1f}s", flush=True)
    payload = {
        "schema": SCHEMA, "role": ROLE, "source_audio": str(audio),
        "source_audio_fingerprint": file_fingerprint(audio), "model": Path(model_path).name,
        "language": args.language, "vad_filter": False, "started_at": started,
        "finished_at": utc_now(), "duration": info.duration, "segments": rows,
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


def transcribe_concert(concert_dir: Path, language: str, device: str, force: bool) -> Path:
    concert_dir = concert_dir.resolve()
    preflight = read_json(concert_dir / "run" / "evidence" / "preflight.json")
    audio = ensure_audio_path(Path(preflight["audio_path"]))
    output = concert_transcript_path(concert_dir)
    if output.exists() and not force:
        raise FileExistsError(f"保留已有整场转写：{output}；确需重跑时加--force")
    output.parent.mkdir(parents=True, exist_ok=True)
    _queue_worker(concert_dir, "transcribe-concert", [
        "--audio", str(audio), "--output", str(output), "--language", language,
        "--device", device, "--duration", str(float(preflight["duration_seconds"]))])
    return output


def transcribe_section(
    concert_dir: Path, section_id: str, language: str, device: str, force: bool,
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
        print(transcribe_concert(args.concert_dir, args.language, args.device, args.force))
    elif args.action == "section":
        if not args.sections:
            parser.error("section需要至少一个--section")
        for section_id in args.sections:
            print(transcribe_section(args.concert_dir, section_id, args.language,
                                     args.device, args.force))
    else:
        for path in slice_sections(args.concert_dir, set(args.sections or ()), args.force):
            print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
