from __future__ import annotations

import argparse
import math
import re
from pathlib import Path
from typing import Any

from audit_concert_coverage import GAP_TOLERANCE_SECONDS, timeline_gaps
from common import (
    CANDIDATE_BOUNDARY_MARK,
    GAP_DISPOSITIONS,
    SCHEMA_VERSION,
    SECTION_TYPES,
    VERSION,
    console_version,
    ensure_audio_path,
    file_fingerprint,
    manifest_path,
    portable_path,
    read_json,
    utc_now,
    validate_filename_component,
    write_json,
)
from lyrics_source import fetch_one

_SECTION_ID = re.compile(r"^[a-z0-9_-]+$")


def _duration_from_preflight(concert_dir: Path) -> float | None:
    path = concert_dir / "run" / "evidence" / "preflight.json"
    if not path.is_file():
        return None
    return float(read_json(path)["duration_seconds"])


def _resolve_input_path(value: str | None, sections_file: Path) -> Path | None:
    if not value:
        return None
    path = Path(value)
    if not path.is_absolute():
        path = sections_file.parent / path
    return path.resolve()


def _resolve_missing_song_lyrics(
    sections: list[dict[str, Any]],
    concert_dir: Path,
    cookie_file: Path | None,
) -> None:
    output_dir = concert_dir / "input" / "known-lyrics"
    targets = [section for section in sections if section["type"] == "song"]
    # Each excerpted song of a medley needs the same known-lyric truth source as a full song
    for section in sections:
        targets.extend(section.get("medley_sources") or [])
    for section in targets:
        if section.get("lyrics_path"):
            section["lyrics_status"] = "provided"
            section["translation_status"] = (
                "provided" if section.get("translation_path") else "not_found"
            )
            continue

        query = section.get("lyrics_query", {})
        options = {key: query[key] for key in (
            "title_aliases", "artist_aliases", "allow_short_version",
        ) if key in query}
        result = fetch_one(
            query.get("title", section.get("title") or section.get("id", "")),
            query.get("artist", section.get("artist", "")),
            output_dir,
            cookie_file=cookie_file,
            **options,
        )
        lyrics_file = result.get("file")
        translation_file = result.get("translation_file")
        section.update(
            {
                "lyrics_path": (
                    portable_path(Path(lyrics_file), concert_dir)
                    if lyrics_file
                    else None
                ),
                "lyrics_source": result.get("source"),
                "lyrics_status": result.get("status", "not_found"),
                "translation_path": (
                    section.get("translation_path")
                    or (
                        portable_path(Path(translation_file), concert_dir)
                        if translation_file
                        else None
                    )
                ),
                "translation_source": (
                    section.get("translation_source")
                    or result.get("translation_source")
                ),
                "translation_status": (
                    "provided"
                    if section.get("translation_path")
                    else result.get("translation_status", "not_found")
                ),
                "lyrics_lookup": {
                    "reason": "missing_lyrics_path",
                    "status": result.get("status", "not_found"),
                    "source": result.get("source"),
                    "translation_status": result.get(
                        "translation_status",
                        "not_found",
                    ),
                    "translation_source": result.get("translation_source"),
                    "metadata": result.get("metadata", {}),
                },
            }
        )


def normalize_sections(
    raw_sections: list[dict[str, Any]],
    duration: float,
    context_seconds: float,
    sections_file: Path,
    concert_dir: Path,
) -> list[dict[str, Any]]:
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("演唱会总时长必须是有限正数")
    normalized: list[dict[str, Any]] = []
    counters = dict.fromkeys(SECTION_TYPES, 0)
    for index, raw in enumerate(raw_sections, start=1):
        section_type = str(raw.get("type", "")).lower()
        if section_type not in counters:
            raise ValueError(f"第{index}段type必须是{'、'.join(SECTION_TYPES)}之一")
        counters[section_type] += 1
        section_id = raw.get("id") or f"{section_type}_{counters[section_type]:02d}"
        if not _SECTION_ID.fullmatch(section_id):
            raise ValueError(f"非法分段ID：{section_id}")

        start = float(raw["start"])
        end = float(raw["end"])
        if (
            not math.isfinite(start)
            or not math.isfinite(end)
            or start < 0
            or end <= start
            or end > duration + 0.1
        ):
            raise ValueError(f"{section_id}区间非法：{start}-{end}，总时长{duration}")

        lyrics_path = _resolve_input_path(raw.get("lyrics_path"), sections_file)
        translation_path = _resolve_input_path(
            raw.get("translation_path"),
            sections_file,
        )
        if lyrics_path and not lyrics_path.is_file():
            raise FileNotFoundError(f"{section_id}歌词文件不存在：{lyrics_path}")
        if translation_path and not translation_path.is_file():
            raise FileNotFoundError(
                f"{section_id}中文歌词文件不存在：{translation_path}"
            )
        context_start = max(
            0.0,
            float(raw.get("context_start", start - context_seconds)),
        )
        context_end = min(
            duration,
            float(raw.get("context_end", end + context_seconds)),
        )
        if (
            not math.isfinite(context_start)
            or not math.isfinite(context_end)
            or context_start > start
            or context_end < end
        ):
            raise ValueError(f"{section_id}上下文区间必须完整包含正式区间")
        confidence = float(raw.get("boundary_confidence", 0.5))
        if not math.isfinite(confidence) or confidence < 0 or confidence > 1:
            raise ValueError(f"{section_id}的boundary_confidence必须在0至1之间")
        review_priority = str(raw.get("review_priority", "normal"))
        if review_priority not in {"normal", "high"}:
            raise ValueError(f"{section_id}的review_priority必须是normal或high")

        normalized.append(
            {
                "id": section_id,
                "order": index,
                "type": section_type,
                "title": str(raw.get("title", section_id)),
                "artist": str(raw.get("artist", "")),
                "start": start,
                "end": end,
                "context_start": context_start,
                "context_end": context_end,
                "boundary_source": str(raw.get("boundary_source", "provided")),
                "boundary_confidence": confidence,
                "lyrics_path": (
                    portable_path(lyrics_path, concert_dir) if lyrics_path else None
                ),
                "lyrics_source": raw.get("lyrics_source"),
                "lyrics_status": "provided" if lyrics_path else None,
                "translation_path": (
                    portable_path(translation_path, concert_dir)
                    if translation_path
                    else None
                ),
                "translation_source": raw.get("translation_source"),
                "translation_status": "provided" if translation_path else None,
                "gpu_required": bool(raw.get("gpu_required", True)),
                "review_priority": review_priority,
            }
        )
        # Progress lives only in each section's status.json; a copy here would go stale

        if section_type == "medley":
            normalized[-1]["medley_sources"] = _medley_sources(
                raw.get("medley_sources"), section_id, sections_file, concert_dir)
        elif "medley_sources" in raw:
            raise ValueError(f"{section_id}不是medley，不能配置medley_sources")

        if "source_song_title" in raw:
            if type(raw["source_song_title"]) is not bool:
                raise ValueError("source_song_title必须为布尔值")
            normalized[-1]["source_song_title"] = raw["source_song_title"]

        if "lyrics_query" in raw:
            query = raw["lyrics_query"]
            if not isinstance(query, dict) or set(query) - {
                "title", "artist", "title_aliases", "artist_aliases", "allow_short_version",
            }:
                raise ValueError("lyrics_query包含未知字段或不是对象")
            for key in ("title", "artist"):
                if key in query and (not isinstance(query[key], str) or not query[key].strip()):
                    raise ValueError(f"lyrics_query.{key}必须为非空文本")
            for key in ("title_aliases", "artist_aliases"):
                if key in query and (not isinstance(query[key], list) or any(
                    not isinstance(value, str) or not value.strip() for value in query[key]
                )):
                    raise ValueError(f"lyrics_query.{key}必须为非空文本组成的数组")
            if "allow_short_version" in query and type(query["allow_short_version"]) is not bool:
                raise ValueError("lyrics_query.allow_short_version必须为布尔值")
            normalized[-1]["lyrics_query"] = dict(query)

    ids = [section["id"] for section in normalized]
    if len(ids) != len(set(ids)):
        raise ValueError("分段ID重复")
    for previous, current in zip(normalized, normalized[1:]):
        if current["start"] < previous["end"] - 0.001:
            raise ValueError(
                f"正式区间重叠：{previous['id']}与{current['id']}"
            )
    return normalized


def _medley_sources(
    raw_sources: Any,
    section_id: str,
    sections_file: Path,
    concert_dir: Path,
) -> list[dict[str, Any]]:
    if not isinstance(raw_sources, list) or not raw_sources:
        raise ValueError(f"{section_id}需要medley_sources列出串烧中出现的每首歌")
    sources = []
    for raw in raw_sources:
        if not isinstance(raw, dict) or not str(raw.get("title", "")).strip():
            raise ValueError(f"{section_id}的medley_sources每项需要title")
        source: dict[str, Any] = {"title": str(raw["title"]).strip(),
                                  "artist": str(raw.get("artist", ""))}
        for key in ("lyrics_path", "translation_path"):
            path = _resolve_input_path(raw.get(key), sections_file)
            if path and not path.is_file():
                raise FileNotFoundError(f"{section_id}串烧曲目文件不存在：{path}")
            source[key] = portable_path(path, concert_dir) if path else None
        if isinstance(raw.get("lyrics_query"), dict):
            source["lyrics_query"] = dict(raw["lyrics_query"])
        sources.append(source)
    return sources


def gap_ledger(
    duration: float,
    sections: list[dict[str, Any]],
    declared: Any,
) -> list[dict[str, Any]]:
    """Name every stretch outside the sections now, instead of meeting it at merge time."""
    if declared is None:
        declared = []
    if not isinstance(declared, list):
        raise ValueError("gaps必须为数组")
    for entry in declared:
        try:
            valid = (
                # "undeclared" lets a candidates file be copied in before every gap is named
                entry.get("disposition") in (*GAP_DISPOSITIONS, "undeclared")
                and 0 <= float(entry["start"]) < float(entry["end"])
            )
        except (AttributeError, KeyError, TypeError, ValueError):
            valid = False
        if not valid:
            raise ValueError(
                "gaps每项需要start、end和disposition（" + "、".join(GAP_DISPOSITIONS) + "）"
            )
    ledger = []
    for gap in timeline_gaps(duration, sections):
        match = next(
            (
                entry
                for entry in declared
                if float(entry["start"]) <= gap["start"] + GAP_TOLERANCE_SECONDS
                and float(entry["end"]) >= gap["end"] - GAP_TOLERANCE_SECONDS
            ),
            None,
        )
        ledger.append({
            **gap,
            "disposition": match["disposition"] if match else "undeclared",
            "note": str(match.get("note", "")) if match else "",
        })
    return ledger


def boundary_warnings(sections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Flag the fingerprints of placeholder boundaries; real ones are neither uniform nor round."""
    warnings = []
    unchecked = [section["id"] for section in sections
                 if CANDIDATE_BOUNDARY_MARK in str(section.get("boundary_source", ""))]
    if unchecked:
        # The candidate wording is replaced once a boundary has been checked against the media
        warnings.append({"code": "unverified_candidate_boundaries", "sections": unchecked})
    if len(sections) < 4:
        return warnings
    confidences = {section["boundary_confidence"] for section in sections}
    if len(confidences) == 1:
        warnings.append({"code": "uniform_boundary_confidence",
                         "value": next(iter(confidences))})
    edges = [float(section[key]) for section in sections for key in ("start", "end")]
    whole_share = sum(edge.is_integer() for edge in edges) / len(edges)
    if whole_share >= 0.8:
        warnings.append({"code": "whole_second_boundaries", "share": round(whole_share, 2)})
    return warnings


def create_manifest(
    concert_dir: Path,
    source: Path,
    audio: Path,
    sections_file: Path,
    concert_id: str | None = None,
    duration: float | None = None,
    context_seconds: float = 20.0,
    overwrite: bool = False,
    setlist: Path | None = None,
    netease_cookie_file: Path | None = None,
) -> dict[str, Any]:
    concert_dir = concert_dir.resolve()
    source = source.resolve()
    audio = ensure_audio_path(audio)
    sections_file = sections_file.resolve()
    if not source.is_file():
        raise FileNotFoundError(f"源媒体不存在：{source}")
    if not sections_file.is_file():
        raise FileNotFoundError(f"区间JSON不存在：{sections_file}")
    if setlist and not setlist.resolve().is_file():
        raise FileNotFoundError(f"歌单文件不存在：{setlist.resolve()}")
    if netease_cookie_file and not netease_cookie_file.resolve().is_file():
        raise FileNotFoundError(
            f"网易Cookie文件不存在：{netease_cookie_file.resolve()}"
        )

    output_path = manifest_path(concert_dir)
    if output_path.exists() and not overwrite:
        raise FileExistsError(f"Manifest已存在，使用--overwrite覆盖：{output_path}")

    actual_duration = duration or _duration_from_preflight(concert_dir)
    if not actual_duration:
        raise ValueError("缺少总时长，请先运行预检或传入--duration")

    raw = read_json(sections_file)
    if isinstance(raw, dict) and raw.get("candidate_only"):
        raise ValueError(
            f"{sections_file.name}是suggest_sections生成的候选，尚未核对；逐段对照音画确认边界后"
            "另存为区间文件，去掉candidate_only再建Manifest"
        )
    raw_sections = raw.get("sections") if isinstance(raw, dict) else raw
    if not isinstance(raw_sections, list) or not raw_sections:
        raise ValueError("区间JSON必须是非空数组或包含sections数组")
    sections = normalize_sections(
        raw_sections,
        float(actual_duration),
        context_seconds,
        sections_file,
        concert_dir,
    )
    _resolve_missing_song_lyrics(
        sections,
        concert_dir,
        netease_cookie_file.resolve() if netease_cookie_file else None,
    )

    preflight_path = concert_dir / "run" / "evidence" / "preflight.json"
    preflight = read_json(preflight_path) if preflight_path.is_file() else {}
    safe_concert_id = validate_filename_component(
        concert_id or concert_dir.name,
        "concert_id",
    )
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "tool_version": VERSION,
        "concert_id": safe_concert_id,
        "created_at": utc_now(),
        "source_media": str(source),
        "source_fingerprint": preflight.get("source_fingerprint", file_fingerprint(source)),
        "review_media": portable_path(
            Path(preflight.get("review_media", source)),
            concert_dir,
        ),
        "review_media_kind": preflight.get("review_media_kind", "source"),
        "review_media_fingerprint": preflight.get(
            "review_media_fingerprint",
            file_fingerprint(source),
        ),
        "audio_path": portable_path(audio, concert_dir),
        "setlist_path": (
            portable_path(setlist.resolve(), concert_dir)
            if setlist
            else None
        ),
        "duration_seconds": float(actual_duration),
        "coverage_policy": "full_timeline_asr",
        "sections": sections,
        "timeline_gaps": gap_ledger(
            float(actual_duration),
            sections,
            raw.get("gaps") if isinstance(raw, dict) else None,
        ),
        "index_warnings": boundary_warnings(sections),
    }
    if isinstance(raw, dict) and "presentation" in raw:
        manifest["presentation"] = raw["presentation"]
    from song_progress import progress_bar_config, render_song_progress_ass

    render_song_progress_ass(manifest)  # Validate presentation before persisting
    presentation = manifest.setdefault("presentation", {})
    presentation["progress_bar"] = progress_bar_config(presentation.get("progress_bar", {}))
    write_json(output_path, manifest)
    return manifest


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="建立演唱会分段Manifest")
    parser.add_argument("--concert-dir", required=True, type=Path)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--audio", required=True, type=Path)
    parser.add_argument("--sections", required=True, type=Path)
    parser.add_argument("--concert-id")
    parser.add_argument("--setlist", type=Path)
    parser.add_argument("--netease-cookie-file", type=Path)
    parser.add_argument("--duration", type=float)
    parser.add_argument("--context-seconds", type=float, default=20.0)
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    console_version("index_concert")
    manifest = create_manifest(
        args.concert_dir,
        args.source,
        args.audio,
        args.sections,
        args.concert_id,
        args.duration,
        args.context_seconds,
        args.overwrite,
        args.setlist,
        args.netease_cookie_file,
    )
    print(f"manifest={manifest_path(args.concert_dir)}")
    print(f"sections={len(manifest['sections'])}")
    undeclared = [gap for gap in manifest["timeline_gaps"] if gap["disposition"] == "undeclared"]
    if undeclared:
        print(f"undeclared_gaps={len(undeclared)}，共"
              f"{sum(gap['duration'] for gap in undeclared):.1f}秒；在区间文件gaps中逐段写明内容")
    for warning in manifest["index_warnings"]:
        print(f"warning={warning['code']}：区间边界仍像占位值，需要逐段核实")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
