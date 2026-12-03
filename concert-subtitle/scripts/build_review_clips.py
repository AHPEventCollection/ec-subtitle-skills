from __future__ import annotations

import argparse
import math
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from common import (
    VERSION,
    canonical_hash,
    console_version,
    file_sha256,
    load_events,
    load_manifest,
    read_json,
    resolve_binary,
    resolve_review_media,
    section_directory,
    write_json,
)
from merge_concert_subtitles import render_ass, subtitle_positions
from preview_encoding import (
    PREVIEW_ENCODERS,
    PREVIEW_PROFILE,
    PREVIEW_SCALE,
    preview_encoding_args,
    run_preview_command,
    select_preview_encoder,
)
from edit_timeline import concat_filter, edit_map, map_captions, output_duration
from review_wave import waveform


def render_review_video(
    *,
    source: Path,
    output_path: Path,
    start: float,
    end: float,
    ffmpeg: Path,
    mapping: list[dict[str, float]] | None = None,
    whole: bool = False,
    encoder: str = "libx264",
    allow_cpu_fallback: bool = False,
    concert_dir: Path | None = None,
    task_id: str = "preview-encode",
) -> dict[str, Any]:
    if start < 0 or end <= start:
        raise ValueError("审查片段必须使用非负起点和正时长")
    output_path.parent.mkdir(parents=True, exist_ok=True)

    def _build_command(enc: str) -> list[str]:
        encode_args = preview_encoding_args(enc)
        if mapping:
            return [str(ffmpeg), "-nostdin", "-hide_banner", "-loglevel", "error", "-n",
                    "-i", str(source), "-filter_complex",
                    concat_filter(mapping) + f";[editv]{PREVIEW_SCALE}[preview]",
                    "-map", "[preview]", "-map", "[edita]", *encode_args,
                    "-movflags", "+faststart", str(output_path)]
        if whole:
            # Keep both tracks on one clock; resetting each stream loses the opening delay.
            return [str(ffmpeg), "-nostdin", "-v", "error", "-n", "-copyts", "-start_at_zero",
                    "-i", str(source), "-map", "0:v:0", "-map", "0:a:0", "-vf", PREVIEW_SCALE,
                    *encode_args, "-movflags", "+faststart", str(output_path)]
        return [
            str(ffmpeg),
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-ss",
            f"{start:.3f}",
            "-t",
            f"{end - start:.3f}",
            "-i",
            str(source),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0",
            "-sn",
            "-dn",
            "-vf",
            f"{PREVIEW_SCALE},setpts=PTS-STARTPTS",
            "-af",
            "asetpts=PTS-STARTPTS",
            *encode_args,
            "-movflags",
            "+faststart",
            str(output_path),
        ]

    started_at = datetime.now(timezone.utc).isoformat()
    clock = time.monotonic()
    used_encoder = encoder
    try:
        run_preview_command(_build_command(used_encoder), encoder=used_encoder,
                            concert_dir=concert_dir, task_id=task_id)
    except subprocess.CalledProcessError:
        if not (allow_cpu_fallback and used_encoder != "libx264"):
            raise
        output_path.unlink(missing_ok=True)
        used_encoder = "libx264"
        run_preview_command(_build_command(used_encoder), encoder=used_encoder,
                            concert_dir=concert_dir, task_id=task_id)
    if whole and not mapping:
        import json
        from render_policy import check_origin
        probe = ffmpeg.with_name("ffprobe" + ffmpeg.suffix)
        def streams(path):
            return json.loads(subprocess.check_output([str(probe), "-v", "error", "-show_entries",
                              "stream=codec_type,start_time", "-of", "json", str(path)]))["streams"]
        check_origin(streams(source), streams(output_path))
    return {"started_at": started_at, "finished_at": datetime.now(timezone.utc).isoformat(),
            "encoding_seconds": time.monotonic() - clock, "encoder": used_encoder}


def _window_events(
    events: list[dict[str, Any]],
    section_start: float,
    window_start: float,
    window_end: float,
) -> list[dict[str, Any]]:
    shifted = []
    for event in events:
        absolute_start = section_start + float(event["start"])
        absolute_end = section_start + float(event["end"])
        if absolute_end <= window_start or absolute_start >= window_end:
            continue
        shifted.append(
            {
                **event,
                "start": max(0.0, absolute_start - window_start),
                "end": min(window_end - window_start, absolute_end - window_start),
            }
        )
    return shifted


def _section_review_window(
    section: dict[str, Any],
    events: list[dict[str, Any]],
) -> tuple[str, float, float]:
    return "full_section", float(section["start"]), float(section["end"])


def review_basename(section: dict[str, Any]) -> str:
    """Keep the stable sequence ID and add a filesystem-safe song title."""
    section_id = section["id"]
    if section.get("type") != "song":
        return section_id
    title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(section.get("title") or ""))
    title = " ".join(title.split())[:80].strip(" .")
    return f"{section_id}_{title}" if title else section_id


def verify_delivery_section(concert_dir, section, events):
    """Every formal review file, song, medley or MC, must pass the full section gate first."""
    from song_sofa import require_song_sofa
    section_dir = section_directory(concert_dir, section["id"])
    package = read_json(section_dir / "input.json")
    if (package.get("section_type") != section.get("type") or package.get("section_id") != section["id"]
            or package.get("section_start") != section["start"]
            or package.get("section_end") != section["end"]):
        raise ValueError(f"{section['id']}工作包与交付Manifest不一致")
    require_song_sofa(section_dir, package, events)
    from validate_section import validate_section
    gate = validate_section(section_dir, update=False, persist=False)
    if gate["hard_failures"]:
        raise ValueError(f"{section['id']}交付检查失败：{gate['hard_failures']}")


def draft_visible(concert_dir, section, events, duration):
    """Split a draft's events into shown and held back.

    Sung lines are shown only on verified SOFA timing, whatever else is unfinished; spoken
    lines and other timed text may be shown as they are. Nothing is shown without a time.
    """
    from song_sofa import check_song_sofa, needs_sofa, singing
    section_dir = section_directory(concert_dir, section["id"])
    timed_events = [event for event in events if timed(event, duration)]
    untimed = [event for event in events if not timed(event, duration)]
    try:
        package = read_json(section_dir / "input.json")
    except (OSError, ValueError):
        package = {}
    if not needs_sofa(package, events):
        return timed_events, untimed, None
    report_path = section_dir / "report.json"
    report = read_json(report_path) if report_path.is_file() else {}
    problems = check_song_sofa(section_dir, package, events, report)
    if not problems:
        return timed_events, untimed, None
    sung = {id(event) for event in singing(events)}
    return ([event for event in timed_events if id(event) not in sung], untimed,
            {"held_back": len(sung), "reason": problems[0]["detail"]})


def gate_failures(concert_dir, section):
    """Hard failures of the current section state, computed without touching gate or status."""
    section_dir = section_directory(concert_dir, section["id"])
    try:
        from validate_section import validate_section
        return list(validate_section(section_dir, update=False, persist=False)["hard_failures"])
    except FileNotFoundError as error:
        return [{"code": "missing_work_package_or_events", "detail": str(error)}]
    except (OSError, ValueError, KeyError, TypeError) as error:
        return [{"code": "gate_could_not_run", "detail": str(error)}]


def timed(event, duration):
    try:
        start, end = float(event["start"]), float(event["end"])
    except (KeyError, TypeError, ValueError):
        return False
    return math.isfinite(start) and math.isfinite(end) and 0 <= start < end <= duration + 1e-9


def failure_lines(failures):
    lines = []
    for failure in failures:
        detail = {key: value for key, value in failure.items() if key not in {"code", "uncovered_lines"}}
        lines.append(f"  {failure['code']}" + (f"  {detail}" if detail else ""))
        for row in failure.get("uncovered_lines", []):
            lines.append(f"    缺第{row['line']}行  {row['text']}")
    return lines


def build_draft_clips(
    concert_dir: Path,
    section_ids: set[str] | None = None,
    ffmpeg_value: str | None = None,
    output_dir: Path | None = None,
    encoder: str = "auto",
) -> list[dict[str, Any]]:
    """Let a person look at unfinished work without pretending it passed anything.

    Drafts land in their own folder, name every open gate failure next to the files and
    never touch events, gate reports, status or the formal review folder.
    """
    concert_dir = concert_dir.resolve()
    manifest = load_manifest(concert_dir)
    source = resolve_review_media(manifest, concert_dir)
    ffmpeg = resolve_binary("ffmpeg", ffmpeg_value)
    review_root = (output_dir or concert_dir / "待检查" / "草稿").resolve()
    review_root.mkdir(parents=True, exist_ok=True)
    receipt_path = concert_dir / "run" / "evidence" / "draft-review.json"
    previous = read_json(receipt_path).get("sections", {}) if receipt_path.is_file() else {}
    records, summaries = dict(previous), []
    selected_encoder: str | None = None
    report = ["草稿检查材料：未通过门禁的内容原样列在下面，不能当作正式检查稿、批准依据或成片来源", ""]
    for section in manifest["sections"]:
        if section_ids and section["id"] not in section_ids:
            continue
        section_dir = section_directory(concert_dir, section["id"])
        start, end = float(section["start"]), float(section["end"])
        events_path = section_dir / "events.json"
        events = load_events(events_path) if events_path.is_file() else []
        failures = gate_failures(concert_dir, section)
        usable, untimed, withheld = draft_visible(concert_dir, section, events, end - start)
        basename = review_basename(section)
        video, subtitle = review_root / f"{basename}.mp4", review_root / f"{basename}.ass"
        old = previous.get(section["id"], {})
        notes = []
        if withheld:
            notes.append(f"SOFA未核验，{withheld['held_back']}句唱词不显示：{withheld['reason']}")
        contract = {"preview_profile": PREVIEW_PROFILE, "source": str(source),
                    "size": source.stat().st_size, "mtime_ns": source.stat().st_mtime_ns,
                    "start": start, "end": end}
        if not (video.is_file() and old.get("media_contract") == contract
                and old.get("video_sha256") == file_sha256(video)):
            if video.exists():
                raise FileExistsError(f"已有视频与本轮记录不匹配，保留文件：{video}；请指定新的--output-dir")
            if selected_encoder is None:
                selected_encoder, _ = select_preview_encoder(ffmpeg, concert_dir=concert_dir, requested=encoder)
            render_review_video(
                source=source, output_path=video, start=start, end=end, ffmpeg=ffmpeg,
                encoder=selected_encoder, allow_cpu_fallback=encoder == "auto",
                concert_dir=concert_dir, task_id=f"preview-draft-{section['id']}",
            )
        subtitle_sha = old.get("subtitle_sha256")
        if subtitle.exists() and subtitle_sha != file_sha256(subtitle):
            # Keep the generated hash so status can keep reporting the edit
            notes.append("草稿字幕已被人工修改，本轮保留不覆盖")
        elif usable:
            try:
                text = render_ass(
                    [{**event, "section_id": section["id"]} for event in usable],
                    f"{section['id']}-草稿" + ("-未过门禁" if failures else ""),
                    positions=subtitle_positions(manifest, {section["id"]}))
            except ValueError as error:
                notes.append(f"未生成字幕：{error}")
            else:
                subtitle.write_text(text, encoding="utf-8-sig", newline="\n")
                subtitle_sha = file_sha256(subtitle)
        else:
            notes.append("没有可显示的字幕事件，只有视频")
        records[section["id"]] = {
            **waveform(video, video.with_suffix(".waveform.json"), ffmpeg, old),
            "video": str(video), "video_sha256": file_sha256(video), "media_contract": contract,
            "subtitle": str(subtitle) if subtitle.is_file() else None, "subtitle_sha256": subtitle_sha,
            "events_sha256": file_sha256(events_path) if events_path.is_file() else None,
            "hard_failures": failures, "untimed_event_count": len(untimed),
            "sofa_withheld": withheld}
        report.append(f"{basename}  {section.get('title', '')}  "
                      + ("门禁未过" if failures else "门禁已过，可改用正式检查稿导出"))
        report += failure_lines(failures)
        report += [f"  无有效时间  {event.get('source_text', '')}" for event in untimed]
        report += [f"  {note}" for note in notes] + [""]
        summaries.append({"section_id": section["id"], "video": str(video),
                          "subtitle": records[section["id"]]["subtitle"],
                          "hard_failure_count": len(failures)})
    (review_root / "门禁未过清单.txt").write_text("\n".join(report), encoding="utf-8-sig")
    write_json(receipt_path, {"draft_only": True, "source": str(source), "sections": records})
    return summaries


def readback_ass(path, expected):
    if path.read_text(encoding="utf-8-sig") != expected:
        raise ValueError("交付ASS回读与已核验事件不一致")


def build_review_clips(
    concert_dir: Path,
    section_ids: set[str] | None = None,
    ffmpeg_value: str | None = None,
    output_dir: Path | None = None,
    encoder: str = "auto",
) -> list[dict[str, Any]]:
    concert_dir = concert_dir.resolve()
    manifest = load_manifest(concert_dir)
    # Validate the complete selection before creating ANY user-facing output
    for section in manifest["sections"]:
        if not section_ids or section["id"] in section_ids:
            verify_delivery_section(concert_dir, section, load_events(
                section_directory(concert_dir, section["id"]) / "events.json"))
    source = resolve_review_media(manifest, concert_dir)
    ffmpeg = resolve_binary("ffmpeg", ffmpeg_value)
    # One active formal review directory, even on a partial rerun.
    prior_roots = set()
    for row in manifest["sections"]:
        record = concert_dir / "run" / "evidence" / f"review-{row['id']}.json"
        if record.is_file() and (saved := read_json(record).get("subtitle")):
            prior_roots.add(Path(saved).resolve().parent)
    review_root = (output_dir or (next(iter(prior_roots)) if len(prior_roots) == 1
                                 else concert_dir / "待检查")).resolve()
    if prior_roots - {review_root} and (not output_dir or
            (section_ids and set(section_ids) != {row["id"] for row in manifest["sections"]})):
        raise ValueError("本轮检查稿须集中在同一目录；保留人工稿，另开完整轮次才能更换位置")
    review_root.mkdir(parents=True, exist_ok=True)
    summaries = []
    selected_encoder: str | None = None

    for section in manifest["sections"]:
        if section_ids and section["id"] not in section_ids:
            continue
        section_dir = section_directory(concert_dir, section["id"])
        events = load_events(section_dir / "events.json")
        label, start, end = _section_review_window(section, events)
        shifted_events = _window_events(
            events,
            float(section["start"]),
            start,
            end,
        )
        shifted_events = [{**event, "section_id": section["id"]} for event in shifted_events]
        basename = review_basename(section)
        subtitle_path = review_root / f"{basename}.ass"
        output_path = review_root / f"{basename}.mp4"
        receipt_path = concert_dir / "run" / "evidence" / f"review-{section['id']}.json"
        receipt = read_json(receipt_path) if receipt_path.is_file() else {}
        # Do not silently replace the receipt of an older or manually edited pair
        previous_paths = [review_root / f"{section['id']}{suffix}" for suffix in (".mp4", ".ass")]
        previous_paths += [Path(receipt[key]) for key in ("video", "subtitle") if receipt.get(key)]
        for previous in previous_paths:
            if (previous.parent == review_root and previous not in (output_path, subtitle_path)
                    and previous.exists()):
                raise FileExistsError(f"保留旧命名的检查文件：{previous}；换目录时须导出完整检查轮次")
        media_contract = {
            "preview_profile": PREVIEW_PROFILE,
            "source": str(source), "size": source.stat().st_size,
            "mtime_ns": source.stat().st_mtime_ns, "start": start, "end": end,
        }
        reuse_video = output_path.is_file() and (
            receipt.get("video") == str(output_path)
            and receipt.get("media_contract") == media_contract
            and receipt.get("video_sha256") == file_sha256(output_path)
        )
        if output_path.exists() and not reuse_video:
            raise FileExistsError(f"已有视频与本轮记录不匹配，保留文件：{output_path}；换目录时须导出完整检查轮次")
        if subtitle_path.exists() and (
            receipt.get("subtitle") != str(subtitle_path)
            or receipt.get("subtitle_sha256") != file_sha256(subtitle_path)
        ):
            if reuse_video:
                waveform(output_path, output_path.with_suffix(".waveform.json"), ffmpeg, receipt)
            raise FileExistsError(f"保留人工修改或来源未知的字幕：{subtitle_path}；请从当前检查目录回灌修订")
        caption_text = render_ass(shifted_events, f"{section['id']}-{label}",
                                  positions=subtitle_positions(manifest, {section["id"]}))
        subtitle_path.write_text(
            caption_text,
            encoding="utf-8-sig",
            newline="\n",
        )
        timing = receipt.get("encoding", {}) if reuse_video else {}
        if not reuse_video:
            if selected_encoder is None:
                selected_encoder, _ = select_preview_encoder(ffmpeg, concert_dir=concert_dir, requested=encoder)
            timing = render_review_video(
                source=source,
                output_path=output_path,
                start=start,
                end=end,
                ffmpeg=ffmpeg,
                encoder=selected_encoder,
                allow_cpu_fallback=encoder == "auto",
                concert_dir=concert_dir,
                task_id=f"preview-section-{section['id']}",
            ) or {}
        summaries.append(
            {
                "section_id": section["id"],
                "clip_count": 1,
                "review_point": label,
                "start": start,
                "end": end,
                "video": str(output_path),
                "subtitle": str(subtitle_path),
            }
        )
        if output_path.is_file():
            verify_delivery_section(concert_dir, section, load_events(section_dir / "events.json"))
            if load_events(section_dir / "events.json") != events:
                raise ValueError("歌曲事件在导出期间变化，请重新生成")
            readback_ass(subtitle_path, caption_text)
            summaries[-1].update(waveform(output_path, output_path.with_suffix(".waveform.json"), ffmpeg, receipt))
            write_json(receipt_path, {
                **summaries[-1], "source": str(source),
                "media_contract": media_contract,
                "video_sha256": file_sha256(output_path),
                "subtitle_sha256": file_sha256(subtitle_path),
                "events_sha256": file_sha256(section_dir / "events.json"),
                "encoding": timing,
            })
    return summaries


def build_source_preview(
    concert_dir: Path, output_dir: Path | None = None, *,
    lightweight_video: bool = False, ffmpeg_value: str | None = None, draft: bool = False,
    encoder: str = "auto",
) -> Path:
    """Export available events in source time without approval or formal merge writes."""
    concert_dir = concert_dir.resolve()
    manifest = load_manifest(concert_dir)
    source = resolve_review_media(manifest, concert_dir)
    folder = "整场预览" if lightweight_video else "整场候选"
    base = concert_dir / "待检查" / "草稿" if draft else concert_dir / "待检查"
    root = (output_dir or base / folder).resolve()
    subtitle = root / ("整场预览.ass" if lightweight_video else f"{source.stem}.candidate.ass")
    note = root / "打开方式.txt"
    receipt_name = ("full-preview" if lightweight_video else "source-preview") + ("-draft" if draft else "")
    receipt_path = concert_dir / "run" / "evidence" / f"{receipt_name}.json"
    failed: dict[str, list] = {}
    held_back: dict[str, dict] = {}
    receipt = read_json(receipt_path) if receipt_path.is_file() else {}
    if not lightweight_video and (subtitle.exists() or note.exists()):
        raise FileExistsError(f"保留已有整场候选：{root}；新一轮请指定新的--output-dir")
    if lightweight_video and subtitle.exists() and (
        receipt.get("subtitle") != str(subtitle)
        or receipt.get("subtitle_sha256") != file_sha256(subtitle)
    ):
        raise FileExistsError(f"保留人工修改或来源未知的字幕：{subtitle}")
    events = []
    included, missing = [], []
    for section in manifest["sections"]:
        path = section_directory(concert_dir, section["id"]) / "events.json"
        if not path.is_file():
            missing.append(section["id"])
            continue
        local = load_events(path)
        duration = float(section["end"]) - float(section["start"])
        if draft:
            problems = gate_failures(concert_dir, section)
            if problems:
                failed[section["id"]] = problems
            local, _, withheld = draft_visible(concert_dir, section, local, duration)
            if withheld:
                held_back[section["id"]] = withheld
        else:
            verify_delivery_section(concert_dir, section, local)
        if not local:
            missing.append(section["id"])
            continue
        for event in local:
            if not (0 <= float(event["start"]) < float(event["end"]) <= duration + 1e-9):
                raise ValueError(f"{section['id']}存在非法时间或越界事件")
            events.append({**event,
                           "section_id": section["id"],
                           "start": float(section["start"]) + float(event["start"]),
                           "end": float(section["start"]) + float(event["end"])})
        included.append({"section_id": section["id"], "events_sha256": file_sha256(path)})
    if not events:
        raise ValueError("尚无可导出的字幕事件")
    events.sort(key=lambda event: (event["start"], event["end"]))
    positions = subtitle_positions(manifest, {row["section_id"] for row in included})
    source_keys = {(row.get("section_id"), row.get("id")) for row in events}
    if any((row["section_id"], row["event_id"]) not in source_keys for row in positions):
        raise ValueError("局部字幕位置引用的事件不存在")
    mapping = edit_map(manifest) if lightweight_video else None
    events = map_captions(events, mapping)
    output_keys = {(row.get("section_id"), row.get("id")) for row in events}
    positions = [row for row in positions if (row["section_id"], row["event_id"]) in output_keys]
    title = "整场草稿-未过门禁" if failed else "整场候选-未批准"
    caption_text = render_ass(events, title, positions=positions)
    if lightweight_video:
        from song_progress import merge_review_ass, render_song_progress_ass
        caption_text = merge_review_ass(caption_text, render_song_progress_ass(manifest))
    root.mkdir(parents=True, exist_ok=True)
    video = source
    video_record = {}
    if lightweight_video:
        video = root / "整场预览.mp4"
        duration = output_duration(manifest)
        contract = {"source": str(source), "size": source.stat().st_size,
                    "mtime_ns": source.stat().st_mtime_ns, "duration": duration,
                    "preview_profile": PREVIEW_PROFILE + "-shared-origin-v2"}
        if mapping:
            contract["edit_map_sha256"] = canonical_hash(mapping)
        reuse = video.is_file() and receipt.get("video") == str(video) and (
            receipt.get("media_contract") == contract
            and receipt.get("video_sha256") == file_sha256(video)
        )
        if video.exists() and not reuse:
            raise FileExistsError(f"保留与本轮记录不匹配的视频：{video}；请指定新的--output-dir")
        timing = receipt.get("encoding", {}) if reuse else {}
        if not reuse:
            options = {"mapping": mapping} if mapping else {}
            ffmpeg_bin = resolve_binary("ffmpeg", ffmpeg_value)
            chosen, _ = select_preview_encoder(ffmpeg_bin, concert_dir=concert_dir, requested=encoder)
            timing = render_review_video(
                source=source, output_path=video, start=0, end=duration,
                ffmpeg=ffmpeg_bin, whole=True, encoder=chosen,
                allow_cpu_fallback=encoder == "auto",
                concert_dir=concert_dir, task_id="preview-full-concert", **options,
            ) or {}
        video_record = {"video": str(video), "video_sha256": file_sha256(video),
                        "media_contract": contract, "encoding": timing}
    video_record.update(waveform(video, root / (video.stem + ".waveform.json"),
                                 resolve_binary("ffmpeg", ffmpeg_value), receipt))
    subtitle.write_text(caption_text, encoding="utf-8-sig")
    readback_ass(subtitle, caption_text)
    for row in included:
        path = section_directory(concert_dir, row["section_id"]) / "events.json"
        section = next(s for s in manifest["sections"] if s["id"] == row["section_id"])
        if not draft:
            verify_delivery_section(concert_dir, section, load_events(path))
        if file_sha256(path) != row["events_sha256"]:
            raise ValueError("事件在导出期间变化，请重新生成")
    playback = "同名ASS自动加载；仅字幕变化时复用视频\n" if lightweight_video else "视频不复制、不转码；手动加载候选ASS\n"
    note.write_text(f"打开视频：{video}\n字幕：{subtitle.name}\n"
                    f"这是未批准的候选，不是正式合并结果\n缺少字幕的分段：{', '.join(missing) or '无'}\n"
                    + playback
                    + "".join(f"门禁未过 {section_id}\n" + "\n".join(failure_lines(problems)) + "\n"
                              for section_id, problems in failed.items())
                    + "".join(f"SOFA未核验 {section_id}：{row['held_back']}句唱词不显示\n"
                              for section_id, row in held_back.items()),
                    encoding="utf-8-sig")
    write_json(receipt_path, {
        "candidate_only": True, "draft": draft, "hard_failures": failed, "sofa_withheld": held_back,
        "source": str(source), "subtitle": str(subtitle),
        "subtitle_sha256": file_sha256(subtitle), "included": included, "missing": missing,
        **video_record,
    })
    return subtitle


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="生成逐段审查片段")
    parser.add_argument("--concert-dir", required=True, type=Path)
    parser.add_argument("--section", action="append", dest="sections")
    parser.add_argument("--ffmpeg")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--mode", choices=("sections", "source", "preview"), default="sections")
    parser.add_argument("--encoder", choices=PREVIEW_ENCODERS, default="auto",
                        help="预览编码器选择，默认auto优先探测硬件编码并自动回退CPU")
    parser.add_argument("--draft", action="store_true",
                        help="门禁未过也导出到待检查/草稿，并列出每段未过原因；不能用于批准或成片")
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    console_version("build_review_clips")
    if args.mode in {"source", "preview"}:
        if args.sections:
            raise ValueError("整场候选模式不接受--section")
        print(build_source_preview(args.concert_dir, args.output_dir,
                                   lightweight_video=args.mode == "preview", ffmpeg_value=args.ffmpeg,
                                   draft=args.draft, encoder=args.encoder))
        return 0
    if args.draft:
        for summary in build_draft_clips(args.concert_dir, set(args.sections or []),
                                         args.ffmpeg, args.output_dir, encoder=args.encoder):
            print(f"{summary['section_id']}: draft hard_failures={summary['hard_failure_count']}")
        return 0
    summaries = build_review_clips(
        args.concert_dir,
        set(args.sections or []),
        args.ffmpeg,
        args.output_dir,
        encoder=args.encoder,
    )
    for summary in summaries:
        print(f"{summary['section_id']}: clips={summary['clip_count']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
