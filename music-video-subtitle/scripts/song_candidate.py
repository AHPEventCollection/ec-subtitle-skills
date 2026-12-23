from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import common
from alignment_workflow import (
    build_sofa_candidate,
    prepare_alignment,
    preflight_alignment,
    validate_alignment_candidates,
)
from common import ensure_workspace, find_source_video, write_text
from runtime_manager import (
    doctor_state,
    load_json,
    profile_environment,
    resolve_relative,
)
from subtitle_io import Cue, format_review_timestamp, load_cues


def _run(
    command: list[str], *, env: dict[str, str] | None = None, cwd: Path | None = None
) -> None:
    completed = subprocess.run(command, env=env, cwd=cwd, check=False)
    if completed.returncode:
        raise RuntimeError(f"命令失败({completed.returncode})：{command[0]}")


def _pending_pronunciations(mv_dir: Path) -> int:
    path = mv_dir / "review" / "alignment" / "pronunciation-review.tsv"
    if not path.is_file():
        return 0
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return sum(1 for _row in csv.DictReader(handle, delimiter="\t"))


def _fresh(output: Path, *inputs: Path) -> bool:
    return (
        output.is_file()
        and output.stat().st_size > 0
        and all(output.stat().st_mtime_ns >= item.stat().st_mtime_ns for item in inputs)
    )


def _extract_mix(
    source: Path, target: Path, ffmpeg: str, *, seconds: int | None = None
) -> None:
    pending = target.with_name(f"{target.stem}.pending{target.suffix}")
    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(source),
        "-map", "0:a:0",
        "-vn", "-af", "aresample=44100:async=1:first_pts=0",
        "-ac",
        "2",
        "-ar",
        "44100",
    ]
    if seconds is not None:
        command.extend(["-t", str(seconds)])
    command.extend(["-c:a", "pcm_s16le", str(pending)])
    _run(command)
    os.replace(pending, target)


def _separate(
    audio: Path,
    target: Path,
    *,
    python: Path,
    env: dict[str, str],
    model: Path,
    use_autocast: bool,
) -> None:
    output_name = f"{target.stem}.pending"
    pending = target.with_name(f"{output_name}.wav")
    command = [
        str(python),
        str(Path(__file__).with_name("separator_cli.py")),
        "--model_filename",
        model.name,
        "--model_file_dir",
        str(model.parent),
        "--output_dir",
        str(target.parent),
        "--output_format",
        "WAV",
        "--single_stem",
        "Vocals",
        "--custom_output_names",
        json.dumps({"Vocals": output_name}),
    ]
    if use_autocast:
        command.append("--use_autocast")
    command.append(str(audio))
    _run(command, env=env)
    if not pending.is_file() or pending.stat().st_size == 0:
        raise RuntimeError(f"人声分离没有生成预期文件：{pending}")
    os.replace(pending, target)


def _prepare_vocals(
    mv_dir: Path,
    source: Path,
    state: dict[str, Any],
    root: Path,
    manifest: dict[str, Any],
) -> Path:
    work = mv_dir / "work"
    ffmpeg = state["executables"]["ffmpeg"]
    mix = work / "mix.wav"
    if not _fresh(mix, source):
        _extract_mix(source, mix, ffmpeg)

    profile = manifest["profiles"]["separator"]
    python = resolve_relative(root, profile["python"])
    model = resolve_relative(root, profile["artifacts"]["separator_model"])
    if not python or not model:
        raise RuntimeError("separator运行时清单不完整")
    env = profile_environment(root, manifest, "separator")
    use_autocast = bool(
        state["components"].get("separator_cuda", {}).get("cuda_available")
    )

    sample_mix = work / "separation-sample.wav"
    sample_vocals = work / "separation-sample" / "vocals.wav"
    sample_vocals.parent.mkdir(parents=True, exist_ok=True)
    if not _fresh(sample_mix, source):
        _extract_mix(source, sample_mix, ffmpeg, seconds=15)
    vocals = work / "vocals.wav"
    sample_needed = not _fresh(sample_vocals, sample_mix, model)
    full_needed = not _fresh(vocals, mix, model)
    if sample_needed and full_needed:
        _run([str(python), str(Path(__file__).with_name("separator_cli.py")), "--pair",
              str(model), str(sample_mix), str(mix), str(sample_vocals), str(vocals),
              str(int(use_autocast))], env=env)
        if not (_fresh(vocals, mix, model) and _fresh(sample_vocals, sample_mix, model)):
            raise RuntimeError("分离样本或全曲人声未生成")
        return vocals
    if sample_needed:
        _separate(
            sample_mix,
            sample_vocals,
            python=python,
            env=env,
            model=model,
            use_autocast=use_autocast,
        )

    if full_needed:
        _separate(
            mix, vocals, python=python, env=env, model=model, use_autocast=use_autocast
        )
    return vocals


def prepare_vocals(mv_dir: Path, runtime_root: str | None = None) -> Path:
    """Independent job after source review. Never reads lyrics or translation."""
    from official_subtitle import discover_official_subtitle
    mv_dir = ensure_workspace(mv_dir)
    if discover_official_subtitle(mv_dir):
        raise ValueError("已有官方字幕，先核对来源")
    state = doctor_state("song", runtime_root, str(common.project_root_for_mv(mv_dir)),
                         only_profile="separator")
    if not state["ready"]:
        raise RuntimeError("人声分离运行时未就绪")
    root = Path(state["runtime_root"])
    return _prepare_vocals(mv_dir, find_source_video(mv_dir), state, root, load_json(root / "runtime.json"))


def _prepare_sofa(
    mv_dir: Path, vocals: Path, root: Path, manifest: dict[str, Any]
) -> Path:
    review = mv_dir / "review" / "alignment"
    song_lab = review / "song.lab"
    sofa_input = mv_dir / "work" / "sofa-input"
    sofa_input.mkdir(parents=True, exist_ok=True)
    sofa_wav = sofa_input / "vocals.wav"
    sofa_lab = sofa_input / "vocals.lab"
    if not _fresh(sofa_wav, vocals):
        shutil.copy2(vocals, sofa_wav)
    if not _fresh(sofa_lab, song_lab):
        shutil.copy2(song_lab, sofa_lab)

    htk = sofa_input / "htk" / "words" / "vocals.lab"
    profile = manifest["profiles"]["sofa"]
    python = resolve_relative(root, profile["python"])
    model = resolve_relative(root, profile["artifacts"]["sofa_model"])
    tool = resolve_relative(root, profile["artifacts"]["sofa_tool"])
    if not python or not model or not tool:
        raise RuntimeError("SOFA运行时清单不完整")
    infer = tool / "onnx_infer.py"
    if not _fresh(htk, sofa_wav, sofa_lab, model, infer):
        _run(
            [
                str(python),
                str(infer),
                "--onnx",
                str(model),
                "--folder",
                str(sofa_input),
                "--g2p",
                "None",
                "--ap_detector",
                "LoudnessSpectralcentroidAPDetector",
                "--out_formats",
                "textgrid,htk",
            ],
            env=profile_environment(root, manifest, "sofa"),
            cwd=tool,
        )
    if not htk.is_file():
        raise RuntimeError(f"SOFA没有生成预期HTK文件：{htk}")
    return htk


def _prepare_candidate_preview(
    mv_dir: Path,
    source: Path,
    candidate: Path,
    *,
    review_cues: list[Cue] | None = None,
) -> tuple[Path, Path, Path]:
    from common import preview_source

    source = preview_source(mv_dir)
    preview_dir = source.parent
    preview_dir.mkdir(parents=True, exist_ok=True)
    preview_video = preview_dir / source.name
    preview_subtitle = preview_dir / f"{source.stem}.srt"
    if (preview_dir / f"{source.stem}.ass").is_file():
        preview_subtitle = preview_dir / f"{source.stem}.candidate.srt"
    # Different candidates can have older timestamps; switching back to the
    # representative must still replace the video-side SRT with that file.
    if preview_subtitle.resolve() != candidate.resolve():
        shutil.copy2(candidate, preview_subtitle)
    cues = load_cues(candidate) if review_cues is None else review_cues
    selected: list[tuple[str, Cue]] = [
        ("开头同步", cues[0]),
        ("中段同步", cues[len(cues) // 2]),
        ("结尾同步", cues[-1]),
        ("最长事件", max(cues, key=lambda cue: cue.end - cue.start)),
        ("最短事件", min(cues, key=lambda cue: cue.end - cue.start)),
    ]
    checkpoints: list[str] = []
    for index, (left, right) in enumerate(zip(cues, cues[1:]), 1):
        if right.start < left.end-0.001:
            checkpoints.append(f"- 第{index}与{index+1}行有局部重叠，须在"
                               f"{format_review_timestamp(right.start)}至{format_review_timestamp(left.end)}修订后才能审定")
    seen: set[tuple[float, float]] = set()
    for label, cue in selected:
        key = (cue.start, cue.end)
        if key in seen:
            continue
        seen.add(key)
        checkpoints.append(
            f"- {label}　{format_review_timestamp(cue.start)}至"
            f"{format_review_timestamp(cue.end)}"
        )
    report = preview_dir / "candidate-preview.md"
    write_text(
        report,
        "\n".join(
            [
                "# MV候选复对配对",
                "",
                f"- 完整片源　{preview_video}",
                f"- 同名外挂字幕　{preview_subtitle}",
                f"- 候选来源　{candidate}",
                "- 视频处理　复用预览目录中的唯一片源，不复制、不重新编码、不封装字幕轨",
                "- 人工主字幕　未修改",
                "- 使用方式　打开本目录中的视频，播放器按同名文件自动加载SRT；已有正式ASS时须手动选择上述候选字幕",
                "",
                "## 复对检查点",
                "",
                *checkpoints,
                "",
                "检查点时间统一使用MM:SS.mmm，超过一小时使用HH:MM:SS.mmm",
                "",
            ]
        ),
    )
    return preview_video, preview_subtitle, report


def _sample_source_frames(mv_dir: Path, source: Path, ffmpeg: str) -> Path:
    audit_dir = mv_dir / "review" / "source-visual-audit"
    frames = audit_dir / "frames"
    frames.mkdir(parents=True, exist_ok=True)
    first = frames / "frame-001.jpg"
    initial = audit_dir/"initial"
    stamp = initial/"source.txt"
    stat = source.stat()
    reused = (stamp.is_file() and stamp.read_text(encoding="utf-8")==f"{stat.st_size}/{stat.st_mtime_ns}"
              and all((initial/f"frame-{i:03d}.jpg").is_file() and (initial/f"frame-{i:03d}.jpg").stat().st_size
                      for i in range(1,13)))
    if reused:
        for i in range(1,13):
            name = f"frame-{i:03d}.jpg"
            shutil.copy2(initial/name,frames/name)
    elif not _fresh(first, source):
        _run(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(source),
                "-vf",
                "fps=1/20,scale=960:-2",
                "-frames:v",
                "12",
                "-q:v",
                "3",
                str(frames / "frame-%03d.jpg"),
            ]
        )
    sampled = sorted(frames.glob("frame-*.jpg"))
    if not sampled:
        raise RuntimeError("画面文字抽样没有生成代表帧")
    report = audit_dir / "audit.md"
    write_text(
        report,
        "\n".join(
            [
                "# MV源画面文字抽样",
                "",
                "- 复用同一片源的12个前置检查点" if reused else "- 抽样间隔　20秒",
                "- 代表帧上限　12",
                f"- 实际代表帧　{len(sampled)}",
                "- 本项是补充抽样，不能代替取源后的source-visual-audit前置检查",
                "- 后续规则　发现成体系歌词时优先采用画面歌词正文、断句及显示时间，停止重复机器对齐",
                "",
            ]
        ),
    )
    return report


def cached_song_inputs(mv_dir, source, root, manifest):
    """Only skip GPU preflight if neither GPU subprocess will be invoked."""
    work = mv_dir / "work"
    folder = work / "sofa-input"
    try:
        profiles = manifest["profiles"]
        sep = resolve_relative(root, profiles["separator"]["artifacts"]["separator_model"])
        sofa = profiles["sofa"]["artifacts"]
        model = resolve_relative(root,sofa["sofa_model"])
        infer = resolve_relative(root,sofa["sofa_tool"]) / "onnx_infer.py"
        return all((
            _fresh(work/"mix.wav",source),
            _fresh(work/"separation-sample.wav",source),
            _fresh(work/"separation-sample/vocals.wav",work/"separation-sample.wav",sep),
            _fresh(work/"vocals.wav",work/"mix.wav",sep),
            _fresh(folder/"vocals.wav",work/"vocals.wav"),
            _fresh(folder/"vocals.lab",mv_dir/"review/alignment/song.lab"),
            _fresh(folder/"htk/words/vocals.lab",folder/"vocals.lab",folder/"vocals.wav",model,infer),
        ))
    except (OSError, KeyError, TypeError, AttributeError):
        return False


def build_song_candidate(mv_dir: Path, runtime_root: str | None = None) -> Path:
    mv_dir = ensure_workspace(mv_dir)
    from official_subtitle import discover_official_subtitle
    from structure_review import start_structure_analysis

    start_structure_analysis(mv_dir)

    if discover_official_subtitle(mv_dir) is not None:
        raise ValueError("已发现官方人工字幕，请先使用official-subtitle-prepare，不按缺少日文轨启动SOFA")
    prepare_alignment(mv_dir)
    pending = _pending_pronunciations(mv_dir)
    if pending:
        raise RuntimeError(f"发现{pending}行读音疑点，见pronunciation-review.tsv，按原文集中核对后续跑")
    source = find_source_video(mv_dir)
    project = str(common.project_root_for_mv(mv_dir))
    from runtime_manager import choose_runtime_root
    bound, _ = choose_runtime_root(runtime_root,project)
    reuse = bound and cached_song_inputs(mv_dir,source,bound,load_json(bound/"runtime.json"))
    state = doctor_state("song",runtime_root=runtime_root,project_root=project,
                         only_profile="base" if reuse else None)
    if not state["ready"]:
        raise RuntimeError("song运行时未就绪：" + "；".join(state.get("issues", [])))
    root = Path(state["runtime_root"])
    manifest = load_json(root / "runtime.json")

    visual_audit = _sample_source_frames(mv_dir, source, state["executables"]["ffmpeg"])
    vocals = _prepare_vocals(mv_dir, source, state, root, manifest)
    preflight_alignment(mv_dir, "sofa", state["executables"]["ffprobe"])
    from sofa_phone_evidence import version_check
    version_report = version_check(vocals,mv_dir/"review/alignment")
    htk = _prepare_sofa(mv_dir, vocals, root, manifest)
    candidate = build_sofa_candidate(mv_dir, htk)
    candidate_check = validate_alignment_candidates(mv_dir, "sofa")
    from structure_review import start_structure_review
    structure_instructions = start_structure_review(mv_dir, candidate)
    preview_video, preview_subtitle, candidate_preview = _prepare_candidate_preview(
        mv_dir, source, candidate
    )
    report = mv_dir / "review" / "alignment" / "candidate-build.md"
    write_text(
        report,
        "\n".join(
            [
                "# MV歌曲候选构建",
                "",
                f"- 运行时状态　{state['status']}",
                f"- 分离人声　{vocals}",
                f"- 缓存核对　{'复用分离人声及全曲HTK' if reuse else '逐项检查分离与SOFA输入'}",
                f"- 版本初查　{version_report}",
                f"- SOFA输出　{htk}",
                f"- 画面文字抽样　{visual_audit}",
                f"- 字幕候选　{candidate}",
                f"- 句内音素侧车　{candidate_check.with_name('sofa-line-phones.json')}",
                f"- 候选结构与静音复核　{candidate_check}",
                f"- 候选复对片源　{preview_video}",
                f"- 候选复对字幕　{preview_subtitle}",
                f"- 候选复对说明　{candidate_preview}",
                "- 正式ASS预览　候选确认并提升为master.ass后再生成",
                "- 人工主字幕　未修改",
                f"- 结构校准入口　{structure_instructions}",
                "- 下一步　沿用整曲粗结构，核对完整分组及变体，导出原始SOFA和独立音频锚点，在现有编辑器并列查看与预览平均建议，再完成整曲复对",
                "",
            ]
        ),
    )
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="可续跑的MV歌曲候选构建器")
    parser.add_argument("--mv-dir", required=True, type=Path)
    parser.add_argument("--runtime-root")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = build_song_candidate(args.mv_dir, args.runtime_root)
    except Exception as error:
        print(f"error={error}")
        return 2
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
