"""Cold-read the delivered TXT copies against verified credits; never edit user text."""
import argparse
from pathlib import Path
import re

from common import read_json
from production_stats import duration_text


def credits(model, version, lyrics, video, stats):
    if not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", version):
        raise ValueError("需要本次制作的实际技能版本")
    fields = ["使用模型" + model]
    number = stats.get("tokens", {}).get("total_tokens")
    if stats.get("coverage", {}).get("tokens") == "complete" and number is not None:
        unit, scale = ("亿", 10**8) if number >= 10**8 else (("万", 10000) if number >= 10000 else ("", 1))
        value = f"{number / scale:.2f}".rstrip("0").rstrip(".")
        fields.append("Token用量" + value + unit)
    if stats.get("complete") and stats.get("observed_union_seconds") is not None:
        fields.append("制作耗时" + ("约" if stats.get("estimated") else "") +
                      duration_text(stats["observed_union_seconds"]))
    fields.append("使用技能concert-subtitle v" + ".".join(version.split(".")[:2]))
    if any(word in lyrics for word in ("翻译模型", "模型翻译")):
        raise ValueError("公开歌词来源只填写真实渠道或官方自带中字，自行翻译时省略--lyrics")
    source = ("官方自带中字" if lyrics == "官方自带中字" else
              "中文歌词来源于" + ("云音乐" if lyrics == "网易云音乐" else lyrics)) if lyrics else ""
    return [line for line in ("，".join(fields), source, "视频来源" + video) if line]


def check(path, expected):
    lines = [s.strip() for s in path.read_text(encoding="utf-8-sig").splitlines()]
    headers = [i for i, s in enumerate(lines) if s in {"【正文】", "【简介】"}]
    if headers:
        start = headers[0] + 1
        end = next((i for i in range(start, len(lines)) if lines[i].startswith("【")), len(lines))
        lines = lines[start:end]
    relevant = [i for i, s in enumerate(lines) if any(key in s for key in
                ("使用模型", "Token用量", "制作耗时", "使用技能concert-subtitle", "中文歌词来源", "官方自带中字", "视频来源"))]
    return (len(relevant) == len(expected) and relevant == list(range(relevant[0], relevant[0]+len(expected)))
            and [lines[i] for i in relevant] == expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("model", "version", "video", "stats"):
        parser.add_argument("--" + arg, required=True)
    parser.add_argument("--lyrics", default="", help="真实中文歌词渠道或官方自带中字；自行翻译时省略")
    parser.add_argument("copies", type=Path, nargs="+")
    args = parser.parse_args()
    expected = credits(args.model, args.version, args.lyrics, args.video, read_json(Path(args.stats)))
    print("\n".join(expected))
    bad = [str(path) for path in args.copies if not check(path, expected)]
    if bad:
        parser.exit(1, "署名或来源与本场记录不符：" + "、".join(bad))


if __name__ == "__main__":
    main()
