"""MV adapter: file-based structural candidates; never changes the manual master."""
from __future__ import annotations

import subprocess
from pathlib import Path

from common import ensure_workspace, find_source_video, probe_media, resolve_binary
from structure_timing import (
    FIELDS, EVENT_FIELDS, audio_onsets, normalized_events, prepare_review, proposed_review,
    read_srt_against, write_tsv, write_rhythm_hints,
)
from subtitle_io import Cue, load_cues
from phrase_structure import phrase_mode, prepare_phrases, proposed_phrases


def start_structure_analysis(mv_dir: Path) -> Path:
    """Start before precision alignment; never overwrite the operator's outline."""
    output = mv_dir / "review" / "structure"
    output.mkdir(parents=True, exist_ok=True)
    outline = output / "整曲结构.txt"
    if not outline.exists():
        outline.write_text("整曲结构分析\n\n先结合完整歌词和实际音频记录各段顺序、重复关系、增删与变奏\n"
            "独唱、交替、齐唱和未确定区间另行记录，先用稳定匿名ID，不按重复结构自动复制身份\n"
            "结构分析由执行者完成，不要求用户填表；没有重复也保留独有段，不增加审批轮次\n"
            "精修前完成粗结构；初稿后用phrases.tsv对应具体句子，同一组可用空位表示缺句\n",
            encoding="utf-8")
    return outline


def events_from_candidate(candidate: Path) -> list[dict]:
    return normalized_events([dict(id=str(i), start=c.start, end=c.end,
        source_text=c.japanese, translation=c.chinese) for i, c in enumerate(load_cues(candidate), 1)])


def start_structure_review(mv_dir: Path, candidate: Path) -> Path:
    start_structure_analysis(mv_dir)
    output = mv_dir / "review" / "structure"
    output.mkdir(parents=True, exist_ok=True)
    plan = mv_dir / "review" / "structure.tsv"
    if not plan.exists():
        write_tsv(plan, [], FIELDS)
    instructions = output / "start.md"
    events = events_from_candidate(candidate)
    initial = output / "initial-events.tsv"
    if not initial.exists():
        write_tsv(initial, events, EVENT_FIELDS)
    instructions.write_text("\n".join([
        "# 下一步：整曲结构与乐句对应", "",
        "沿用精修前的整曲结构分析，structure-prepare默认建立整曲参考与重复文字候选",
        "主线程核对review/phrases.tsv的整曲完整分组、变体、实际音频关系与歌者参照，默认reference=no",
        "现有字幕编辑器使用structure-editor-export/import交接，保存稳定句ID与人工调整",
        "运行structure-audio生成独立音频锚点，导出原始SOFA供编辑器并列查看和平均预览；回灌后structure-propose整理整曲候选，独有段继续处理",
        "旧整轮工程仅在显式--cycle时沿用，不把完整一番/二番作为新任务前置", ""
    ]), encoding="utf-8")
    return instructions


def _context(mv_dir: Path, candidate: Path) -> dict:
    mv_dir = ensure_workspace(mv_dir)
    if candidate.name == "official-subtitle.srt":
        from official_subtitle import validate_official_candidate
        validate_official_candidate(mv_dir, candidate)
    source = find_source_video(mv_dir)
    info = probe_media(source)
    return dict(mv_dir=mv_dir, source=source, events=events_from_candidate(candidate),
        duration=info.duration, plan=mv_dir / "review" / "structure.tsv",
        output=mv_dir / "review" / "structure")


def prepare_structure(mv_dir: Path, candidate: Path, cycle: str | None = None) -> Path:
    ctx = _context(mv_dir, candidate)
    pointer = ctx["output"] / "candidate-source.txt"
    if pointer.exists() and Path(pointer.read_text(encoding="utf-8").strip()).resolve() != candidate.resolve():
        raise ValueError("已有代表段来自另一候选，请使用新的审核工作区")
    if cycle is None and not (ctx["output"] / "selection.tsv").exists():
        result = prepare_phrases(ctx["events"], mv_dir / "review" / "phrases.tsv", ctx["duration"], ctx["output"])
    else:
        if phrase_mode(ctx["output"]):
            raise ValueError("当前为乐句工程，不用--cycle覆盖；每组参考在phrases.tsv选择")
        result = prepare_review(ctx["events"], ctx["plan"], ctx["duration"], ctx["output"], cycle=cycle)
    pointer.write_text(str(candidate.resolve()), encoding="utf-8")
    from song_candidate import _prepare_candidate_preview
    # The MV keeps the full, unchanged source. The reference retains absolute timestamps.
    _prepare_candidate_preview(mv_dir, ctx["source"], result["reference"])
    return result["report"]


def _onsets(ctx: dict) -> list[float]:
    audio = ctx["mv_dir"] / "work" / "structure-mix.wav"
    ffmpeg = resolve_binary("ffmpeg")
    if not audio.is_file() or audio.stat().st_mtime_ns < ctx["source"].stat().st_mtime_ns:
        subprocess.run([str(ffmpeg), "-v", "error", "-nostdin", "-y", "-i", str(ctx["source"]),
            "-vn", "-ac", "1", "-ar", "8000", "-c:a", "pcm_s16le", str(audio)], check=True)
    return audio_onsets(audio, ffmpeg)


def propose_structure(mv_dir: Path, *, write: bool = True) -> Path:
    output = mv_dir / "review" / "structure"
    pointer = output / "candidate-source.txt"
    if not pointer.is_file():
        raise ValueError("先运行structure-prepare并校准选定的参考乐句")
    candidate = Path(pointer.read_text(encoding="utf-8").strip())
    ctx = _context(mv_dir, candidate)
    if phrase_mode(output):
        result, _ = proposed_phrases(ctx["events"], mv_dir / "review" / "phrases.tsv", ctx["duration"], output, ctx["source"], write=write)
    else:
        result, _ = proposed_review(ctx["events"], ctx["plan"], ctx["duration"], output, _onsets(ctx), write=write)
    target = output / "structure-candidate.srt"
    if write:
        from song_candidate import _prepare_candidate_preview
        _prepare_candidate_preview(mv_dir, ctx["source"], target, review_cues=[
            Cue(e["start"], e["end"], e["translation"], e["source_text"]) for e in result])
    else:
        checked = read_srt_against(target, result)
        if any(e["end"] > ctx["duration"] for e in checked) or any(
                b["start"] < a["end"] - 0.001 for a, b in zip(checked, checked[1:])):
            raise ValueError("结构候选局部修订后仍有越界或重叠")
    return target


def preview_structure(mv_dir: Path) -> Path:
    output = mv_dir / "review" / "structure"
    candidate = Path((output / "candidate-source.txt").read_text(encoding="utf-8").strip())
    ctx = _context(mv_dir, candidate)
    if phrase_mode(output):
        expected, _ = proposed_phrases(ctx["events"], mv_dir / "review" / "phrases.tsv", ctx["duration"], output, ctx["source"], write=False)
    else:
        expected, _ = proposed_review(ctx["events"], ctx["plan"], ctx["duration"], output, _onsets(ctx), write=False)
    target = output / "structure-candidate.srt"
    edited = read_srt_against(target, expected)
    from song_candidate import _prepare_candidate_preview
    _, _, report = _prepare_candidate_preview(mv_dir, ctx["source"], target, review_cues=[
        Cue(e["start"], e["end"], e["translation"], e["source_text"]) for e in edited])
    return report


def rhythm_structure(mv_dir: Path, candidate: Path) -> Path:
    ctx = _context(mv_dir, candidate)
    return write_rhythm_hints(ctx["plan"], _onsets(ctx), ctx["output"])


def validate_structure_promotion(mv_dir: Path, candidate: Path) -> None:
    if candidate.name == "picture-lyrics.srt":
        return
    output = mv_dir / "review" / "structure"
    if not (output / "start.md").exists() and not (output / "candidate-source.txt").exists():
        return
    if candidate.resolve() != (output / "structure-candidate.srt").resolve():
        raise ValueError("当前歌曲须先完成乐句复用或旧版完整代表段推广，再审定structure-candidate.srt")
    propose_structure(mv_dir, write=False)


def export_structure_editor(mv_dir: Path, target: str) -> Path:
    from editor_handoff import export_editor
    from waveform import generate_preview_waveform
    if not phrase_mode(mv_dir / "review" / "structure"):
        raise ValueError("先建立新版乐句工程，再对接编辑器")
    source = find_source_video(mv_dir)
    generate_preview_waveform(mv_dir)
    return export_editor(mv_dir, source, probe_media(source).duration, target=target)


def import_structure_editor(mv_dir: Path, reviewed: Path, target: str) -> Path:
    from editor_handoff import import_editor
    result = import_editor(mv_dir, reviewed, target=target)
    if target == "candidate":
        preview_structure(mv_dir)
    return result
