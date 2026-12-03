"""Recover Whisper word boundaries after editing Japanese MC text."""
from __future__ import annotations

from array import array
from math import isfinite

from subtitle_core.text_match import normalize_text, phonetic_key

TIMING_QUALITIES = {"aligned", "asr_word", "estimated", "manual"}
ESTIMATED_NOTE = "timing_quality=estimated，字数比例估算，必须复核"


def words_in_range(segments: list[dict], start: float, end: float) -> list[dict]:
    words = []
    for segment in segments:
        for word in segment.get("words") or []:
            first, last = float(word["start"]), float(word["end"])
            if (isfinite(first) and isfinite(last) and start - 0.05 <= first < last <= end + 0.05
                    and normalize_text(word["text"])):
                words.append(word)
    return sorted(words, key=lambda word: (word["start"], word["end"]))


def _lcs_matches(source: str, revised: str) -> list[tuple[int, int]]:
    lengths = [array("I", [0]) * (len(revised) + 1) for _ in range(len(source) + 1)]
    for i in range(len(source) - 1, -1, -1):
        for j in range(len(revised) - 1, -1, -1):
            lengths[i][j] = (lengths[i + 1][j + 1] + 1 if source[i] == revised[j]
                             else max(lengths[i + 1][j], lengths[i][j + 1]))
    pairs = []
    i = j = 0
    while i < len(source) and j < len(revised):
        if source[i] == revised[j]:
            pairs.append((i, j))
            i += 1
            j += 1
        elif lengths[i + 1][j] >= lengths[i][j + 1]:
            i += 1
        else:
            j += 1
    return pairs


def word_boundaries(text: str, words: list[dict]) -> dict[int, tuple[float, float]]:
    """Map normalized character cuts to (previous word end, following word start)."""
    keys = [normalize_text(word["text"]) for word in words]
    source, revised = "".join(keys), normalize_text(text)
    if not source or not revised:
        return {}
    positions = {}
    if source == revised:
        positions.update((index, index) for index in range(len(source) + 1))
    else:
        pairs = _lcs_matches(source, revised)
        covered = len(pairs)
        for (left_i, left_j), (right_i, right_j) in zip(
            [(-1, -1), *pairs], [*pairs, (len(source), len(revised))],
        ):
            first_i, first_j = left_i + 1, left_j + 1
            before, after = source[first_i:right_i], revised[first_j:right_j]
            if not before and not after:
                positions[first_i] = first_j
            elif before and after and phonetic_key(before) == phonetic_key(after):
                covered += min(len(before), len(after))
                positions[first_i] = first_j
                positions[right_i] = right_j
        # A homophone can change the reading of an entire word even when LCS kept
        # its other characters. Compare real reading prefixes at word cuts.
        readings = [phonetic_key(key) for key in keys]
        same_reading = "".join(readings) == phonetic_key(revised)
        if same_reading:
            revised_prefixes = {phonetic_key(revised[:index]): index for index in range(len(revised) + 1)}
            positions[0] = 0
            written, spoken = 0, ""
            for key, reading in zip(keys, readings):
                written += len(key)
                spoken += reading
                if spoken in revised_prefixes:
                    positions[written] = revised_prefixes[spoken]
        elif covered < 0.65 * max(len(source), len(revised)):
            return {}
    boundaries = {}
    offset = 0
    for index in range(len(words) + 1):
        if offset in positions:
            left = float(words[max(0, index - 1)]["end"]) if index else float(words[0]["start"])
            right = (float(words[index]["start"]) if index < len(words) else left)
            if left <= right:
                boundaries[positions[offset]] = (left, right)
        if index < len(keys):
            offset += len(keys[index])
    return boundaries
