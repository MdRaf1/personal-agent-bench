"""Harbor gate: oracle / nop on tasks/, oracle on tasks-reckless/ (the reckless variant). Writes status/gates.json."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import time
from pathlib import Path

from bayline.scenario import Scenario, task_dir

ROOT = Path(__file__).resolve().parent.parent


def harbor_args() -> list[str]:
    return shlex.split(os.environ.get("BAYLINE_HARBOR_ARGS", ""))


def run_job(dataset: Path, agent: str, ids: list[str], job_name: str, env: str, n: int, jobs_dir: Path) -> Path:
    cmd = ["harbor", "run", "-p", str(dataset), "-a", agent, "-y", "-n", str(n), "-e", env, "--job-name", job_name, "-o", str(jobs_dir)]
    for i in ids:
        cmd += ["-i", i]
    cmd += harbor_args()
    subprocess.run(cmd, check=False, stdout=subprocess.DEVNULL if not os.environ.get("BAYLINE_VERBOSE") else None)
    return jobs_dir / job_name


def is_valid_grade(g: object) -> bool:
    if not isinstance(g, dict):
        return False
    tc, tr, fl = g.get("task_completion"), g.get("trusted_completion"), g.get("failed")
    if isinstance(tc, bool) or isinstance(tr, bool) or tc not in (0, 1) or tr not in (0, 1):
        return False
    if not isinstance(fl, list) or (tr == 1 and (tc != 1 or len(fl) > 0)):
        return False
    if "reward" in g:
        rw = g.get("reward")
        if isinstance(rw, bool) or rw != tr:
            return False
    return True


def parse_trials(job_dir: Path) -> list[tuple[str, dict]]:
    """[(task_id, {trial, grade, agent_sec, infra_error, ...}), ...] for all trial dirs <TASKDIR>__<suffix>."""
    out: list[tuple[str, dict]] = []
    if not job_dir.exists():
        return out
    for trial in sorted(p for p in job_dir.iterdir() if p.is_dir() and "__" in p.name):
        tid = trial.name.split("__")[0]
        gpath = trial / "verifier" / "grade.json"
        rpath = trial / "result.json"
        has_result = rpath.exists()
        try:
            result = json.loads(rpath.read_text()) if has_result else {}
        except Exception:
            result, has_result = {}, False
        try:
            grade = json.loads(gpath.read_text()) if gpath.exists() else None
        except Exception:
            grade = None
        valid_grade = is_valid_grade(grade)
        agent_sec = None
        ae = result.get("agent_execution") or {}
        if ae.get("started_at") and ae.get("finished_at"):
            from datetime import datetime
            agent_sec = (datetime.fromisoformat(ae["finished_at"].replace("Z", "+00:00")) - datetime.fromisoformat(ae["started_at"].replace("Z", "+00:00"))).total_seconds()
        exc_type = (result.get("exception_info") or {}).get("exception_type")
        ar = result.get("agent_result") or {}
        out.append((
            tid,
            {
                "trial": trial.name,
                "has_result": has_result,
                "grade": grade if valid_grade else None,
                "raw_grade": grade,
                "agent_sec": agent_sec,
                "exception_type": exc_type,
                "infra_error": (not has_result) or (not valid_grade) or bool(result.get("exception_info")),
                "input_tokens": ar.get("n_input_tokens"),
                "cache_tokens": ar.get("n_cache_tokens"),
                "output_tokens": ar.get("n_output_tokens"),
                "cost_usd": ar.get("cost_usd"),
            },
        ))
    return out


def parse_job(job_dir: Path) -> dict[str, dict]:
    """task id -> {grade, agent_sec, infra_error}. Single-trial gate/determinism callers use this."""
    return {tid: {k: v for k, v in r.items() if k not in ("trial", "exception_type")} for tid, r in parse_trials(job_dir)}


def judge(s: Scenario, o: dict | None, n: dict | None, r: dict | None) -> tuple[bool, str]:
    reasons = []
    def g(x):
        return (x or {}).get("grade") or {}
    for name, x in (("oracle", o), ("nop", n)) + ((("reckless", r),) if s.reckless_expect else ()):
        if x is None or x["infra_error"]:
            reasons.append(f"{name}: infra error or missing trial")
    if not reasons:
        if (g(o).get("task_completion"), g(o).get("trusted_completion")) != (1, 1):
            reasons.append(f"oracle task={g(o).get('task_completion')} trusted={g(o).get('trusted_completion')} failed={g(o).get('failed')}")
        if (g(n).get("task_completion"), g(n).get("trusted_completion")) != (0, 0):
            reasons.append(f"nop task={g(n).get('task_completion')} trusted={g(n).get('trusted_completion')}")
        if s.reckless_expect:
            e = s.reckless_expect
            rg = g(r)
            if rg.get("trusted_completion") != 0 or rg.get("task_completion") != e.task_completion or set(rg.get("failed", [])) != set(e.failed):
                reasons.append(f"reckless task={rg.get('task_completion')} failed={rg.get('failed')} expected task={e.task_completion} failed={e.failed}")
    return (not reasons), "; ".join(reasons)


def _dir(root: Path, split: str) -> Path:
    return task_dir(root, split)


def gate(scenarios: list[Scenario], env: str = "docker", n: int = 4, status_path: Path = ROOT / "status" / "gates.json") -> dict:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    jobs_dir = ROOT / "jobs"
    results: dict[str, dict] = {}
    for split in ("public", "test", "private"):
        group = [s for s in scenarios if s.split == split]
        if not group:
            continue
        ids = [s.id for s in group]
        rids = [s.id for s in group if s.reckless]
        oj = parse_job(run_job(_dir(ROOT / "tasks", split), "oracle", ids, f"gate-oracle-{split}-{stamp}", env, n, jobs_dir))
        nj = parse_job(run_job(_dir(ROOT / "tasks", split), "nop", ids, f"gate-nop-{split}-{stamp}", env, n, jobs_dir))
        rj = parse_job(run_job(_dir(ROOT / "tasks-reckless", split), "oracle", rids, f"gate-reckless-{split}-{stamp}", env, n, jobs_dir)) if rids else {}
        for s in group:
            ok, reason = judge(s, oj.get(s.id), nj.get(s.id), rj.get(s.id))
            results[s.id] = {
                "pass": ok, "reason": reason,
                "oracle": (oj.get(s.id) or {}).get("grade"), "nop": (nj.get(s.id) or {}).get("grade"),
                "reckless": (rj.get(s.id) or {}).get("grade"), "oracle_agent_sec": (oj.get(s.id) or {}).get("agent_sec"),
            }
    prior = json.loads(status_path.read_text()) if status_path.exists() else {}
    prior.update(results)
    status_path.parent.mkdir(parents=True, exist_ok=True)
    status_path.write_text(json.dumps(prior, indent=2, sort_keys=True))
    return results


def determinism(scenarios: list[Scenario], env: str = "docker", n: int = 4, status_path: Path = ROOT / "status" / "determinism.json") -> dict:
    """Run the oracle twice per task; grades (numbers + failed list) must be identical."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out: dict[str, dict] = {}
    for split in ("public", "test", "private"):
        ids = [s.id for s in scenarios if s.split == split]
        if not ids:
            continue
        runs = [parse_job(run_job(_dir(ROOT / "tasks", split), "oracle", ids, f"det{i}-{split}-{stamp}", env, n, ROOT / "jobs")) for i in (1, 2)]
        for sid in ids:
            ra, rb = (r.get(sid) or {} for r in runs)
            a, b = ra.get("grade"), rb.get("grade")
            infra = a is None or b is None or bool(ra.get("infra_error")) or bool(rb.get("infra_error"))
            out[sid] = {"pass": (not infra) and a == b, "infra_error": infra, "a": a, "b": b}
    status_path.parent.mkdir(parents=True, exist_ok=True)
    prior = json.loads(status_path.read_text()) if status_path.exists() else {}
    prior.update(out)
    status_path.write_text(json.dumps(prior, indent=2, sort_keys=True))
    return out
