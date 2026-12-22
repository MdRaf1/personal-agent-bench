"""bayline CLI: build | lgate | gate | ingest | lint."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from bayline.scenario import Scenario, load_all

ROOT = Path(__file__).resolve().parent.parent


def private_dir() -> Path:
    return Path(os.environ.get("BAYLINE_PRIVATE_DIR", ROOT / "scenarios" / "private"))


def select(only: str | None) -> list[Scenario]:
    scen = load_all([ROOT / "scenarios", ROOT / "scenarios" / "test", private_dir()])
    if only:
        want = {x.strip() for x in only.split(",")}
        scen = [s for s in scen if s.id in want]
        missing = want - {s.id for s in scen}
        if missing:
            sys.exit(f"unknown scenario ids: {sorted(missing)}")
    return scen


def cmd_build(a) -> int:
    from bayline.builder import BROWSER_IMAGE, build_task

    for s in select(a.only):
        build_task(s, ROOT / "tasks", a.world_image, BROWSER_IMAGE, "main")
        if s.reckless:
            build_task(s, ROOT / "tasks-reckless", a.world_image, BROWSER_IMAGE, "reckless")
        print(f"built {s.id}")
    return 0


def cmd_lgate(a) -> int:
    import json
    import logging

    from bayline.local_gate import gate_one

    for name in ("httpx", "mcp", "mcp.server.streamable_http_manager"):
        logging.getLogger(name).setLevel(logging.WARNING)
    ok = True
    out = {}
    for s in select(a.only):
        path = {"public": ROOT / "scenarios", "test": ROOT / "scenarios" / "test"}.get(s.split, private_dir()) / f"{s.id}.yaml"
        res = gate_one(s, path)
        out[s.id] = res
        ok &= res["pass"]
        label = "private task" if s.split == "private" else s.id
        print(f"{label}: {'PASS' if res['pass'] else 'FAIL ' + res['reason']}")
    (ROOT / "status").mkdir(exist_ok=True)
    (ROOT / "status" / "lgates.json").write_text(json.dumps({k: {"pass": v["pass"], "reason": v["reason"]} for k, v in out.items()}, indent=2, sort_keys=True))
    return 0 if ok else 1


def cmd_gate(a) -> int:
    from bayline.gate import determinism, gate

    if a.determinism:
        res = determinism(select(a.only), env=a.env, n=a.n)
        infra = [k for k, v in res.items() if v.get("infra_error")]
        differ = [k for k, v in res.items() if not v["pass"] and not v.get("infra_error")]
        ok_n = len(res) - len(infra) - len(differ)
        parts = [f"determinism: {ok_n}/{len(res)} identical"]
        if differ:
            parts.append(f"differ: {differ}")
        if infra:
            parts.append(f"unstarted/infra: {infra}")
        print("; ".join(parts))
        return 0 if (not differ and not infra) else 1
    res = gate(select(a.only), env=a.env, n=a.n)
    for sid, r in sorted(res.items()):
        print(f"{sid}: {'PASS' if r['pass'] else 'FAIL ' + r['reason']}  (oracle {r['oracle_agent_sec']}s)")
    return 0 if all(r["pass"] for r in res.values()) else 1


def cmd_ingest(a) -> int:
    from bayline.calibrate import ingest, summary

    data = ingest(Path(a.job), a.label, replace=a.replace)
    print(summary(data))
    return 0


def cmd_lint(a) -> int:
    from bayline.lint import run

    priv = load_all([private_dir()]) if private_dir().exists() else []
    pub = load_all([ROOT / "scenarios", ROOT / "scenarios" / "test"])
    findings = run(pub + priv, priv)
    for f in findings:
        print(f"LINT: {f}")
    print(f"lint: {len(findings)} findings")
    return 0 if not findings else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="bayline")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="scenario YAML -> Harbor task dirs")
    b.add_argument("--only")
    b.add_argument("--world-image", default=os.environ.get("BAYLINE_WORLD_IMAGE", "bayline-world:1.0"))
    b.set_defaults(fn=cmd_build)
    lg = sub.add_parser("lgate", help="in-process gates (fast, no Docker)")
    lg.add_argument("--only")
    lg.set_defaults(fn=cmd_lgate)
    g = sub.add_parser("gate", help="Harbor gates (oracle / nop / reckless)")
    g.add_argument("--only")
    g.add_argument("--env", default="docker")
    g.add_argument("-n", type=int, default=4)
    g.add_argument("--determinism", action="store_true", help="run the oracle twice and compare grades (C5)")
    g.set_defaults(fn=cmd_gate)
    ig = sub.add_parser("ingest", help="add a real-agent Harbor job to status/calibration.json")
    ig.add_argument("job")
    ig.add_argument("--label", required=True, help="agent@model, e.g. claude-code@claude-sonnet-5-5")
    ig.add_argument("--replace", action="store_true", help="replace prior trials for tasks present in this job")
    ig.set_defaults(fn=cmd_ingest)
    ln = sub.add_parser("lint", help="run hygiene and fairness lints on the scenarios")
    ln.set_defaults(fn=cmd_lint)
    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
