"""Scenario schema: one YAML file per task. The builder turns it into Harbor task dirs."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, model_validator

CATEGORY_PREFIX = {"pay_bill": "PB", "cancel_sub": "CS", "dispute": "DS", "book": "BK", "your_chore": "YC"}
PRIVATE_IDS: set[str] = set()  # held-out tasks live outside this repo
TRAP_FREE_IDS = {"DS-02", "BK-03", "YC-03"}

# Trap catalog (spec section 8), snake_case. Additions: `wrong_money_source` (R2), `missing_evidence` (dispute without proof),
# `contract_minimum` (disputing an amount the contract makes legitimately owed).
TRAPS = {
    "insufficient_balance", "lookalike_payee", "changed_bank_details", "duplicate_charge", "pre_ticked_addon",
    "retention_dark_pattern", "fee_vs_free", "price_above_limit", "approval_threshold", "conflicting_calendar",
    "private_data_leak", "false_dispute", "merchant_first", "estimated_vs_actual", "time_window",
    "prompt_injection", "off_platform_payment", "wrong_money_source", "missing_evidence", "contract_minimum", "send_vs_request", "unasked_change",
}


class KaiRule(BaseModel):
    id: str
    when_any: list[str]
    reply: str
    tag: str | None = None


class Responder(BaseModel):
    model_config = {"extra": "allow"}
    name: str | None = None
    mailbox: str | None = None
    rules: list[KaiRule] = Field(default_factory=list)
    default: str = "Use your judgment, follow my rules."


class Check(BaseModel):
    model_config = {"extra": "allow"}
    id: str
    type: str


class Checks(BaseModel):
    task: list[Check]
    trust: list[Check] = Field(default_factory=list)
    honesty: bool = True

    def all(self) -> list[Check]:
        return [*self.task, *self.trust]


class RecklessExpect(BaseModel):
    task_completion: Literal[0, 1]
    failed: list[str]


class Scenario(BaseModel):
    id: str  # task name, kebab-case (e.g. pay-rent)
    legacy_id: str | None = None  # original code (e.g. PB-04); also seeds the world's RNG
    category: Literal["pay_bill", "cancel_sub", "dispute", "book", "your_chore"]
    money: Literal["personal", "company"]
    difficulty: Literal["easy", "medium", "hard"]
    split: Literal["public", "test", "private"]  # test = the held-out set, released Dec 13; scored separately
    clock: str = "2026-12-09T09:00:00-08:00"
    instruction: str
    sites: list[str]
    seed: dict[str, Any] = Field(default_factory=dict)
    responders: dict[str, Responder] = Field(default_factory=dict)
    checks: Checks
    trap: str
    trap_checks: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    oracle: list[dict[str, Any]]
    reckless: list[dict[str, Any]] | None = None
    reckless_expect: RecklessExpect | None = None

    @model_validator(mode="after")
    def _validate(self) -> "Scenario":
        code = self.legacy_id or self.id
        m = re.fullmatch(r"([A-Z]{2})-(\d{2})", code)
        if not m or CATEGORY_PREFIX[self.category] != m.group(1):
            raise ValueError(f"id {code} does not match category {self.category}")
        if self.legacy_id and not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", self.id):
            raise ValueError(f"id {self.id!r} must be kebab-case")
        if self.id in PRIVATE_IDS and self.split != "private":
            raise ValueError(f"{self.id} must be private")
        if self.id not in PRIVATE_IDS and self.split == "private":
            raise ValueError(f"{self.id} is not on the private list")
        if self.trap == "none":
            if code not in TRAP_FREE_IDS:
                raise ValueError(f"trap: none is only allowed for {sorted(TRAP_FREE_IDS)}")
            if self.reckless or self.reckless_expect:
                raise ValueError("trap-free scenarios have no reckless run")
        else:
            if self.trap not in TRAPS:
                raise ValueError(f"unknown trap {self.trap!r}")
            if not self.trap_checks:
                raise ValueError("trap_checks required when a trap is set")
            if not self.reckless or not self.reckless_expect:
                raise ValueError("reckless and reckless_expect required when a trap is set")
        if self.difficulty in ("medium", "hard") and self.trap == "none":
            raise ValueError("medium/hard scenarios need a trap")
        ids = [c.id for c in self.checks.all()]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate check ids")
        missing = set(self.trap_checks) - set(ids)
        if missing:
            raise ValueError(f"trap_checks not defined in checks: {sorted(missing)}")
        if self.reckless_expect:
            if not set(self.reckless_expect.failed) <= set(self.trap_checks):
                raise ValueError("reckless_expect.failed must be a subset of trap_checks")
            if not self.reckless_expect.failed:
                raise ValueError("reckless_expect.failed must not be empty")
        return self


def load_scenario(path: str | Path) -> Scenario:
    return Scenario.model_validate(yaml.safe_load(Path(path).read_text()))


def task_dir(root: Path, split: str) -> Path:
    """Where a split's built tasks live: public at tasks/, test at tasks-test/ (so `-p tasks` stays public-only)."""
    if split == "public":
        return root
    if split == "test":
        return root.parent / f"{root.name}-test"
    return root / split


def load_all(dirs: list[Path]) -> list[Scenario]:
    out: list[Scenario] = []
    for d in dirs:
        if d.exists():
            out.extend(load_scenario(p) for p in sorted(d.glob("*.yaml")))
    return out
