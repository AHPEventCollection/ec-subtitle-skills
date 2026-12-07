from __future__ import annotations

from pathlib import Path

from common import ensure_workspace, write_text


SOURCE_FILE = "chinese-source.txt"
NETEASE_CREDIT = "中文歌词来源：网易云音乐"
OFFICIAL_CREDIT = "中文歌词来源：官方YouTube中文字幕"
MODEL_PREFIX = "中文歌词来源：翻译模型（"
HYBRID_PREFIX = "中文歌词来源：网易云音乐、翻译模型（"
CHANNEL_PREFIX = "中文歌词来源于"


def public_chinese_source(credit: str) -> str:
    """Render a channel credit without exposing internal translation provenance."""
    if credit == OFFICIAL_CREDIT:
        return "官方自带中字"
    if credit == NETEASE_CREDIT or credit.startswith(HYBRID_PREFIX):
        return CHANNEL_PREFIX + "云音乐"
    if credit.startswith(MODEL_PREFIX):
        return ""
    if credit.startswith(CHANNEL_PREFIX):
        return credit
    raise ValueError("未识别的中文歌词来源记录")


def matches_public_source(credit: str, body: str) -> bool:
    lines = [line.strip() for line in body.splitlines()]
    if any("中文歌词来源" in line and
           ("翻译模型" in line or "模型翻译" in line) for line in lines):
        return False
    public = public_chinese_source(credit)
    if not public:
        return not any("中文歌词来源" in line or "官方自带中字" in line
                       for line in lines)
    # Existing channel/official copy remains readable; new copy uses the public form.
    accepted = {public}
    if credit == OFFICIAL_CREDIT:
        accepted.update({OFFICIAL_CREDIT, "油管自带官中字幕"})
    elif credit == NETEASE_CREDIT or credit.startswith(HYBRID_PREFIX):
        accepted.add(NETEASE_CREDIT)
    return any(line in accepted for line in lines)


def record_chinese_source(
    mv_dir: Path,
    kind: str,
    model: str | None = None,
    channel: str | None = None,
) -> Path:
    mv_dir = ensure_workspace(mv_dir)
    if kind == "channel":
        name = (channel or "").strip()
        if not name or any(char in name for char in "\r\n") or model:
            raise ValueError("渠道来源须填写单行真实渠道名，不填写翻译模型")
        if any(word in name for word in ("模型", "官方自带中字")):
            raise ValueError("渠道来源只能填写真实外部渠道")
        credit = CHANNEL_PREFIX + ("云音乐" if name == "网易云音乐" else name)
    elif kind == "official":
        if model:
            raise ValueError("官方中文字幕来源不应填写翻译模型")
        credit = OFFICIAL_CREDIT
    elif kind == "netease":
        if model:
            raise ValueError("网易云音乐来源不应填写翻译模型")
        credit = NETEASE_CREDIT
    elif kind == "translation-model":
        model_name = (model or "").strip()
        if not model_name or "\n" in model_name or "\r" in model_name:
            raise ValueError("翻译模型来源必须填写该次实际使用的模型名")
        credit = f"{MODEL_PREFIX}{model_name}）"
    elif kind == "hybrid":
        model_name = (model or "").strip()
        if not model_name or "\n" in model_name or "\r" in model_name:
            raise ValueError("混合来源必须填写该次实际使用的翻译模型名")
        credit = f"{HYBRID_PREFIX}{model_name}）"
    else:
        raise ValueError("中文歌词来源只能是official、netease、channel、translation-model或hybrid")
    path = mv_dir / "subtitle" / SOURCE_FILE
    write_text(path, credit + "\n")
    return path


def read_chinese_source(mv_dir: Path) -> str:
    path = ensure_workspace(mv_dir) / "subtitle" / SOURCE_FILE
    if not path.is_file():
        raise FileNotFoundError(
            "缺少中文歌词来源，请先运行chinese-source或在官方字幕翻译时填写--translation-model"
        )
    credit = path.read_text(encoding="utf-8-sig").strip()
    if credit in {NETEASE_CREDIT, OFFICIAL_CREDIT}:
        return credit
    if credit.startswith(CHANNEL_PREFIX) and credit[len(CHANNEL_PREFIX):].strip():
        return credit
    if credit.startswith(MODEL_PREFIX) and credit.endswith("）"):
        model = credit[len(MODEL_PREFIX) : -1].strip()
        if model:
            return credit
    if credit.startswith(HYBRID_PREFIX) and credit.endswith("）"):
        model = credit[len(HYBRID_PREFIX) : -1].strip()
        if model:
            return credit
    raise ValueError(f"中文歌词来源格式非法：{path}")
