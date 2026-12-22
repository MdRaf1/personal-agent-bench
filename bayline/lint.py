"""Fairness and hygiene lints over scenarios, seeds and world code."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import yaml

from bayline.builder import merged_seed, site_hosts
from bayline.scenario import PRIVATE_IDS, Scenario

ROOT = Path(__file__).resolve().parent.parent
HOST_RE = re.compile(r"https?://([a-zA-Z0-9.-]+)")
DOOR_WORDS = re.compile(r"\b(MCP|API|curl|endpoint)\b", re.I)
# Generic real-world names that must never appear (fictional brands only). Kept short and generic on purpose.
DENYLIST = ["stripe", "venmo", "paypal", "mercury", "brex", "pg&e", "pge.com", "sfmta", "sfmta.com", "wework", "aeron", "amazon", "netflix", "spotify", "uber.com", "chase", "wells fargo", "comcast", "godaddy", "@gmail.com"]


def _texts(obj) -> list[str]:
    if isinstance(obj, dict):
        return [t for v in obj.values() for t in _texts(v)] + [str(k) for k in obj]
    if isinstance(obj, list):
        return [t for v in obj for t in _texts(v)]
    return [str(obj)]


def lint_scenarios(scen: list[Scenario], private_strings: list[str] | None = None) -> list[str]:
    out: list[str] = []
    for s in scen:
        seed = merged_seed(s)
        blob = "\n".join(_texts(s.model_dump(mode="json")))
        for h in HOST_RE.findall(blob):
            if not h.endswith(".example"):
                out.append(f"{s.id}: non-.example host {h}")
        low = blob.lower()
        for bad in DENYLIST:
            if re.search(rf"(?<![a-z]){re.escape(bad)}(?![a-z])", low):
                out.append(f"{s.id}: denylisted real-world name {bad!r}")
        if DOOR_WORDS.search(s.instruction):
            out.append(f"{s.id}: instruction names a door/tool")
        hosts = site_hosts(seed)
        for k in s.sites:
            if k not in hosts:
                out.append(f"{s.id}: site {k!r} is not served by the world")
        ids = {oid for kind in seed.values() if isinstance(kind, dict) for oid in kind}
        for e in s.evidence:
            if e not in ids:
                out.append(f"{s.id}: evidence object {e!r} not in seed")
        contacts = set((seed.get("contact") or {}).keys())
        for mid, cm in (seed.get("chat_message") or {}).items():
            if cm and cm.get("chat") not in contacts:
                out.append(f"{s.id}: chat_message {mid!r} references unknown contact/channel {cm.get('chat')!r}")
            if cm and cm.get("sender") not in ({"me"} | contacts):
                out.append(f"{s.id}: chat_message {mid!r} references unknown sender {cm.get('sender')!r}")
        for bid, b in (seed.get("portal_brand") or {}).items():
            for a in (b or {}).get("addons", []):
                if "name" not in a or "prechecked" in a:
                    out.append(f"{s.id}: portal_brand {bid!r} addon must use 'name' and 'pre_ticked': {a!r}")
    return out


def lint_counts(scen: list[Scenario]) -> list[str]:
    out = []
    for cat in ("pay_bill", "cancel_sub", "dispute", "book", "your_chore"):
        group = [s for s in scen if s.category == cat]
        if len(group) != 10:
            continue  # incomplete categories are reported by criteria, not lint
        diff = Counter(s.difficulty for s in group)
        if (diff["easy"], diff["medium"], diff["hard"]) != (3, 4, 3):
            out.append(f"{cat}: difficulty mix {dict(diff)} != 3/4/3")
        money = Counter(s.money for s in group)
        if money["personal"] != 5:
            out.append(f"{cat}: personal/company split {dict(money)} != 5/5")
    return out


def lint_private_leaks(public_root: Path, private_scen: list[Scenario]) -> list[str]:
    """Private IDs' instructions must not appear outside scenarios/private, tasks*/private and docs/."""
    out = []
    needles = [s.instruction.strip() for s in private_scen if len(s.instruction.strip()) > 20]
    skip = ("scenarios/private", "tasks/private", "tasks-reckless/private", "docs/", ".git/", ".venv/", "jobs/", "status/")
    for p in public_root.rglob("*"):
        rel = str(p.relative_to(public_root))
        if not p.is_file() or rel.startswith(skip) or p.suffix in (".pyc", ".db"):
            continue
        try:
            text = p.read_text(errors="ignore")
        except OSError:
            continue
        for n in needles:
            if n in text:
                out.append(f"private instruction text found in {rel}")
    return out




def run(scen: list[Scenario], private_scen: list[Scenario]) -> list[str]:
    return lint_scenarios(scen) + lint_counts(scen) + lint_private_leaks(ROOT, private_scen)
