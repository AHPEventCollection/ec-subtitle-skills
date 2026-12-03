"""Union active work intervals; estimate human work from verified content saves.

This is a bounded, on-demand reader/calculator, not a filesystem watcher.
Input provenance and task scope are selected by the caller, never inferred from
an entire account or from archive file creation times.
"""
from __future__ import annotations

import argparse
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from common import VERSION, read_json, write_json, write_text

HUMAN_GAP_SECONDS = 15 * 60


def timestamp(value: str) -> float:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("计时记录必须包含时区")
    return parsed.timestamp()


def iso(value: float) -> str:
    return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="milliseconds")


def union_intervals(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    merged: list[tuple[float, float]] = []
    for start, end in sorted(intervals):
        if not math.isfinite(start) or not math.isfinite(end) or end < start:
            raise ValueError("计时区间必须为有限、正向时间")
        if end == start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def seconds(intervals: list[tuple[float, float]]) -> float:
    return sum(end - start for start, end in union_intervals(intervals))


def read_intervals(rows: list[dict[str, Any]]) -> list[tuple[float, float]]:
    intervals = []
    for row in rows:
        if not row.get("source"):
            raise ValueError("执行区间缺少来源")
        intervals.append((timestamp(row["start"]), timestamp(row["end"])))
    return union_intervals(intervals)


def human_intervals(rows: list[dict[str, Any]]) -> tuple[list[tuple[float, float]], int]:
    intervals: list[tuple[float, float]] = []
    last_hash: dict[str, str] = {}
    previous: float | None = None
    count = 0
    for row in sorted(rows, key=lambda item: timestamp(item["at"])):
        if row.get("origin") != "human_edit":
            continue
        document = row.get("document_id")
        digest = row.get("sha256", "")
        if not document or not row.get("source") or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
            raise ValueError("人工保存记录需要稳定document_id、内容SHA256及来源")
        digest = digest.lower()
        if digest == last_hash.get(document, str(row.get("previous_sha256", "")).lower()):
            continue
        last_hash[document] = digest
        end = timestamp(row["at"])
        start = max(previous, end - HUMAN_GAP_SECONDS) if previous is not None else end - HUMAN_GAP_SECONDS
        if row.get("started_at"):
            explicit = timestamp(row["started_at"])
            if explicit > end:
                raise ValueError("人工开始时间晚于保存时间")
            # A real start may replace the first capped estimate, but cannot
            # retroactively join an already measured gap from another session.
            start = max(previous, explicit) if previous is not None else explicit
        if row.get("available_at"):
            available = timestamp(row["available_at"])
            if available > end:
                raise ValueError("人工保存时间早于本轮材料可用时间")
            start = max(start, available)
        intervals.append((start, end))
        previous = end
        count += 1
    return union_intervals(intervals), count


def token_usage(rows: list[dict[str, Any]]) -> dict[str, Any]:
    unique: dict[tuple[str, str], tuple[int, int]] = {}
    for row in rows:
        request_id = row.get("response_id") or row.get("request_id")
        if not request_id or not row.get("source"):
            raise ValueError("Token记录需要唯一调用ID及来源")
        usage = row.get("usage", row)
        values = (usage.get("input_tokens"), usage.get("output_tokens"))
        if any(type(value) is not int or value < 0 for value in values):
            raise ValueError("Token输入和输出必须有实测非负整数，缺失值不能补0")
        key = (str(row.get("provider", "")), str(request_id))
        if key in unique and unique[key] != values:
            raise ValueError(f"同一调用的最终Token记录冲突：{request_id}")
        unique[key] = values
    return {
        "calls": len(unique),
        "input_tokens": sum(value[0] for value in unique.values()) if unique else None,
        "output_tokens": sum(value[1] for value in unique.values()) if unique else None,
        "total_tokens": sum(sum(value) for value in unique.values()) if unique else None,
    }


def rollout_records(path: Path, start: str, end: str) -> dict[str, Any]:
    """Read only the explicitly selected rollout and bounded production window."""
    lower, upper = timestamp(start), timestamp(end)
    if upper <= lower:
        raise ValueError("统计截止必须晚于开始")
    pending: dict[str, float] = {}
    intervals, usage, gaps = [], [], []
    with path.open(encoding="utf-8-sig") as handle:
        for number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            at = timestamp(row["timestamp"])
            payload = row.get("payload", {})
            source = f"{path.resolve()}:{number}"
            if row.get("type") == "event_msg":
                kind = payload.get("type")
                turn = payload.get("turn_id")
                if kind == "task_started":
                    pending[turn] = at
                elif kind in {"task_complete", "turn_aborted"}:
                    if turn is None and len(pending) == 1:
                        turn = next(iter(pending))
                    begun = pending.pop(turn, None)
                    if begun is not None and min(at, upper) > max(begun, lower):
                        intervals.append({"start": iso(max(begun, lower)), "end": iso(min(at, upper)),
                                          "source": source, "turn_id": turn})
                    elif begun is None and lower <= at <= upper:
                        gaps.append(f"缺少回合起点 {source}")
            elif row.get("type") == "token_usage_record" and lower <= at <= upper:
                usage.append({"response_id": payload.get("response_id"), "usage": payload.get("usage", {}),
                              "source": source})
    for turn, begun in pending.items():
        if begun < upper:
            gaps.append(f"缺少回合终点 {path.name} {turn}")
    return {"agent_intervals": intervals, "usage": usage, "gaps": gaps}


def antigravity_records(path: Path, conversation_id: str, start: str, end: str,
                        input_mode: str) -> dict[str, Any]:
    """Read one selected Antigravity transcript without guessing step durations."""
    lower, upper = timestamp(start), timestamp(end)
    if upper <= lower or not conversation_id or input_mode not in {"uncached", "total"}:
        raise ValueError("反重力记录需要会话ID、正向时间窗和明确的缓存输入口径")
    intervals, usage, gaps = [], [], []
    incomplete = set()
    found = False
    with path.open(encoding="utf-8-sig") as handle:
        for number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("type") not in {"USER_INPUT", "PLANNER_RESPONSE", "TOOL_RESPONSE"}:
                continue
            found = True
            source = f"{path.resolve()}:{number}"
            at = row.get("created_at")
            if not at:
                gaps.append(f"反重力步骤缺少时间，无法判断统计范围 {source}")
                incomplete.update(("agent", "tokens"))
                continue
            in_scope = lower <= timestamp(at) < upper
            if row.get("started_at") and row.get("finished_at"):
                begun, ended = timestamp(row["started_at"]), timestamp(row["finished_at"])
                if ended < begun:
                    raise ValueError(f"反重力步骤结束早于开始 {source}")
                a, b = max(lower, begun), min(upper, ended)
                if b > a:
                    intervals.append({"start": iso(a), "end": iso(b), "source": source})
            elif in_scope and row["type"] != "USER_INPUT":
                incomplete.add("agent")
            if row["type"] != "PLANNER_RESPONSE" or not in_scope:
                continue
            request = row.get("response_id") or row.get("request_id")
            if not request and type(row.get("step_index")) is int:
                request = f"{conversation_id}:step:{row['step_index']}"
            incoming, outgoing, cached = (row.get(key) for key in
                                           ("input_tokens", "output_tokens", "cache_read_tokens"))
            needed = (incoming, outgoing, cached) if input_mode == "uncached" else (incoming, outgoing)
            if not request or any(type(value) is not int or value < 0 for value in needed):
                gaps.append(f"反重力调用缺少完整Token或稳定ID {source}")
                incomplete.add("tokens")
                continue
            if input_mode == "total" and cached is not None and (type(cached) is not int
                                                               or cached < 0 or cached > incoming):
                raise ValueError(f"缓存输入与total口径矛盾 {source}")
            usage.append({"provider": "antigravity", "response_id": f"{conversation_id}:{request}",
                          "model": row.get("model"), "source": source,
                          "usage": {"input_tokens": incoming + (cached if input_mode == "uncached" else 0),
                                    "output_tokens": outgoing}})
    if not found:
        raise ValueError("未找到反重力transcript步骤，请使用指定会话的原始JSONL日志")
    if "agent" in incomplete:
        gaps.append("反重力日志只有步骤创建时间，缺少执行起止；未将相邻步骤或用户等待推算为工作时间")
    return {"agent_intervals": intervals, "usage": usage, "gaps": gaps,
            "incomplete": sorted(incomplete)}


def execution_record(path: Path, kind: str, start: str, end: str) -> dict[str, Any]:
    """Import a selected queue record or encoding receipt, never sweep a folder."""
    lower, upper = timestamp(start), timestamp(end)
    if upper <= lower or kind not in {"agent", "render"}:
        raise ValueError("执行记录需要正向时间窗及agent或render分类")
    data = read_json(path)
    record = data.get("encoding", data) if kind == "render" else data
    if not record.get("started_at") or not record.get("finished_at"):
        raise ValueError(f"执行回执缺少实际起止时间：{path}")
    if kind == "render" and "encoding_seconds" not in record:
        raise ValueError("压制须使用带encoding_seconds的编码回执，不能把整个GPU任务当编码")
    begun, ended = timestamp(record["started_at"]), timestamp(record["finished_at"])
    if ended < begun:
        raise ValueError("执行回执结束早于开始")
    a, b = max(lower, begun), min(upper, ended)
    return {kind + "_intervals": ([{"start": iso(a), "end": iso(b), "source": str(path.resolve())}]
                                 if b > a else [])}


def calculate(data: dict[str, Any]) -> dict[str, Any]:
    if not data.get("scope"):
        raise ValueError("必须说明本次交付版本及统计范围scope")
    agent = read_intervals(data.get("agent_intervals", []))
    render = read_intervals(data.get("render_intervals", []))
    human, count = human_intervals(data.get("human_saves", []))
    # Confirmed viewing intervals can supplement sparse save evidence, never inferred.
    human = union_intervals(human + read_intervals(data.get("human_intervals", [])))
    observed = {"agent": seconds(agent), "render": seconds(render), "human": seconds(human)}
    coverage = {key: data.get("coverage", {}).get(key, "partial") for key in (*observed, "tokens")}
    if any(value not in {"complete", "partial", "unavailable"} for value in coverage.values()):
        raise ValueError("coverage只允许complete、partial、unavailable")
    gaps = list(data.get("gaps", []))
    for key, empty in {**{key: value == 0 for key, value in observed.items()},
                       "tokens": not data.get("usage")}.items():
        if empty and coverage[key] == "complete" and not str(data.get("zero_work_evidence", {}).get(key, "")).strip():
            coverage[key] = "partial"
            gaps.append(f"{key}无记录且没有确认未发生该类工作的依据，不能标为完整或补0")
    total = seconds(agent + render + human)
    complete = all(coverage[key] == "complete" for key in observed) and not gaps
    available = {key: (None if coverage[key] == "unavailable" or (
        value == 0 and coverage[key] != "complete") else value) for key, value in observed.items()}
    return {
        "tool_version": VERSION, "scope": data["scope"], "coverage": coverage,
        "seconds": available,
        "agent_render_overlap_seconds": (None if available["agent"] is None or available["render"] is None
                                         else seconds(agent) + seconds(render) - seconds(agent + render)),
        "human_machine_overlap_seconds": (None if available["human"] is None
                                          else seconds(human) + seconds(agent + render) - total),
        "observed_union_seconds": total if any(value is not None for value in available.values()) else None,
        "complete": complete,
        "estimated": bool(count) or any(row.get("estimated") for key in ("agent_intervals", "render_intervals", "human_intervals")
                                       for row in data.get(key, [])),
        "human_effective_saves": count,
        "intervals": {key: [{"start": iso(a), "end": iso(b)} for a, b in intervals]
                      for key, intervals in (("agent", agent), ("render", render), ("human", human))},
        "tokens": token_usage(data.get("usage", [])), "gaps": gaps,
    }


def duration_text(value: float | None) -> str:
    if value is None:
        return "缺少记录"
    if value <= 0:
        return "0分钟"
    if value < 60:
        return "不足1分钟"
    minutes = int(math.floor(value / 60 + 0.5))
    hours, minutes = divmod(minutes, 60)
    return f"{hours}小时{minutes}分钟" if hours else f"{minutes}分钟"


def report_text(report: dict[str, Any]) -> str:
    values = report["seconds"]
    label = "制作耗时" if report["complete"] else "已记录部分合计"
    lines = [str(report["scope"]),
             f"Agent工作时间 {duration_text(values['agent'])}",
             f"压制时间 {duration_text(values['render'])}",
             f"Agent与压制重叠 {duration_text(report['agent_render_overlap_seconds'])}",
             f"人工活跃时间估算 {duration_text(values['human'])}",
             f"{label} {'约' if report['estimated'] else ''}{duration_text(report['observed_union_seconds'])}"]
    total = report["tokens"]["total_tokens"]
    if total is not None:
        suffix = "" if report["coverage"]["tokens"] == "complete" else "（已记录调用）"
        lines.append(f"Token用量 {total}{suffix}")
    if report["human_effective_saves"]:
        lines.append("人工按有效保存间隔估算，每次间隔最多15分钟；未保存的观看时间可能未计入")
    if not report["complete"]:
        lines.append("记录不完整，不作为完整制作耗时使用")
    lines.extend(str(gap) for gap in report["gaps"])
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="统计本次交付的活跃区间、人工15分钟封顶估算和Token")
    parser.add_argument("--input", required=True, type=Path, help="已有记录整理出的内部计时输入")
    parser.add_argument("--rollout", type=Path, action="append", default=[])
    parser.add_argument("--antigravity", nargs=2, action="append", default=[], metavar=("CONVERSATION_ID", "JSONL"))
    parser.add_argument("--antigravity-input-mode", choices=("uncached", "total"),
                        help="该日志input_tokens是否不含缓存；必须按导出格式明确指定")
    parser.add_argument("--execution-record", nargs=2, action="append", default=[], metavar=("KIND", "JSON"))
    parser.add_argument("--start", help="所选对话的本次制作起点，ISO时间含时区")
    parser.add_argument("--end", help="本次交付截止，ISO时间含时区")
    parser.add_argument("--report", required=True, type=Path, help="工程TXT结论")
    parser.add_argument("--evidence", type=Path, help="可选内部区间与计算结果")
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    args = parser.parse_args(argv)
    inputs = {args.input.resolve(), *(path.resolve() for path in args.rollout),
              *(Path(path).resolve() for _, path in args.antigravity + args.execution_record)}
    outputs = [args.report, *([args.evidence] if args.evidence else [])]
    if len({path.resolve() for path in outputs}) != len(outputs) or any(path.resolve() in inputs for path in outputs):
        raise ValueError("统计输出不能覆盖输入或互相覆盖")
    data = read_json(args.input)
    if (args.rollout or args.antigravity or args.execution_record) and not (args.start and args.end):
        parser.error("读取执行记录必须同时指定--start和--end")
    for path in args.rollout:
        extracted = rollout_records(path, args.start, args.end)
        for key, rows in extracted.items():
            data.setdefault(key, []).extend(rows)
    if args.antigravity and not args.antigravity_input_mode:
        parser.error("读取反重力日志必须指定--antigravity-input-mode")
    for conversation_id, path in args.antigravity:
        extracted = antigravity_records(Path(path), conversation_id, args.start, args.end, args.antigravity_input_mode)
        for key in extracted.pop("incomplete"):
            data.setdefault("coverage", {})[key] = "partial"
        for key, rows in extracted.items():
            data.setdefault(key, []).extend(rows)
    for kind, path in args.execution_record:
        for key, rows in execution_record(Path(path), kind, args.start, args.end).items():
            data.setdefault(key, []).extend(rows)
    report = calculate(data)
    text = report_text(report)
    write_text(args.report, text)
    if args.evidence:
        write_json(args.evidence, report)
    print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
