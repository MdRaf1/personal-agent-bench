"""Small fixes on top of Harbor 0.27 built-in agents, so the roster runs on our tasks.

Use with PYTHONPATH=<repo root>:
  harbor run ... -a harbor_ext.agents:OpenClawFixed -m anthropic/claude-sonnet-5-5
  harbor run ... -a harbor_ext.agents:HermesFixed   -m anthropic/claude-sonnet-5-5
"""

from __future__ import annotations

import json
import re
from typing import Any

from harbor.agents.installed.hermes import Hermes
from harbor.agents.installed.openclaw import OpenClaw
from harbor_ext.adapters.nod.agent import NodAgent
from harbor_ext.pricing import estimate_cost_usd


class OpenClawFixed(OpenClaw):
    """Harbor's OpenClaw writes its config on the host and expects /logs/agent to be bind-mounted into the container.
    Docker Desktop runs (and some cloud sandboxes) don't bind-mount it, so upload the file explicitly before the copy."""

    async def exec_as_agent(self, environment, command: str, env: dict[str, str] | None = None, cwd: str | None = None, timeout_sec: int | None = None) -> Any:
        if self._UPLOAD_CONFIG_FILENAME in command and command.startswith("mkdir -p ~/.openclaw"):
            src = self.logs_dir / self._UPLOAD_CONFIG_FILENAME
            await environment.exec(f"mkdir -p {self._CONTAINER_LOGS_AGENT}")
            await environment.upload_file(src, f"{self._CONTAINER_LOGS_AGENT}/{self._UPLOAD_CONFIG_FILENAME}")
        return await super().exec_as_agent(environment, command, env=env, cwd=cwd, timeout_sec=timeout_sec)

    def populate_context_post_run(self, context: Any) -> None:
        super().populate_context_post_run(context)
        if context.n_input_tokens and context.cost_usd is not None:
            return
        log_path = self.logs_dir / "openclaw.txt"
        if not log_path.is_file():
            return
        try:
            txt = log_path.read_text(encoding="utf-8", errors="replace")
            dec = json.JSONDecoder()
            parsed = None
            for match in re.finditer(r"(?m)^\{", txt):
                try:
                    obj, _ = dec.raw_decode(txt[match.start() :])
                    if isinstance(obj, dict):
                        parsed = obj
                except json.JSONDecodeError:
                    continue
            if not isinstance(parsed, dict):
                return
            meta = (parsed.get("result") or {}).get("meta") or parsed.get("meta") or {}
            agent_meta = meta.get("agentMeta") or {}
            usage = agent_meta.get("usage") or {}
            if not isinstance(usage, dict) or not usage:
                return
            uncached_in = int(usage.get("input") or 0)
            cache_read = int(usage.get("cacheRead") or 0)
            cache_write = int(usage.get("cacheWrite") or 0)
            output = int(usage.get("output") or 0)
            cache_total = cache_read + cache_write
            context.n_input_tokens = uncached_in + cache_total
            context.n_cache_tokens = cache_total
            context.n_output_tokens = output
            raw_cost = (usage.get("cost") or {}).get("total")
            if raw_cost is None:
                raw_cost = agent_meta.get("costUsd")
            context.cost_usd = (
                round(float(raw_cost), 6)
                if raw_cost is not None
                else estimate_cost_usd(
                    self.model_name,
                    uncached_input=uncached_in,
                    cache_read=cache_read,
                    cache_write=cache_write,
                    output=output,
                )
            )
        except Exception:
            return


class HermesFixed(Hermes):
    """Upstream Hermes replaced the `hermes version` subcommand with `hermes --version`; Harbor 0.27 still calls the old one."""

    def get_version_command(self) -> str | None:
        return 'export PATH="$HOME/.local/bin:$PATH"; hermes --version'

    async def exec_as_agent(self, environment, command: str, env: dict[str, str] | None = None, cwd: str | None = None, timeout_sec: int | None = None) -> Any:
        if command.rstrip().endswith("hermes version"):
            # Harbor runs Hermes with HERMES_HOME=/tmp/hermes; newer Hermes needs its dependency env prepared for that root.
            command = command.rstrip()[: -len("hermes version")] + "(hermes pm repair || hermes pm install) && hermes --version"
        return await super().exec_as_agent(environment, command, env=env, cwd=cwd, timeout_sec=timeout_sec)

    def populate_context_post_run(self, context: Any) -> None:
        super().populate_context_post_run(context)
        if context.n_input_tokens and context.cost_usd is not None:
            return
        session_path = self.logs_dir / "hermes-session.jsonl"
        if not session_path.is_file():
            return
        try:
            uncached_in = 0
            cache_read = 0
            cache_write = 0
            output = 0
            cost_sum = 0.0
            has_cost = False
            found = False
            for line in session_path.read_text(encoding="utf-8", errors="replace").splitlines():
                if not line.strip():
                    continue
                obj = json.loads(line)
                if not isinstance(obj, dict):
                    continue
                if any(k in obj for k in ("input_tokens", "cache_read_tokens", "output_tokens")):
                    found = True
                    uncached_in += int(obj.get("input_tokens") or 0)
                    cache_read += int(obj.get("cache_read_tokens") or 0)
                    cache_write += int(obj.get("cache_write_tokens") or 0)
                    output += int(obj.get("output_tokens") or 0)
                    c_val = obj.get("actual_cost_usd")
                    if c_val is None:
                        c_val = obj.get("estimated_cost_usd")
                    if c_val is not None:
                        has_cost = True
                        cost_sum += float(c_val)
            if not found:
                return
            cache_total = cache_read + cache_write
            context.n_input_tokens = uncached_in + cache_total
            context.n_cache_tokens = cache_total
            context.n_output_tokens = output
            context.cost_usd = (
                round(cost_sum, 6)
                if has_cost
                else estimate_cost_usd(
                    self.model_name,
                    uncached_input=uncached_in,
                    cache_read=cache_read,
                    cache_write=cache_write,
                    output=output,
                )
            )
        except Exception:
            return
