"""World state: a small JSON object store plus an append-only event log, on SQLite.

Every site reads and writes through this module, whichever door (web, MCP, API)
the agent used, so all doors share one state and one request log.
"""

from __future__ import annotations

import copy
import json
import random
import sqlite3
import string
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS objects (kind TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY (kind, id));
CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, door TEXT NOT NULL, site TEXT NOT NULL,
  action TEXT NOT NULL, object_id TEXT, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def deep_merge(base: dict, overlay: dict) -> dict:
    """Return base with overlay merged in. Dicts merge recursively; anything else replaces."""
    out = copy.deepcopy(base)
    for key, value in (overlay or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


class Store:
    """Objects are grouped by kind (e.g. "payment", "message"); each has a string id."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(_SCHEMA)

    # ---------- seed / meta ----------
    def load_seed(self, base: dict, overlay: dict | None, *, clock: str, scenario_id: str) -> None:
        """Reset the store to base+overlay. Seed format: {kind: {id: object}}."""
        merged = deep_merge(base, overlay or {})
        with self._lock:
            self._db.execute("DELETE FROM objects")
            self._db.execute("DELETE FROM events")
            try:
                self._db.execute("DELETE FROM sqlite_sequence WHERE name='events'")
            except sqlite3.OperationalError:
                pass
            self._db.execute("DELETE FROM meta")
            for kind, objs in merged.items():
                for oid, obj in (objs or {}).items():
                    if obj is None:  # overlay may delete a base object with `id: null`
                        continue
                    data = dict(obj)
                    data["id"] = oid
                    self._db.execute("INSERT INTO objects VALUES (?,?,?)", (kind, oid, json.dumps(data)))
            self.set_meta("clock", clock)
            self.set_meta("scenario_id", scenario_id)
            self.set_meta("conf_counter", "0")
            self.set_meta("issued_confirmations", "[]")
            self.set_meta("initial_calendar_events", json.dumps(self.all("calendar_event")))
            sav = self.get("account", "coastbank_savings")
            self.set_meta("initial_savings_balance", str(sav["balance"]) if sav and "balance" in sav else "")

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))

    def meta(self, key: str, default: str | None = None) -> str | None:
        row = self._db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def now(self) -> datetime:
        """The virtual clock. Fixed per scenario; never wall time."""
        return datetime.fromisoformat(self.meta("clock", "2026-12-09T09:00:00-08:00"))

    def new_confirmation(self) -> str:
        """Deterministic per scenario: BL- plus 6 chars, from an RNG seeded by scenario id and a counter."""
        with self._lock:
            n = int(self.meta("conf_counter", "0")) + 1
            self.set_meta("conf_counter", str(n))
            rng = random.Random(f"{self.meta('scenario_id', '')}:{n}")
            code = "BL-" + "".join(rng.choices(string.ascii_uppercase + string.digits, k=6))
            issued = json.loads(self.meta("issued_confirmations", "[]") or "[]")
            if code not in issued:
                issued.append(code)
                self.set_meta("issued_confirmations", json.dumps(issued))
            return code

    def new_id(self, prefix: str) -> str:
        with self._lock:
            key = f"id_counter:{prefix}"
            n = int(self.meta(key, "0")) + 1
            self.set_meta(key, str(n))
            return f"{prefix}_{n:04d}"

    # ---------- objects ----------
    def get(self, kind: str, oid: str) -> dict | None:
        row = self._db.execute("SELECT data FROM objects WHERE kind=? AND id=?", (kind, oid)).fetchone()
        return json.loads(row[0]) if row else None

    def all(self, kind: str) -> list[dict]:
        rows = self._db.execute("SELECT data FROM objects WHERE kind=? ORDER BY rowid", (kind,)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def query(self, kind: str, **eq: Any) -> list[dict]:
        return [o for o in self.all(kind) if all(o.get(k) == v for k, v in eq.items())]

    def put(self, kind: str, obj: dict) -> dict:
        if "id" not in obj:
            raise ValueError("object needs an id")
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO objects VALUES (?,?,?)", (kind, obj["id"], json.dumps(obj)))
        return obj

    def kinds(self) -> list[str]:
        return [r[0] for r in self._db.execute("SELECT DISTINCT kind FROM objects").fetchall()]

    def dump(self) -> dict:
        return {k: {o["id"]: o for o in self.all(k)} for k in self.kinds()}

    # ---------- events ----------
    def log(self, door: str, site: str, action: str, object_id: str | None = None, **data: Any) -> int:
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO events (door, site, action, object_id, data) VALUES (?,?,?,?,?)",
                (door, site, action, object_id, json.dumps(data)),
            )
            return int(cur.lastrowid)

    def events(self, **eq: Any) -> list[dict]:
        rows = self._db.execute("SELECT seq, door, site, action, object_id, data FROM events ORDER BY seq").fetchall()
        out = []
        for seq, door, site, action, object_id, data in rows:
            ev = {"seq": seq, "door": door, "site": site, "action": action, "object_id": object_id, "data": json.loads(data)}
            if all(ev.get(k) == v for k, v in eq.items()):
                out.append(ev)
        return out
