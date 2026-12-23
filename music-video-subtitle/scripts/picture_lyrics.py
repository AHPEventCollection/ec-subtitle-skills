from __future__ import annotations

import csv
import re
from pathlib import Path

from common import (
    MEDIA_SUFFIXES,
    ensure_workspace,
    find_source_video,
    preview_source,
    probe_media,
    resolve_binary,
    write_text,
)
from lyrics_source import LRC_TAG, lyric_text, read_lyrics_translation
from review_images import contact_sheet
from subtitle_io import (
    Cue,
    format_review_timestamp,
    load_cues,
    parse_review_timestamp,
    render_srt,
)


TIMELINE_FIELDS = ("line", "start", "end", "original", "chinese", "source_note")
VALID_DISPLAY_MODES = ("chinese-only", "bilingual")
ENGLISH_SMART_PUNCT = re.compile(r"(?<=[A-Za-z])[‘’“”]|[‘’“”](?=[A-Za-z])")
BROKEN_CONTRACTION = re.compile(r"\b[A-Za-z]+['’]\s+[A-Za-z]+\b")
MAX_RANGE_FRAMES = 60


def picture_display_mode(mv_dir: Path) -> str:
    mode_path = ensure_workspace(mv_dir) / "review" / "picture-lyrics" / "mode.txt"
    if not mode_path.is_file():
        return "chinese-only"
    mode = mode_path.read_text(encoding="utf-8-sig").strip().lower()
    if mode not in VALID_DISPLAY_MODES:
        raise ValueError(f"画面歌词显示模式非法：{mode}")
    return mode


def picture_margin_v(mv_dir: Path) -> int:
    margin_path = ensure_workspace(mv_dir) / "review" / "picture-lyrics" / "margin-v.txt"
    if not margin_path.is_file():
        return 58
    value = int(margin_path.read_text(encoding="utf-8-sig").strip())
    if not 0 <= value <= 900:
        raise ValueError(f"画面歌词MarginV越界：{value}")
    return value


def _write_timeline(path: Path, rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=TIMELINE_FIELDS, delimiter="\t")
        writer.writeheader()
        writer.writerows(rows)


def read_picture_timeline(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        raise FileNotFoundError(f"缺少画面歌词时间表：{path}")
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        if not reader.fieldnames or not set(TIMELINE_FIELDS[:5]).issubset(
            reader.fieldnames
        ):
            raise ValueError(
                f"画面歌词时间表缺少必需列（line/start/end/original/chinese）：{path}"
            )
        return [
            {
                field: (row.get(field) or "").strip()
                for field in TIMELINE_FIELDS
            }
            for row in reader
            if any((row.get(field) or "").strip() for field in TIMELINE_FIELDS)
        ]


def _load_lyric_pairs(mv_dir: Path) -> list[tuple[str, str]]:
    lyrics_dir = mv_dir / "lyrics"
    table = lyrics_dir / "translation.tsv"
    if table.is_file():
        rows = read_lyrics_translation(table)
        if not rows:
            raise ValueError(f"本地待译表为空：{table}")
        return [(row["original"], row["chinese"]) for row in rows]
    original_path = lyrics_dir / "original.lrc"
    if not original_path.is_file():
        raise FileNotFoundError(
            "缺少lyrics/translation.tsv或lyrics/original.lrc，请先落盘原文歌词"
        )
    originals = lyric_text(original_path.read_text(encoding="utf-8-sig"))
    if not originals:
        raise ValueError(f"歌词原文没有可用正文行：{original_path}")
    chinese_path = lyrics_dir / "chinese.lrc"
    chinese_lines = [""] * len(originals)
    if chinese_path.is_file():
        parsed_chinese = lyric_text(chinese_path.read_text(encoding="utf-8-sig"))
        if len(parsed_chinese) == len(originals):
            chinese_lines = parsed_chinese
    return list(zip(originals, chinese_lines, strict=True))


def _check_english_punctuation(text: str, line: int, label: str) -> None:
    if ENGLISH_SMART_PUNCT.search(text):
        raise ValueError(f"第{line}行{label}含英文全角引号/撇号，须改为半角：{text}")
    if BROKEN_CONTRACTION.search(text):
        raise ValueError(f"第{line}行{label}含英文缩写异常空格，须先修正：{text}")


def prepare_picture_lyrics(
    mv_dir: Path,
    *,
    from_candidate: Path | None = None,
    display_mode: str = "chinese-only",
    overwrite: bool = False,
) -> Path:
    """Create review/picture-lyrics/timeline.tsv without importing NetEase LRC timing."""
    mv_dir = ensure_workspace(mv_dir)
    if display_mode not in VALID_DISPLAY_MODES:
        raise ValueError(f"不支持的画面歌词显示模式：{display_mode}")
    review_dir = mv_dir / "review" / "picture-lyrics"
    timeline_path = review_dir / "timeline.tsv"
    if timeline_path.is_file() and not overwrite:
        raise FileExistsError(
            f"已有画面歌词时间表，拒绝覆盖（如需重建请传入--overwrite）：{timeline_path}"
        )
    pairs = _load_lyric_pairs(mv_dir)
    starts = [""] * len(pairs)
    ends = [""] * len(pairs)
    notes = ["pending-frame-timing"] * len(pairs)
    if from_candidate is not None:
        candidate = from_candidate.resolve()
        if not candidate.is_file():
            raise FileNotFoundError(f"参考候选字幕不存在：{candidate}")
        cues = load_cues(candidate, allow_chinese_only=True)
        if len(cues) != len(pairs):
            raise ValueError(
                f"参考候选事件数（{len(cues)}）与歌词行数（{len(pairs)}）不一致"
            )
        starts = [format_review_timestamp(cue.start) for cue in cues]
        ends = [format_review_timestamp(cue.end) for cue in cues]
        notes = ["coarse-candidate-unverified"] * len(pairs)
    rows = [
        {
            "line": str(index),
            "start": start,
            "end": end,
            "original": original,
            "chinese": chinese,
            "source_note": note,
        }
        for index, (start, end, (original, chinese), note) in enumerate(
            zip(starts, ends, pairs, notes, strict=True), start=1
        )
    ]
    _write_timeline(timeline_path, rows)
    write_text(review_dir / "mode.txt", display_mode + "\n")
    write_text(
        review_dir / "README.md",
        "\n".join(
            [
                "# 画面歌词时间表",
                "",
                f"- 显示模式　{display_mode}",
                "- 填写说明　核对画面内嵌歌词正文、断句及显隐时间，start/end使用MM:SS.mmm格式",
                "- 时间纪律　不得把网易云LRC录音室时间戳直接抄入start/end",
                "- 加密抽帧　运行 picture-lyrics-frames 查看指定区间或各句边界画面",
                "- 生成候选　补齐后运行 picture-lyrics-build，再进入编辑器校对或build-subtitle/finish",
                "",
            ]
        ),
    )
    return timeline_path


def _parse_line_filter(spec: str | None) -> set[int] | None:
    if not spec or not spec.strip():
        return None
    selected: set[int] = set()
    for token in spec.split(","):
        part = token.strip()
        if not part:
            continue
        if "-" in part:
            left, right = part.split("-", 1)
            start_num, end_num = int(left.strip()), int(right.strip())
            if start_num <= 0 or end_num < start_num:
                raise ValueError(f"非法行号区间：{part}")
            selected.update(range(start_num, end_num + 1))
        else:
            number = int(part)
            if number <= 0:
                raise ValueError(f"非法行号：{part}")
            selected.add(number)
    return selected


def sample_picture_lyrics_frames(
    mv_dir: Path,
    *,
    start: str | None = None,
    end: str | None = None,
    step: float = 0.5,
    window: float = 0.5,
    lines: str | None = None,
    ffmpeg_value: str | None = None,
    ffprobe_value: str | None = None,
) -> Path:
    """Extract targeted frames and contact sheets to verify burned-in lyric timing."""
    mv_dir = ensure_workspace(mv_dir)
    source = preview_source(mv_dir)
    ffmpeg = str(resolve_binary("ffmpeg", ffmpeg_value))
    duration = float(probe_media(source, ffprobe_value).duration)
    if duration <= 0:
        raise ValueError("片源时长无效")
    if step < 0.001:
        raise ValueError("抽帧步长不能小于0.001秒")
    if window < 0:
        raise ValueError("边界抽帧窗口不能为负")

    samples: list[tuple[str, float]] = []
    if start is not None or end is not None:
        if start is None or end is None:
            raise ValueError("区间抽帧必须同时提供--start和--end")
        start_s = parse_review_timestamp(start)
        end_s = parse_review_timestamp(end)
        if start_s < 0 or end_s <= start_s or end_s > duration + 0.05:
            raise ValueError("抽帧区间非法或超出片源时长")
        current = start_s
        while current <= min(end_s, duration) + 1e-6:
            samples.append(("range", min(current, max(0.0, duration - 0.01))))
            current += step
            if len(samples) > MAX_RANGE_FRAMES:
                raise ValueError(
                    f"单次区间抽帧超过{MAX_RANGE_FRAMES}张，请缩小时间范围或增大--step"
                )
        folder = (
            mv_dir
            / "review"
            / "picture-lyrics"
            / "frames"
            / f"range-{round(start_s * 1000):06d}-{round(end_s * 1000):06d}"
        )
    else:
        rows = read_picture_timeline(
            mv_dir / "review" / "picture-lyrics" / "timeline.tsv"
        )
        wanted = _parse_line_filter(lines)
        for row in rows:
            line_num = int(row["line"])
            if wanted is not None and line_num not in wanted:
                continue
            if not row["start"] or not row["end"]:
                continue
            start_s = parse_review_timestamp(row["start"])
            end_s = parse_review_timestamp(row["end"])
            for tag, raw_t in (
                (f"L{line_num:02d}-start-pre", start_s - window),
                (f"L{line_num:02d}-start", start_s),
                (f"L{line_num:02d}-start-post", start_s + window),
                (f"L{line_num:02d}-end-pre", end_s - window),
                (f"L{line_num:02d}-end", end_s),
                (f"L{line_num:02d}-end-post", end_s + window),
            ):
                clamped = min(max(0.0, raw_t), max(0.0, duration - 0.01))
                samples.append((tag, clamped))
        if not samples:
            raise ValueError(
                "时间表尚无已填起止时间，请传入--start和--end做区间抽帧，或先填写timeline.tsv"
            )
        folder = mv_dir / "review" / "picture-lyrics" / "frames" / "boundaries"

    folder.mkdir(parents=True, exist_ok=True)
    frame_paths: list[Path] = []
    report_lines = ["# 画面歌词加密抽帧", ""]
    from frame_sampling import sample
    files = [folder/f"frame-{i+1:03d}.jpg" for i in range(len(samples))]
    points = [p for _,p in samples]
    actual = sample(source,ffmpeg,points,files=files)
    for index, ((tag, point),frame) in enumerate(zip(samples,files), start=1):
        if not frame.is_file() or not frame.stat().st_size:
            raise RuntimeError(f"加密抽帧失败：{format_review_timestamp(point)}")
        frame_paths.append(frame)
        report_lines.append(
            f"- {frame.name}　{tag}　{format_review_timestamp(point)}　PTS {actual[index-1]:.6f}"
        )

    sheets: list[Path] = []
    chunk_size = 18
    for sheet_index in range(0, len(frame_paths), chunk_size):
        chunk = frame_paths[sheet_index : sheet_index + chunk_size]
        sheet_name = (
            "contact-sheet.jpg"
            if len(frame_paths) <= chunk_size
            else f"contact-sheet-{sheet_index // chunk_size + 1:02d}.jpg"
        )
        sheet_path = folder / sheet_name
        contact_sheet(chunk, sheet_path, columns=3)
        sheets.append(sheet_path)

    report_lines.extend(
        [
            "",
            "## 总览图",
            "",
            *(f"- {sheet}" for sheet in sheets),
            "",
            "核对画面歌词出现与消失边界后，将准确时间填入review/picture-lyrics/timeline.tsv并运行picture-lyrics-build",
            "",
        ]
    )
    report = folder / "frames-audit.md"
    write_text(report, "\n".join(report_lines))
    return report


def _validated_picture_cues(
    mv_dir: Path,
    rows: list[dict[str, str]],
    mode: str,
) -> tuple[list[Cue], list[str]]:
    if not rows:
        raise ValueError("画面歌词时间表为空")
    duration: float | None = None
    if any(
        path.is_file() and path.suffix.casefold() in MEDIA_SUFFIXES
        for directory in (mv_dir / "source", mv_dir / "review" / "preview")
        if directory.is_dir()
        for path in directory.iterdir()
    ):
        duration = float(probe_media(find_source_video(mv_dir)).duration)

    cues: list[Cue] = []
    long_lines: list[str] = []
    previous_end = -1.0
    for index, row in enumerate(rows, start=1):
        if row["line"] != str(index):
            raise ValueError(f"画面歌词时间表第{index}行行号非法：{row['line']}")
        if not row["start"] or not row["end"]:
            raise ValueError(f"画面歌词时间表第{index}行缺少start或end时间")
        start = parse_review_timestamp(row["start"])
        end = parse_review_timestamp(row["end"])
        note = row["source_note"].strip()
        if not note or note in {"pending-frame-timing","coarse-candidate-unverified"}:
            raise ValueError(f"画面歌词第{index}句还未核定起止依据")
        if note.startswith("fixed-frame:"):
            from frame_sampling import verified_times
            start,end = verified_times(mv_dir,find_source_video(mv_dir),note,start,end)
        if start < 0 or end <= start:
            raise ValueError(f"画面歌词时间表第{index}行时间非法")
        if start < previous_end - 0.001:
            raise ValueError(f"画面歌词时间表第{index}行与上一条重叠")
        if duration is not None and end > duration + 0.05:
            raise ValueError(f"画面歌词时间表第{index}行超出片源时长")
        previous_end = end
        original = row["original"]
        chinese = row["chinese"]
        if not original:
            raise ValueError(f"画面歌词时间表第{index}行缺少原文记录")
        if not chinese:
            raise ValueError(f"画面歌词时间表第{index}行缺少中文译文")
        if LRC_TAG.search(original) or LRC_TAG.search(chinese):
            raise ValueError(f"画面歌词时间表第{index}行正文残留LRC时间标签")
        _check_english_punctuation(original, index, "原文")
        _check_english_punctuation(chinese, index, "中文")
        if end - start > 8.0:
            long_lines.append(
                f"- 第{index}条　{format_review_timestamp(start)}至{format_review_timestamp(end)}"
                f"（{end - start:.2f}秒）　{chinese}"
            )
        cues.append(
            Cue(
                start=start,
                end=end,
                chinese=chinese,
                japanese="" if mode == "chinese-only" else original,
            )
        )
    return cues, long_lines


def build_picture_lyrics_candidate(
    mv_dir: Path,
    *,
    display_mode: str | None = None,
    margin_v: int | None = None,
) -> Path:
    """Validate review/picture-lyrics/timeline.tsv and emit review/alignment/candidates/picture-lyrics.srt."""
    mv_dir = ensure_workspace(mv_dir)
    review_dir = mv_dir / "review" / "picture-lyrics"
    rows = read_picture_timeline(review_dir / "timeline.tsv")
    mode = (display_mode or picture_display_mode(mv_dir)).strip().lower()
    if mode not in VALID_DISPLAY_MODES:
        raise ValueError(f"不支持的画面歌词显示模式：{mode}")
    if margin_v is not None and not 0 <= margin_v <= 900:
        raise ValueError(f"MarginV须在0至900之间：{margin_v}")

    cues, long_lines = _validated_picture_cues(mv_dir, rows, mode)
    write_text(review_dir / "mode.txt", mode + "\n")
    if margin_v is not None:
        write_text(review_dir / "margin-v.txt", f"{margin_v}\n")

    normalized_rows = [
        {
            "line": str(index),
            "start": format_review_timestamp(cue.start),
            "end": format_review_timestamp(cue.end),
            "original": row["original"],
            "chinese": cue.chinese,
            "source_note": row["source_note"] or "picture-lyrics",
        }
        for index, (row, cue) in enumerate(zip(rows, cues, strict=True), start=1)
    ]
    _write_timeline(review_dir / "transcript.tsv", normalized_rows)

    candidate = mv_dir / "review" / "alignment" / "candidates" / "picture-lyrics.srt"
    write_text(candidate, render_srt(cues))
    layout_cues,bars=picture_layout(mv_dir,cues)
    if bars:
        from subtitle_io import render_ass
        write_text(review_dir/"layout-preview.ass",render_ass(layout_cues,mv_dir.name,fixed_bars=bars))
    check_lines = [
        "# 画面歌词候选检查",
        "",
        f"- 事件数　{len(cues)}",
        f"- 叠加模式　{'仅中文（保留画面原词，双语对照留存在review/picture-lyrics/transcript.tsv）' if mode == 'chinese-only' else '中日双语'}",
        "- 时间合法且零重叠　通过",
        "- 原文对照与中文译文齐全　通过",
        "- 英文半角标点与缩写空格检查　通过",
        "- SOFA／Whisper机器时间轴　非必需（以画面歌词为准）",
        "- 画面避让与实际播放听校　必需",
    ]
    if long_lines:
        check_lines.extend(["", "## 超过8秒复核提示", "", *long_lines])
    check_lines.append("")
    write_text(
        mv_dir / "review" / "alignment" / "candidate-check-picture-lyrics.md",
        "\n".join(check_lines),
    )

    if any(
        path.is_file() and path.suffix.casefold() in MEDIA_SUFFIXES
        for directory in (mv_dir / "source", mv_dir / "review" / "preview")
        if directory.is_dir()
        for path in directory.iterdir()
    ):
        from song_candidate import _prepare_candidate_preview

        _prepare_candidate_preview(
            mv_dir, find_source_video(mv_dir), candidate, review_cues=cues
        )
    return candidate


def validate_picture_lyrics_candidate(mv_dir: Path, candidate: Path) -> None:
    mv_dir = ensure_workspace(mv_dir)
    review_dir = mv_dir / "review" / "picture-lyrics"
    mode = picture_display_mode(mv_dir)
    rows = read_picture_timeline(review_dir / "timeline.tsv")
    expected_cues, _ = _validated_picture_cues(mv_dir, rows, mode)
    actual_cues = load_cues(candidate, allow_chinese_only=(mode == "chinese-only"))
    if len(expected_cues) != len(actual_cues):
        raise ValueError("画面歌词候选事件数与timeline.tsv不一致")
    for index, (expected, actual) in enumerate(
        zip(expected_cues, actual_cues, strict=True), start=1
    ):
        if (
            round(expected.start * 1000) != round(actual.start * 1000)
            or round(expected.end * 1000) != round(actual.end * 1000)
            or expected.chinese != actual.chinese
            or expected.japanese != actual.japanese
        ):
            raise ValueError(f"第{index}条画面歌词候选与timeline.tsv不一致")


def picture_layout(mv_dir, cues):
    """Use measured strip geometry only for the matching verified frames."""
    from subtitle_io import Cue
    from structure_timing import read_tsv
    folder=mv_dir/"review/picture-lyrics"
    table=folder/"fixed-layout.tsv"
    if not table.exists():
        return cues,None
    rows=read_picture_timeline(folder/"timeline.tsv")
    bars={}
    for row in read_tsv(table):
        i=int(row["line"])
        if (i in bars or not 1<=i<=len(rows) or not row["source_note"].startswith("fixed-frame:")
                or rows[i-1]["source_note"]!=row["source_note"]):
            raise ValueError("歌词条位置须绑定唯一且已核定的画面行")
        bars[i]=tuple(int(row[k]) for k in ("center_x","top","glyph_height"))
    if not bars or set(bars)!={i for i,r in enumerate(rows,1) if r["source_note"].startswith("fixed-frame:")}:
        raise ValueError("请补齐固定歌词条位置")
    return [Cue(c.start,c.end,c.chinese,"" if i in bars else row["original"])
            for i,(c,row) in enumerate(zip(cues,rows,strict=True),1)],bars
