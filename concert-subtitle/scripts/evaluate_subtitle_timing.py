from __future__ import annotations

import argparse
from dataclasses import asdict
from pathlib import Path
from statistics import median
from typing import Any

from common import VERSION, write_json, write_text
from subtitle_core import align_events, compute_metrics
from subtitle_core.reference import load_subtitle_events


def offset_diagnostics(hypothesis, reference, alignment, coverage: float) -> dict[str, Any]:
    """Describe observed signed errors; never infer their cause or apply a shift."""
    ref_by_id = {event.index: event for event in reference}
    rows = sorted((ref_by_id[pair.reference_indices[0]].start, pair.start_error, pair.end_error)
                  for pair in alignment.pairs)
    result = {"sign": "machine_minus_reference", "automatic_shift": False,
              "matched_pairs": len(rows), "coverage": coverage, "pattern": "insufficient_evidence"}
    if not rows:
        return result
    start_median, end_median = median(row[1] for row in rows), median(row[2] for row in rows)
    deviations = [abs(row[1] - start_median) for row in rows]
    width = max(1, len(rows) // 3)
    early, late = median(row[1] for row in rows[:width]), median(row[1] for row in rows[-width:])
    span = rows[-1][0] - rows[0][0]
    result.update(start_signed_median=round(start_median, 3), end_signed_median=round(end_median, 3),
                  start_median_absolute_deviation=round(median(deviations), 3),
                  early_start_median=round(early, 3), late_start_median=round(late, 3),
                  late_minus_early=round(late - early, 3), reference_span_seconds=round(span, 3))
    if len(rows) >= 6 and coverage >= 0.6 and span >= 30:
        if abs(late - early) > 0.15:
            result["pattern"] = "changing_offset"
        elif median(deviations) > 0.1 or abs(start_median - end_median) > 0.15:
            result["pattern"] = "local_boundary_variation"
        elif max(abs(start_median), abs(end_median)) > 0.1:
            result["pattern"] = "consistent_offset"
        else:
            result["pattern"] = "within_0.1s_median"
    return result


def build_report(
    *,
    hypothesis_path: Path,
    reference_path: Path,
    hypothesis_line: str,
    reference_line: str,
    sub_frame_rate: float | None,
) -> dict[str, Any]:
    hypothesis = load_subtitle_events(hypothesis_path, hypothesis_line)
    reference = load_subtitle_events(reference_path, reference_line)
    alignment = align_events(hypothesis, reference)
    metrics = compute_metrics(
        alignment,
        hypothesis_events=len(hypothesis),
        reference_events=len(reference),
        sub_frame_rate=sub_frame_rate,
    )
    return {
        "schema": "concert.subtitle-timing-eval.v1",
        "tool_version": VERSION,
        "hypothesis_path": str(hypothesis_path.resolve()),
        "reference_path": str(reference_path.resolve()),
        "hypothesis_line": hypothesis_line,
        "reference_line": reference_line,
        "sub_frame_rate": sub_frame_rate,
        "metrics": asdict(metrics),
        "offset_diagnostics": offset_diagnostics(hypothesis, reference, alignment, metrics.coverage),
        "alignment": {
            "pairs": [asdict(pair) for pair in alignment.pairs],
            "unmatched_hypothesis": list(alignment.unmatched_hypothesis),
            "unmatched_reference": list(alignment.unmatched_reference),
        },
    }


def render_markdown(report: dict[str, Any]) -> str:
    metrics = report["metrics"]
    start = metrics["start"]
    end = metrics["end"]
    return (
        "# Subtitle timing evaluation\n\n"
        f"- Tool version: `{report['tool_version']}`\n"
        f"- Coverage: `{metrics['coverage']:.1%}`\n"
        f"- Matched pairs: `{metrics['matched_pairs']}`\n"
        f"- Split pairs: `{metrics['split_pairs']}`\n"
        f"- Merge pairs: `{metrics['merge_pairs']}`\n"
        f"- Start error median / p90 / max: "
        f"`{start['median']:.3f}s / {start['p90']:.3f}s / "
        f"{start['maximum']:.3f}s`\n"
        f"- End error median / p90 / max: "
        f"`{end['median']:.3f}s / {end['p90']:.3f}s / "
        f"{end['maximum']:.3f}s`\n"
    )


def render_text(report: dict[str, Any]) -> str:
    diagnostic = report["offset_diagnostics"]
    labels = {"insufficient_evidence": "匹配数量、覆盖率或时间跨度不足，保留待核",
              "changing_offset": "前后偏差发生变化，需排查时间轴漂移或分段原点",
              "local_boundary_variation": "局部起止差异较大，需逐段核对边界",
              "consistent_offset": "存在近似一致的偏移，需交叉检查音频与预览原点",
              "within_0.1s_median": "起止偏差中位数均在0.1秒内，仍按实际句子核对"}
    lines = ["字幕时间偏差诊断", f"机器稿 {report['hypothesis_path']}",
             f"人工参照 {report['reference_path']}",
             f"匹配覆盖 {report['metrics']['coverage']:.1%}",
             labels[diagnostic["pattern"]], "差值为机器时间减人工时间，负值表示机器字幕提前"]
    if "start_signed_median" in diagnostic:
        lines.extend([f"起点偏差中位数 {diagnostic['start_signed_median']:+.3f}秒",
                      f"终点偏差中位数 {diagnostic['end_signed_median']:+.3f}秒",
                      f"前后段起点偏差变化 {diagnostic['late_minus_early']:+.3f}秒"])
    lines.append("此报告描述差异，不确定故障原因，不自动平移或覆盖人工字幕")
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Compare machine subtitle timing against a reviewed reference"
    )
    parser.add_argument("--hypothesis", required=True, type=Path)
    parser.add_argument("--reference", required=True, type=Path)
    parser.add_argument("--report-json", required=True, type=Path)
    parser.add_argument("--report-md", type=Path)
    parser.add_argument("--report-txt", type=Path)
    parser.add_argument(
        "--hypothesis-line",
        choices=("all", "first", "last"),
        default="last",
    )
    parser.add_argument(
        "--reference-line",
        choices=("all", "first", "last"),
        default="last",
    )
    parser.add_argument("--sub-frame-rate", type=float)
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    inputs = {args.hypothesis.resolve(), args.reference.resolve()}
    outputs = [path.resolve() for path in (args.report_json, args.report_md, args.report_txt) if path]
    if len(set(outputs)) != len(outputs) or inputs.intersection(outputs):
        raise ValueError("诊断报告不能覆盖字幕输入或互相覆盖")
    report = build_report(
        hypothesis_path=args.hypothesis.resolve(),
        reference_path=args.reference.resolve(),
        hypothesis_line=args.hypothesis_line,
        reference_line=args.reference_line,
        sub_frame_rate=args.sub_frame_rate,
    )
    write_json(args.report_json.resolve(), report)
    if args.report_md:
        write_text(args.report_md.resolve(), render_markdown(report))
    if args.report_txt:
        write_text(args.report_txt.resolve(), render_text(report))
    metrics = report["metrics"]
    print(
        f"coverage={metrics['coverage']:.1%} "
        f"start_p90={metrics['start']['p90']:.3f}s "
        f"end_p90={metrics['end']['p90']:.3f}s"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
