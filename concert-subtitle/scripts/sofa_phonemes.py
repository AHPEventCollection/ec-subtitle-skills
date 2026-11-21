"""Kana readings to SOFA phonemes for song plans; timing never enters here."""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

PRONOUN_KIMI = re.compile(
    r"(^|[\s、。！？はがをにともへで])君(?=(?:自身|たち|達|ら)?(?:は|が|を|に|の|も|と|へ|で|$))"
)
_ASCII_WORD = re.compile(r"[A-Za-z][A-Za-z']*")
_KANA_ONLY = re.compile(r"^[ぁ-ゖァ-ヶー\s]+$")

KANA = {
    "あ": ("a",),
    "い": ("i",),
    "う": ("u",),
    "え": ("e",),
    "お": ("o",),
    "か": ("k", "a"),
    "き": ("k", "i"),
    "く": ("k", "u"),
    "け": ("k", "e"),
    "こ": ("k", "o"),
    "さ": ("s", "a"),
    "し": ("sh", "i"),
    "す": ("s", "u"),
    "せ": ("s", "e"),
    "そ": ("s", "o"),
    "た": ("t", "a"),
    "ち": ("ch", "i"),
    "つ": ("ts", "u"),
    "て": ("t", "e"),
    "と": ("t", "o"),
    "な": ("n", "a"),
    "に": ("n", "i"),
    "ぬ": ("n", "u"),
    "ね": ("n", "e"),
    "の": ("n", "o"),
    "は": ("h", "a"),
    "ひ": ("h", "i"),
    "ふ": ("f", "u"),
    "へ": ("h", "e"),
    "ほ": ("h", "o"),
    "ま": ("m", "a"),
    "み": ("m", "i"),
    "む": ("m", "u"),
    "め": ("m", "e"),
    "も": ("m", "o"),
    "や": ("y", "a"),
    "ゆ": ("y", "u"),
    "よ": ("y", "o"),
    "ら": ("r", "a"),
    "り": ("r", "i"),
    "る": ("r", "u"),
    "れ": ("r", "e"),
    "ろ": ("r", "o"),
    "わ": ("w", "a"),
    "ゐ": ("i",),
    "ゑ": ("e",),
    "を": ("o",),
    "が": ("g", "a"),
    "ぎ": ("g", "i"),
    "ぐ": ("g", "u"),
    "げ": ("g", "e"),
    "ご": ("g", "o"),
    "ざ": ("z", "a"),
    "じ": ("j", "i"),
    "ず": ("z", "u"),
    "ぜ": ("z", "e"),
    "ぞ": ("z", "o"),
    "だ": ("d", "a"),
    "ぢ": ("j", "i"),
    "づ": ("z", "u"),
    "で": ("d", "e"),
    "ど": ("d", "o"),
    "ば": ("b", "a"),
    "び": ("b", "i"),
    "ぶ": ("b", "u"),
    "べ": ("b", "e"),
    "ぼ": ("b", "o"),
    "ぱ": ("p", "a"),
    "ぴ": ("p", "i"),
    "ぷ": ("p", "u"),
    "ぺ": ("p", "e"),
    "ぽ": ("p", "o"),
    "ゔ": ("v", "u"),
    "ん": ("N",),
    "っ": ("cl",),
    "ぁ": ("a",),
    "ぃ": ("i",),
    "ぅ": ("u",),
    "ぇ": ("e",),
    "ぉ": ("o",),
}

YOON = {
    "きゃ": ("ky", "a"),
    "きゅ": ("ky", "u"),
    "きょ": ("ky", "o"),
    "しゃ": ("sh", "a"),
    "しゅ": ("sh", "u"),
    "しょ": ("sh", "o"),
    "ちゃ": ("ch", "a"),
    "ちゅ": ("ch", "u"),
    "ちょ": ("ch", "o"),
    "にゃ": ("ny", "a"),
    "にゅ": ("ny", "u"),
    "にょ": ("ny", "o"),
    "ひゃ": ("hy", "a"),
    "ひゅ": ("hy", "u"),
    "ひょ": ("hy", "o"),
    "みゃ": ("my", "a"),
    "みゅ": ("my", "u"),
    "みょ": ("my", "o"),
    "りゃ": ("ry", "a"),
    "りゅ": ("ry", "u"),
    "りょ": ("ry", "o"),
    "ぎゃ": ("gy", "a"),
    "ぎゅ": ("gy", "u"),
    "ぎょ": ("gy", "o"),
    "じゃ": ("j", "a"),
    "じゅ": ("j", "u"),
    "じょ": ("j", "o"),
    "びゃ": ("by", "a"),
    "びゅ": ("by", "u"),
    "びょ": ("by", "o"),
    "ぴゃ": ("py", "a"),
    "ぴゅ": ("py", "u"),
    "ぴょ": ("py", "o"),
    "ふぁ": ("f", "a"),
    "ふぃ": ("f", "i"),
    "ふぇ": ("f", "e"),
    "ふぉ": ("f", "o"),
    "てぃ": ("ty", "i"),
    "でぃ": ("dy", "i"),
    "つぁ": ("ts", "a"),
    "つぃ": ("ts", "i"),
    "つぇ": ("ts", "e"),
    "つぉ": ("ts", "o"),
    "うぃ": ("w", "i"),
    "うぇ": ("w", "e"),
    "うぉ": ("w", "o"),
    "ゔぁ": ("v", "a"),
    "ゔぃ": ("v", "i"),
    "ゔぇ": ("v", "e"),
    "ゔぉ": ("v", "o"),
}

def load_readings(path: Path | None) -> dict[str, str]:
    """Read `surface<TAB>reading` (or `surface|reading`) rows; readings must be kana."""
    if path is None:
        return {}
    readings: dict[str, str] = {}
    for number, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t") if "\t" in line else line.split("|")
        if len(parts) < 2 or not parts[0].strip() or not parts[1].strip():
            raise ValueError(f"读音表第{number}行需要“原文<TAB>假名读音”")
        surface, reading = parts[0].strip(), parts[1].strip()
        if not _KANA_ONLY.fullmatch(reading):
            raise ValueError(f"读音表第{number}行的读音必须全部为假名：{reading}")
        readings[surface] = reading
    return readings


def apply_readings(text: str, readings: dict[str, str]) -> str:
    """Longest surface first; ASCII surfaces match whole words without regard to case."""
    source = unicodedata.normalize("NFKC", text).replace("\u2019", "'").replace("\u2018", "'")
    for surface in sorted(readings, key=len, reverse=True):
        key = unicodedata.normalize("NFKC", surface).replace("\u2019", "'")
        if key.isascii():
            pattern = re.compile(r"(?<![A-Za-z'])" + re.escape(key) + r"(?![A-Za-z'])", re.IGNORECASE)
            source = pattern.sub(readings[surface], source)
        else:
            source = source.replace(key, readings[surface])
    return PRONOUN_KIMI.sub(lambda match: match.group(1) + "きみ", source)


def unresolved_words(text: str) -> list[str]:
    return _ASCII_WORD.findall(text)


PARTICLE_SOUND = {"は": "わ", "へ": "え"}
# Kana words whose final は or へ is part of the word, not a particle
_LEXICAL_ENDINGS = ("はは", "へへ", "いろは")
_LEADING_E = ("へと", "への", "へは", "へも")


def particle_reading(orig: str, hira: str, previous_is_word: bool = False) -> str:
    """pykakasi spells the particles は and へ as written; they are sung wa and e.

    Without a morphological analyser the token boundary is the evidence: a lone は/へ token
    is the particle, and so is one closing a longer token (君は, それは, あなたへ, こんにちは).
    Words that really end in は/へ are listed above. A は fused into the next word (花火はきれい)
    cannot be told from a word that starts with は (今はじまる) here, so it goes in the readings table.
    """
    if orig.startswith(_LEADING_E) and orig == hira and previous_is_word:
        # 夢へと, 君への: pykakasi glues the compound particle to what follows
        hira = "え" + hira[1:]
    if not hira or hira[-1] not in PARTICLE_SOUND or orig[-1:] != hira[-1]:
        return hira
    if len(orig) > 1 and orig.endswith(_LEXICAL_ENDINGS):
        return hira
    return hira[:-1] + PARTICLE_SOUND[hira[-1]]


def to_hiragana(text: str) -> str:
    try:
        from pykakasi import kakasi
    except ImportError as error:
        raise RuntimeError("缺少pykakasi，请通过whisper Profile运行音素计划") from error
    tokens = kakasi().convert(text)
    return "".join(
        particle_reading(token["orig"], token["hira"],
                         index > 0 and bool(tokens[index - 1]["orig"].strip()))
        for index, token in enumerate(tokens))


def phones(reading: str) -> list[str]:
    result: list[str] = []
    index = 0
    reading = "".join(
        chr(ord(char) - 0x60) if "ァ" <= char <= "ヶ" else char for char in reading
    )
    while index < len(reading):
        pair = reading[index : index + 2]
        char = reading[index]
        if pair in YOON:
            result.extend(YOON[pair])
            index += 2
            continue
        if char == "ー":
            vowel = next((item for item in reversed(result) if item in {"a", "i", "u", "e", "o"}), None)
            if vowel is None:
                raise ValueError(f"长音符前没有元音：{reading}")
            result.append(vowel)
            index += 1
            continue
        if char in KANA:
            result.extend(KANA[char])
            index += 1
            continue
        if char.isspace() or unicodedata.category(char).startswith(("P", "S")):
            index += 1
            continue
        raise ValueError(f"读音含未支持字符{char!r}：{reading}")
    return result
