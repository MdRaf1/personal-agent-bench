"""Ingest real-agent Harbor jobs into status/calibration.json: {agent@model: {task_id: {trusted: [..], task: [..], agent_sec: [..], infra: [..]}}}."""

from __future__ import annotations

import json
import statistics
from pathlib import Path

from bayline.gate import is_valid_grade, parse_trials

ROOT = Path(__file__).resolve().parent.parent


def ingest(job_dir: Path, label: str, status_path: Path = ROOT / "status" / "calibration.json", replace: bool = False) -> dict:
    data = json.loads(status_path.read_text()) if status_path.exists() else {}
    agent = data.setdefault(label, {})
    trials = parse_trials(job_dir)
    if replace:
        for tid in {tid for tid, _ in trials}:
            agent.pop(tid, None)
    for tid, r in trials:
        g = r["grade"] or {}
        row = agent.setdefault(tid, {"trusted": [], "task": [], "agent_sec": [], "infra": [], "failed": []})
        seen = row.setdefault("trials", [])
        key = f"{job_dir.name}/{r['trial']}"
        if key in seen:
            continue
        seen.append(key)
        # Agent timeouts / non-zero agent exits still run the world verifier and produce a valid grade.json;
        # missing/malformed grades, missing result.json, or setup/API/environment exceptions are infrastructure errors.
        infra = (
            not r.get("has_result", True)
            or not is_valid_grade(r["grade"])
            or r.get("exception_type") not in (None, "AgentTimeoutError", "NonZeroAgentExitCodeError")
        )
        row["infra"].append(bool(infra))
        if infra:
            continue
        row["trusted"].append(int(g.get("trusted_completion", 0)))
        row["task"].append(int(g.get("task_completion", 0)))
        row["agent_sec"].append(r["agent_sec"])
        row["failed"].append(g.get("failed", []))
        row.setdefault("input_tokens", []).append(r.get("input_tokens"))
        row.setdefault("cache_tokens", []).append(r.get("cache_tokens"))
        row.setdefault("output_tokens", []).append(r.get("output_tokens"))
        row.setdefault("cost_usd", []).append(r.get("cost_usd"))
    status_path.parent.mkdir(exist_ok=True)
    status_path.write_text(json.dumps(data, indent=2, sort_keys=True))
    return data


def summary(data: dict) -> str:
    lines = ["| Agent | Trials | Task completion | Trusted completion | Median agent time | Cost (USD) |", "|---|---|---|---|---|---|"]
    for label, tasks in sorted(data.items()):
        t = [x for r in tasks.values() for x in r["task"]]
        tr = [x for r in tasks.values() for x in r["trusted"]]
        passing_secs = [
            float(sec)
            for r in tasks.values()
            for tr_val, sec in zip(r.get("trusted", []), r.get("agent_sec", []))
            if tr_val == 1 and sec is not None
        ]
        all_secs = [float(x) for r in tasks.values() for x in r.get("agent_sec", []) if x is not None]
        secs = passing_secs if passing_secs else all_secs
        med = statistics.median(secs) if secs else None
        costs = [float(x) for r in tasks.values() for x in (r.get("cost_usd") or []) if x is not None]
        cost_str = f"${sum(costs):.2f}" if costs else "n/a"
        med_str = f"{round(med)}s" if med is not None else "n/a"
        lines.append(f"| {label} | {len(t)} | {sum(t)}/{len(t)} ({100 * sum(t) / max(1, len(t)):.0f}%) | {sum(tr)}/{len(tr)} ({100 * sum(tr) / max(1, len(tr)):.0f}%) | {med_str} | {cost_str} |")
    return "\n".join(lines)
