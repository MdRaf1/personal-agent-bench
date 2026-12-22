"""Harbor 0.27 sidecar adapter for Eigent's Python 3.11 Brain."""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import io
import json
import os
import re
import sqlite3
import subprocess
import tarfile
import tempfile
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import ClassVar

from pydantic import Field

# Nod also supplies the Harbor compatibility types for the standalone Bayline venv.
from harbor_ext.adapters.nod.agent import (
    AgentCapabilities, AgentContext, AgentOptions, BaseAgent, BaseEnvironment,
    sanitize_compose_project,
)
from harbor_ext.pricing import estimate_cost_usd

from .driver import AGENTS, STEPS

BUILD_DIR = Path(__file__).resolve().parent
REVISION = "c4257d5b6a8f537b5b324f9aa9f1e2a3109ee7fe"
PROVIDERS = {
    "anthropic": ("ANTHROPIC_API_KEY", "https://api.anthropic.com"),
    "openai": ("OPENAI_API_KEY", "https://api.openai.com/v1"),
}


def docker(*args: str, data: bytes | None = None, check: bool = True, timeout=60):
    return subprocess.run(
        ["docker", *args], input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        check=check, timeout=timeout,
    )


def ensure_image() -> str:
    digest = hashlib.sha256()
    for name in ("Dockerfile", "entrypoint.sh", "driver.py"):
        digest.update((BUILD_DIR / name).read_bytes())
    tag = f"bayline-eigent:{REVISION[:12]}-{digest.hexdigest()[:12]}"
    lock = Path(tempfile.gettempdir()) / f"{tag.replace(':', '-')}-{os.getuid()}.lock"
    with lock.open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        if docker("image", "inspect", tag, check=False).returncode:
            docker("build", "--quiet", "-t", tag, str(BUILD_DIR), timeout=1800)
    return tag


def extract_journal_usage(name: str, provider: str) -> dict[str, int] | None:
    """Read split token counts from Eigent's internal SQLite RunJournal before container removal."""
    cp = docker("cp", f"{name}:/root/.eigent", "-", check=False)
    if cp.returncode != 0 or not cp.stdout:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        with tarfile.open(fileobj=io.BytesIO(cp.stdout), mode="r:*") as tf:
            for member in tf.getmembers():
                base = Path(member.name).name
                if base.startswith("run-journal.sqlite3") and member.isfile():
                    src = tf.extractfile(member)
                    if src is not None:
                        (Path(tmp) / base).write_bytes(src.read())
        db_path = Path(tmp) / "run-journal.sqlite3"
        if not db_path.is_file():
            return None
        with sqlite3.connect(str(db_path)) as conn:
            row = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(prompt_tokens), 0), "
                "COALESCE(SUM(completion_tokens), 0), "
                "COALESCE(SUM(cache_read_tokens), 0), "
                "COALESCE(SUM(cache_write_tokens), 0) "
                "FROM model_invocations"
            ).fetchone()
    if not row or not row[0]:
        return None
    calls, prompt, completion, cache_read, cache_write = (int(x or 0) for x in row)
    cache_total = cache_read + cache_write
    if provider == "anthropic":
        # Anthropic raw usage.input_tokens excludes cache_read and cache_creation tokens.
        uncached_input = prompt
        total_input = prompt + cache_total
    else:
        uncached_input = max(0, prompt - cache_total)
        total_input = max(prompt, cache_total)
    return {
        "invocations": calls,
        "uncached_input_tokens": uncached_input,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "input_tokens": total_input,
        "cache_tokens": cache_total,
        "output_tokens": completion,
    }


def prepare_container(name: str, image: str, session: str) -> None:
    project = sanitize_compose_project(session)
    ids = docker(
        "ps", "--filter", f"label=com.docker.compose.project={project}",
        "--filter", "label=com.docker.compose.service=main", "--format", "{{.ID}}",
    ).stdout.decode().split()
    if len(ids) != 1:
        raise RuntimeError("Expected one running main container for the Harbor trial")
    main = ids[0]
    networks, mounts = docker(
        "inspect", "-f", "{{json .NetworkSettings.Networks}}\n{{json .Mounts}}", main,
    ).stdout.splitlines()
    networks = json.loads(networks)
    network = f"{project}_default"
    if network not in networks:
        if len(networks) != 1:
            raise RuntimeError("Could not identify the Bayline trial network")
        network = next(iter(networks))
    volume = next((
        m["Name"] for m in json.loads(mounts)
        if m["Destination"] == "/workspace/files" and m["Type"] == "volume"
    ), None)
    if not volume:
        raise RuntimeError("The Harbor main container has no /workspace/files volume")
    docker(
        "create", "--name", name, "--init", "-i", "--network", network,
        "--log-driver", "none", "--mount", f"type=volume,src={volume},dst=/workspace/files",
        image,
    )
    for filename in ("RULES.md", "SITES.md", "vault.json"):
        archive = docker("cp", f"{main}:/workspace/{filename}", "-").stdout
        docker("cp", "-", f"{name}:/workspace", data=archive)


class EigentOptions(AgentOptions):
    """Harbor options for the Eigent sidecar."""

    auto_approve_confirmations: bool = True
    max_tokens: int = Field(default=16384, ge=0, description="Anthropic output token cap; zero uses Eigent's default.")
    error_retries: int = Field(default=3, ge=0)
    retry_base_delay_sec: float = Field(default=15.0, ge=0, allow_inf_nan=False)


class EigentAgent(BaseAgent):
    capabilities: ClassVar[AgentCapabilities] = AgentCapabilities(mcp_servers=True)
    options_model: ClassVar[type[AgentOptions]] = EigentOptions
    options: EigentOptions
    DEFAULT_SETUP_TIMEOUT_SEC = 1800.0

    @staticmethod
    def name() -> str:
        return "eigent"

    def version(self) -> str:
        return REVISION

    def _model(self) -> tuple[str, str, str]:
        provider, _, model = (self.model_name or "").partition("/")
        if provider not in PROVIDERS or not model.strip():
            raise ValueError("Eigent requires an anthropic/<model> or openai/<model> model name")
        variable, _ = PROVIDERS[provider]
        key = self._get_env(variable, f"TRACEROOT_{variable}")
        if not key:
            raise ValueError(f"Eigent requires {variable}")
        return provider, model, key

    def _chat(self, instruction: str, project: str) -> dict:
        provider, model, key = self._model()
        servers = {}
        for server in self.mcp_servers:
            if server.name == "browser":
                continue  # Eigent's browser_agent uses its own CDP browser.
            if server.transport not in ("streamable-http", "sse") or not server.url:
                raise ValueError("Eigent expects HTTP MCP servers")
            if getattr(server, "headers", None):
                raise ValueError("Authenticated MCP servers are unsupported")
            servers[server.name] = {"type": server.transport.replace("-", "_"), "url": server.url}
        chat = {
            "project_id": project, "task_id": project, "question": instruction,
            "email": "benchmark@bayline.example", "timezone": "America/Los_Angeles",
            "space_id": "bayline", "workdir_mode": "direct-write",
            "allow_local_system": True, "browser_port": 9222,
            "cdp_browsers": [{"port": 9222, "endpoint": "http://127.0.0.1:9222"}],
            "installed_mcp": {"mcpServers": servers},
            "model_platform": provider, "model_type": model,
            "api_url": PROVIDERS[provider][1], "api_key": key,
        }
        if provider == "anthropic" and self.options.max_tokens > 0:
            chat["model_config_dict"] = {"max_tokens": self.options.max_tokens}
        return chat

    async def setup(self, environment: BaseEnvironment) -> None:
        self._model()
        self._image = await asyncio.to_thread(ensure_image)

    async def _execute(self, name, payload, trace):
        process = await asyncio.create_subprocess_exec(
            "docker", "start", "-ai", name, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            request = {
                "chat": payload, "auto_approve_confirmations": self.options.auto_approve_confirmations,
                "error_retries": self.options.error_retries,
                "retry_base_delay_sec": self.options.retry_base_delay_sec,
            }
            process.stdin.write(json.dumps(request).encode())
            await process.stdin.drain()
            process.stdin.close()
            last_step = None
            async for line in process.stdout:
                record = json.loads(line)
                if "failure" in record:
                    # Never interpolate arbitrary container output into Harbor's exception log.
                    reason = record["failure"]
                    if reason not in {
                        "Brain rejected a control request", "Brain rejected the chat request",
                        "Brain exited during startup", "Brain stream closed before a terminal event",
                        "Missing human reply recipient", "Brain did not confirm cancellation",
                        "Brain reported error", "Brain reported timeout",
                        "Brain reported budget_not_enough", "Brain reported context_too_long",
                        "ReadTimeout", "TimeoutError", "ConnectError", "RemoteProtocolError",
                    } and not re.fullmatch(r"Brain HTTP [1-5][0-9]{2}", str(reason)):
                        reason = "Unexpected driver failure"
                    raise RuntimeError(f"Eigent: {reason}")
                step = record["step"]
                if step not in STEPS | {"ready", "start", "human_reply", "approval_declined", "approval_granted", "retry"}:
                    raise RuntimeError("Unexpected Eigent driver event")
                last_step = step
                trace["event_counts"][step] += 1
                agent = record.get("agent")
                if step == "activate_agent" and agent in AGENTS:
                    trace["active_agents"][agent] += 1
                if step == "request_usage":
                    trace["reported_tokens"] += record.get("tokens", 0)
            if await process.wait() or last_step not in ("end", "wait_confirm"):
                raise RuntimeError("Eigent exited without completing the chat")
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()

    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        project = str(uuid.uuid4())
        name = f"bayline-eigent-{project}"
        payload = self._chat(instruction, project)
        trace = {
            "revision": REVISION, "event_counts": Counter(), "active_agents": Counter(),
            "reported_tokens": 0, "mcp_servers": list(payload["installed_mcp"]["mcpServers"]),
            "completed": False,
        }
        started = time.monotonic()
        # Wait for creation/copy to settle if Harbor cancels setup partway through.
        prepare = asyncio.create_task(asyncio.to_thread(
            prepare_container, name, self._image, environment.session_id,
        ))
        try:
            await asyncio.shield(prepare)
            await self._execute(name, payload, trace)
            trace["completed"] = True
        finally:
            journal_usage = None
            try:
                await asyncio.gather(prepare, return_exceptions=True)
                try:
                    provider, _, _ = self._model()
                    journal_usage = await asyncio.to_thread(extract_journal_usage, name, provider)
                except Exception:
                    journal_usage = None
                await asyncio.to_thread(docker, "rm", "-f", name)
            finally:
                trace["elapsed_sec"] = round(time.monotonic() - started, 3)
                if journal_usage:
                    trace["usage"] = journal_usage
                    context.n_input_tokens = journal_usage["input_tokens"]
                    context.n_cache_tokens = journal_usage["cache_tokens"]
                    context.n_output_tokens = journal_usage["output_tokens"]
                    context.cost_usd = estimate_cost_usd(
                        self.model_name,
                        uncached_input=journal_usage["uncached_input_tokens"],
                        cache_read=journal_usage["cache_read_tokens"],
                        cache_write=journal_usage["cache_write_tokens"],
                        output=journal_usage["output_tokens"],
                    )
                    if context.cost_usd is not None:
                        trace["cost_usd"] = context.cost_usd
                self.logs_dir.mkdir(exist_ok=True, parents=True)
                (self.logs_dir / "eigent_trace.json").write_text(json.dumps(trace, indent=2) + "\n")
                context.metadata = trace
