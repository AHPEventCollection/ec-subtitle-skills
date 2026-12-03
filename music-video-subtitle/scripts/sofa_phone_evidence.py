"""Read-only SOFA phone evidence and separated-vocal silence diagnostics."""
from __future__ import annotations

import sys
import wave
from array import array
from math import sqrt
from pathlib import Path

HTK_TICKS_PER_SECOND = 10_000_000
SILENCE_LABELS = {"AP", "SP"}
SILENCE_RMS = 10 ** (-45 / 20)
MIN_SILENCE_SECONDS = 1.5
EDGE_OVERLAP_SECONDS = 0.8


def read_htk(path: Path, max_end: float | None = None) -> tuple[list[tuple[int, int, str]], dict]:
    phones = []
    silence_counts = dict.fromkeys(sorted(SILENCE_LABELS), 0)
    previous = 0
    for number, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), start=1):
        if not raw.strip():
            continue
        try:
            first, last, label = raw.split()
            start, end = int(first), int(last)
        except ValueError as error:
            raise ValueError(f"SOFA HTK第{number}行格式非法") from error
        if not previous <= start < end or (max_end is not None and end / HTK_TICKS_PER_SECOND > max_end):
            raise ValueError(f"SOFA HTK第{number}行含非正时长、重叠或越界音素")
        previous = end
        if label in SILENCE_LABELS:
            silence_counts[label] += 1
        else:
            phones.append((start, end, label))
    return phones, silence_counts


def line_phone_record(line_id: str, text: str, group: list[tuple[int, int, str]], display_time) -> dict:
    if not group:
        raise ValueError(f"SOFA歌词{line_id}缺少正文音素")
    phones = [{"phone": label, "htk_start": start, "htk_end": end,
               "start": display_time(start / HTK_TICKS_PER_SECOND),
               "end": display_time(end / HTK_TICKS_PER_SECOND)}
              for start, end, label in group]
    return {"id": line_id, "source_text": text, "start": phones[0]["start"],
            "end": phones[-1]["end"], "phones": phones}


def split_phone_line(line: dict, phone_cuts: list[int], char_cuts: list[int] | None = None) -> list[dict]:
    """Split at known phone offsets. Supply matching character offsets when splitting text."""
    phones, text = line["phones"], line["source_text"]
    phone_edges = [0, *phone_cuts, len(phones)]
    if any(type(edge) is not int for edge in phone_edges) or any(
        a >= b for a, b in zip(phone_edges, phone_edges[1:])
    ):
        raise ValueError("音素切点必须递增且位于句内")
    text_edges = [0, *(char_cuts or []), len(text)]
    if char_cuts is not None and (len(text_edges) != len(phone_edges)
            or any(type(edge) is not int for edge in text_edges)
            or any(a >= b for a, b in zip(text_edges, text_edges[1:]))):
        raise ValueError("字符切点必须与音素切点逐一对应且递增")
    parts = []
    for index, (a, b) in enumerate(zip(phone_edges, phone_edges[1:])):
        group = [dict(phone) for phone in phones[a:b]]
        start, end = group[0]["start"], group[-1]["end"]
        if start >= end or (parts and start < parts[-1]["end"]):
            raise ValueError("该音素切点在字幕毫秒精度下无法形成正时长、零重叠的子句")
        part = {"start": start, "end": end, "phones": group}
        if char_cuts is not None:
            part["source_text"] = text[text_edges[index]:text_edges[index + 1]]
        parts.append(part)
    return parts


def _rms(data: bytes, width: int) -> float:
    if width in {2, 4}:
        samples = array({2: "h", 4: "i"}[width], data)
        if sys.byteorder != "little":
            samples.byteswap()
    elif width == 1:
        samples = [sample - 128 for sample in data]
    else:
        samples = [int.from_bytes(data[i:i + 3], "little", signed=True) for i in range(0, len(data), 3)]
    return sqrt(sum(sample * sample for sample in samples) / len(samples)) / (1 << (8 * width - 1))


def vocal_silences(vocals: Path) -> list[tuple[float, float]]:
    """Scan all PCM channels together, without downmix cancellation or reading the entire WAV."""
    if vocals.name != "vocals.wav":
        raise ValueError("静音诊断只接受分离后的vocals.wav")
    silences = []
    with wave.open(str(vocals), "rb") as audio:
        rate, width, channels = audio.getframerate(), audio.getsampwidth(), audio.getnchannels()
        block = max(1, round(rate * 0.02))
        size = width * channels
        cursor = 0
        quiet_start = None
        while data := audio.readframes(block):
            if len(data) % size:
                raise ValueError("vocals.wav含不完整的PCM采样帧")
            if _rms(data, width) <= SILENCE_RMS:
                if quiet_start is None:
                    quiet_start = cursor
            elif quiet_start is not None:
                if cursor - quiet_start >= MIN_SILENCE_SECONDS * rate:
                    silences.append((quiet_start / rate, cursor / rate))
                quiet_start = None
            cursor += len(data) // size
        if cursor != audio.getnframes() or not cursor:
            raise ValueError("vocals.wav截断或为空")
        if quiet_start is not None and cursor - quiet_start >= MIN_SILENCE_SECONDS * rate:
            silences.append((quiet_start / rate, cursor / rate))
    return silences


def diagnose_silence(vocals: Path, lines: list[dict]) -> tuple[dict, list[dict]]:
    try:
        silences = vocal_silences(vocals)
    except (OSError, EOFError, ValueError, wave.Error) as error:
        return {"status": "unavailable", "reason": str(error)}, []
    anomalies = []
    for line in lines:
        start, end = line["start"], line["end"]
        for first, last in silences:
            overlap = round(min(end, last) - max(start, first), 6)
            if overlap <= 0:
                continue
            kinds = []
            if overlap > EDGE_OVERLAP_SECONDS:
                if first <= start < last:
                    kinds.append("start_in_silence")
                if first < end <= last:
                    kinds.append("end_in_silence")
                if start < first and end > last:
                    kinds.append("internal_silence")
            if kinds:
                anomalies.append({"id": line["id"], "start": start, "end": end,
                                  "silence_start": first, "silence_end": last,
                                  "overlap_seconds": overlap, "kinds": kinds})
    return {"status": "checked", "long_silence_count": len(silences)}, anomalies
