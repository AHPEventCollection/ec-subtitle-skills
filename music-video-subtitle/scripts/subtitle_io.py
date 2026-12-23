from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from common import VERSION
from lyrics_source import is_ascii_chant, is_metadata, parse_lrc


ASS_TAG = re.compile(r"\{[^}]*\}")
SRT_TIME = re.compile(
    r"(?P<start>\d{2}:\d{2}:\d{2}[,.]\d{3})\s*-->\s*"
    r"(?P<end>\d{2}:\d{2}:\d{2}[,.]\d{3})"
)
ASS_TIME = re.compile(r"(?P<h>\d+):(?P<m>\d{2}):(?P<s>\d{2}(?:\.\d+)?)")


@dataclass(frozen=True)
class Cue:
    start: float
    end: float
    chinese: str
    japanese: str


def _srt_seconds(value: str) -> float:
    hours, minutes, seconds = value.replace(",", ".").split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def format_review_timestamp(seconds: float) -> str:
    milliseconds = max(0, round(seconds * 1000))
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    whole_seconds, fraction = divmod(remainder, 1000)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{whole_seconds:02d}.{fraction:03d}"
    return f"{minutes:02d}:{whole_seconds:02d}.{fraction:03d}"


def parse_review_timestamp(value: str) -> float:
    text = value.strip()
    if ":" not in text:
        return float(text)
    parts = text.split(":")
    if len(parts) == 2:
        minutes, seconds = parts
        return int(minutes) * 60 + float(seconds)
    if len(parts) == 3:
        hours, minutes, seconds = parts
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    raise ValueError(f"非法复对时间：{value}")


def _ass_seconds(value: str) -> float:
    match = ASS_TIME.fullmatch(value.strip())
    if not match:
        raise ValueError(f"非法ASS时间：{value}")
    return (
        int(match.group("h")) * 3600
        + int(match.group("m")) * 60
        + float(match.group("s"))
    )


def _clean_line(value: str) -> str:
    return ASS_TAG.sub("", value).strip()


def _is_japanese(value: str) -> bool:
    return any("\u3040" <= character <= "\u30ff" for character in value)


def _bilingual(
    lines: list[str], *, allow_chinese_only: bool = False
) -> tuple[str, str]:
    cleaned = [_clean_line(line) for line in lines if _clean_line(line)]
    if allow_chinese_only and len(cleaned) == 1:
        return cleaned[0], ""
    if len(cleaned) != 2:
        raise ValueError("每条字幕必须恰好包含中文和原文两行")
    first, second = cleaned
    if _is_japanese(first) and not _is_japanese(second):
        return second, first
    return first, second


def parse_srt(path: Path, *, allow_chinese_only: bool = False) -> list[Cue]:
    text = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    cues: list[Cue] = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = block.splitlines()
        time_index = next(
            (
                index
                for index, line in enumerate(lines)
                if SRT_TIME.fullmatch(line.strip())
            ),
            None,
        )
        if time_index is None:
            continue
        match = SRT_TIME.fullmatch(lines[time_index].strip())
        assert match is not None
        body = "\n".join(lines[time_index + 1 :]).replace(r"\N", "\n")
        chinese, japanese = _bilingual(
            body.splitlines(), allow_chinese_only=allow_chinese_only
        )
        cues.append(
            Cue(
                _srt_seconds(match.group("start")),
                _srt_seconds(match.group("end")),
                chinese,
                japanese,
            )
        )
    return validate_cues(cues, allow_chinese_only=allow_chinese_only)


def parse_ass(path: Path, *, allow_chinese_only: bool = False) -> list[Cue]:
    raw_text = path.read_text(encoding="utf-8-sig")
    mixed = "; DisplayMode: mixed" in raw_text.splitlines()
    chinese_only = allow_chinese_only or "; DisplayMode: chinese-only" in raw_text
    cues: list[Cue] = []
    for line in raw_text.splitlines():
        if not line.startswith("Dialogue:"):
            continue
        fields = line.split(",", 9)
        if len(fields) != 10:
            raise ValueError("ASS Dialogue字段不足")
        body = fields[9].replace(r"\N", "\n").replace(r"\n", "\n")
        chinese, japanese = _bilingual(
            body.splitlines(), allow_chinese_only=chinese_only or (mixed and fields[3] == "FixedTranslation")
        )
        cues.append(
            Cue(
                _ass_seconds(fields[1]),
                _ass_seconds(fields[2]),
                chinese,
                japanese,
            )
        )
    return validate_cues(cues, allow_chinese_only=chinese_only or mixed, mixed=mixed)


def load_cues(path: Path, *, allow_chinese_only: bool = False) -> list[Cue]:
    suffix = path.suffix.lower()
    if suffix == ".srt":
        return parse_srt(path, allow_chinese_only=allow_chinese_only)
    if suffix in {".ass", ".ssa"}:
        return parse_ass(path, allow_chinese_only=allow_chinese_only)
    raise ValueError("审定字幕只支持SRT、ASS或SSA")


def validate_cues(
    cues: list[Cue], *, allow_chinese_only: bool = False, mixed: bool = False
) -> list[Cue]:
    if not cues:
        raise ValueError("审定字幕没有可用事件")
    has_japanese = any(bool(cue.japanese) for cue in cues)
    previous_end = -1.0
    for index, cue in enumerate(cues, start=1):
        if cue.start < 0 or cue.end <= cue.start:
            raise ValueError(f"第{index}条字幕时间非法")
        if cue.start < previous_end - 0.001:
            raise ValueError(f"第{index}条字幕与上一条重叠")
        if not cue.chinese:
            raise ValueError(f"第{index}条字幕缺少译文")
        if not cue.japanese:
            if not allow_chinese_only:
                raise ValueError(f"第{index}条字幕缺少译文")
            if has_japanese and not mixed:
                raise ValueError(f"第{index}条字幕混用双语与单语格式")
        previous_end = cue.end
    return cues


def _nearest_line(
    timestamp: int,
    lines: list[tuple[int, str]],
    tolerance_ms: int = 350,
) -> str | None:
    candidates = [
        (abs(item_timestamp - timestamp), text)
        for item_timestamp, text in lines
        if abs(item_timestamp - timestamp) <= tolerance_ms
    ]
    return min(candidates, default=(0, None), key=lambda item: item[0])[1]


def merge_lrc(
    original_path: Path,
    chinese_path: Path,
    duration: float,
) -> list[Cue]:
    originals = [
        line
        for line in parse_lrc(original_path.read_text(encoding="utf-8-sig"))
        if not is_metadata(line.text)
    ]
    chinese = [
        (line.timestamp, line.text)
        for line in parse_lrc(chinese_path.read_text(encoding="utf-8-sig"))
        if not is_metadata(line.text)
    ]
    if not originals:
        raise ValueError("网易云原文LRC没有可用歌词")
    cues: list[Cue] = []
    missing: list[str] = []
    for index, line in enumerate(originals):
        translated = _nearest_line(line.timestamp, chinese)
        if translated is None and is_ascii_chant(line.text):
            translated = line.text
        if translated is None:
            minutes, remainder = divmod(line.timestamp, 60000)
            missing.append(f"{minutes:02d}:{remainder / 1000:05.2f}")
            continue
        start = line.timestamp / 1000
        if index + 1 < len(originals):
            next_start = originals[index + 1].timestamp / 1000
            end = max(start + 0.05, next_start - 0.05)
        else:
            end = min(duration, start + 6.0)
        cues.append(Cue(start, end, translated, line.text))
    if missing:
        raise ValueError("中文歌词缺少这些时间点：" + "、".join(missing))
    return validate_cues(cues)


def _srt_time(seconds: float) -> str:
    milliseconds = max(0, round(seconds * 1000))
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    whole_seconds, fraction = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{whole_seconds:02d},{fraction:03d}"


def render_srt(cues: list[Cue]) -> str:
    blocks = []
    for index, cue in enumerate(cues, start=1):
        lines = [
            str(index),
            f"{_srt_time(cue.start)} --> {_srt_time(cue.end)}",
            cue.chinese,
        ]
        if cue.japanese:
            lines.append(cue.japanese)
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + "\n"


def _ass_time(seconds: float) -> str:
    centiseconds = int(round(seconds * 100))
    hours, remainder = divmod(centiseconds, 360000)
    minutes, remainder = divmod(remainder, 6000)
    whole_seconds, fraction = divmod(remainder, 100)
    return f"{hours}:{minutes:02d}:{whole_seconds:02d}.{fraction:02d}"


def _escape(value: str) -> str:
    return value.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}")


def display_units(value: str) -> float:
    return sum(
        1.0 if unicodedata.east_asian_width(character) in {"W", "F", "A"} else 0.55
        for character in value
    )


def horizontal_scale(value: str, safe_units: float) -> int:
    units = display_units(value)
    if units <= safe_units:
        return 100
    required = int(safe_units / units * 100)
    if required < 55:
        raise ValueError(f"字幕过宽，即使压缩到55%仍不可读：{value}")
    return min(100, required)


def render_ass(
    cues: list[Cue],
    title: str,
    *,
    play_res_x: int = 1920,
    play_res_y: int = 1080,
    margin_v: int = 58,
    fixed_bars: dict[int, tuple[int, int, int]] | None = None,
) -> str:
    chinese_only = bool(cues) and all(not cue.japanese for cue in cues)
    mode_comment = "\n; DisplayMode: chinese-only" if chinese_only else ""
    style_line = (
        f"Style: ChineseOnly,Microsoft YaHei,80,&H007AD7FF,&H0000FFFF,&H00101010,&H80000000,0,0,0,0,100,100,0,0,1,3,1,2,80,80,{margin_v},1"
        if chinese_only
        else f"Style: Bilingual,Microsoft YaHei,57,&H00FFFFFF,&H0000FFFF,&H00101010,&H80000000,0,0,0,0,100,100,0,0,1,3,1,2,80,80,{margin_v},1"
    )
    style_name = "ChineseOnly" if chinese_only else "Bilingual"
    if fixed_bars:
        # 1-based cue index -> centre x, top of native strip, glyph height in PlayRes units.
        if set(fixed_bars) != {i for i,c in enumerate(cues, 1) if not c.japanese}:
            raise ValueError("固定歌词条与单语句必须逐条对应")
        mode_comment = "\n; DisplayMode: mixed"
        style_line += "\nStyle: FixedTranslation,Microsoft YaHei,52,&H007AD7FF,&H0000FFFF,&H00101010,&H80000000,0,0,0,0,100,100,0,0,1,2,0,2,0,0,0,1"
    header = f"""[Script Info]
; Generated by music-video-subtitle v{VERSION}{mode_comment}
Title: {title}
ScriptType: v4.00+
PlayResX: {play_res_x}
PlayResY: {play_res_y}
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{style_line}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events: list[str] = []
    for cue in cues:
        chinese = _escape(cue.chinese)
        chinese_scale = horizontal_scale(cue.chinese, 38)
        style_name = "ChineseOnly" if chinese_only else "Bilingual"
        if fixed_bars and len(events)+1 in fixed_bars:
            x, top, height = fixed_bars[len(events)+1]
            size = min(72, max(44, round(height*1.4)))
            y = top - max(6, round(height*.18))
            if not 0 < x < play_res_x or not size < y < play_res_y or height <= 0:
                raise ValueError("固定歌词条位置或字号无效")
            style_name = "FixedTranslation"
            text = rf"{{\an2\pos({x},{y})\fs{size}\fscx{chinese_scale}}}{chinese}"
        elif chinese_only:
            text = f"{{\\fnMicrosoft YaHei\\fs80\\fscx{chinese_scale}\\c&H007AD7FF&}}{chinese}"
        else:
            japanese = _escape(cue.japanese)
            japanese_scale = horizontal_scale(cue.japanese, 56)
            text = (
                f"{{\\fnMicrosoft YaHei\\fs80\\fscx{chinese_scale}\\c&H007AD7FF&}}{chinese}"
                r"\N"
                f"{{\\fnYu Gothic\\fs57\\fscx{japanese_scale}\\c&H00FFFFFF&}}{japanese}"
            )
        events.append(
            f"Dialogue: 0,{_ass_time(cue.start)},{_ass_time(cue.end)},"
            f"{style_name},,0,0,0,,{text}"
        )
    return header + "\n".join(events) + "\n"
