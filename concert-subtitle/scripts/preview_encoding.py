"""Lightweight encoding presets and GPU-first encoder selection for concert review media."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from gpu_queue import run_queued
from render_policy import ENCODERS, queue_directory

PREVIEW_PROFILE = "540p-h264-550k-aac-80k-v1"
PREVIEW_SCALE = "scale=-2:trunc(min(540\\,ih)/2)*2"
PREVIEW_ENCODERS = ("auto", "cpu", *ENCODERS)


def preview_encoding_args(encoder: str = "libx264") -> list[str]:
    video_options = {
        "h264_nvenc": ["-preset", "p4", "-rc", "vbr", "-b:v", "550k", "-maxrate", "700k", "-bufsize", "1400k"],
        "h264_qsv": ["-preset", "veryfast", "-b:v", "550k", "-maxrate", "700k", "-bufsize", "1400k"],
        "h264_amf": ["-quality", "speed", "-rc", "vbr_peak", "-b:v", "550k", "-maxrate", "700k", "-bufsize", "1400k"],
        "libx264": ["-preset", "veryfast", "-b:v", "550k", "-maxrate", "700k", "-bufsize", "1400k"],
    }
    if encoder not in video_options:
        raise ValueError(f"不支持的预览编码器：{encoder}")
    return [
        "-c:v", encoder, *video_options[encoder],
        "-pix_fmt", "yuv420p",
        "-force_key_frames", "expr:gte(t,n_forced*2)",
        "-fps_mode", "vfr",
        "-c:a", "aac", "-b:a", "80k", "-ac", "2",
    ]


def _optional_queue_dir(concert_dir: Path | None) -> Path | None:
    if concert_dir is None:
        return None
    try:
        return queue_directory(concert_dir)
    except (FileNotFoundError, RuntimeError, ValueError):
        return None


def select_preview_encoder(
    ffmpeg: Path,
    concert_dir: Path | None = None,
    requested: str = "auto",
) -> tuple[str, list[dict[str, Any]]]:
    if requested == "cpu":
        return "libx264", []
    candidates = ENCODERS if requested == "auto" else (requested,)
    if any(item not in ENCODERS for item in candidates):
        raise ValueError(f"不支持的预览编码选择：{requested}")
    qdir = _optional_queue_dir(concert_dir)
    probes: list[dict[str, Any]] = []
    for candidate in candidates:
        command = [
            str(ffmpeg), "-nostdin", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=black:s=640x360:r=30:d=0.1",
            "-frames:v", "3", *preview_encoding_args(candidate)[:12],
            "-f", "null", "-",
        ]
        if qdir is not None and concert_dir is not None:
            code = run_queued(
                concert_dir / "run" / "runtime",
                f"preview-encoder-probe-{candidate}",
                command,
                queue_dir_override=qdir,
            )
        else:
            code = subprocess.run(command, capture_output=True).returncode
        probes.append({"encoder": candidate, "returncode": code})
        if code == 0:
            return candidate, probes
    if requested != "auto":
        raise RuntimeError(f"指定的预览硬件编码器不可用：{requested}")
    return "libx264", probes


def run_preview_command(
    command: list[str],
    *,
    encoder: str = "libx264",
    concert_dir: Path | None = None,
    task_id: str = "preview-encode",
) -> None:
    qdir = _optional_queue_dir(concert_dir) if encoder != "libx264" else None
    if qdir is not None and concert_dir is not None:
        code = run_queued(
            concert_dir / "run" / "runtime",
            task_id,
            command,
            queue_dir_override=qdir,
        )
        if code != 0:
            raise subprocess.CalledProcessError(code, command)
        return
    subprocess.run(command, check=True)
