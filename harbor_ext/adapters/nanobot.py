"""Harbor installed-agent adapter for nanobot (HKUDS/nanobot, PyPI `nanobot-ai`).

Usage with PYTHONPATH=<repo root>:
  harbor run ... -a harbor_ext.adapters.nanobot:Nanobot -m anthropic/claude-sonnet-5-5
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import replace
import inspect
import json
from pathlib import Path
import re
import shlex
import uuid
from typing import Any, override

from pydantic import Field

NANOBOT_DEFAULT_VERSION = "0.4.2"
NANOBOT_SETUP_TIMEOUT_SEC = 600.0
NANOBOT_PYTHON_VERSION = "3.12"
NANOBOT_SESSION_ID = "harbor:main"
NANOBOT_RUNTIME_DIR = "/tmp/nanobot"
NANOBOT_CONFIG_PATH = f"{NANOBOT_RUNTIME_DIR}/config.json"
NANOBOT_SESSION_EXPORT_FILENAME = "nanobot-session.json"
NANOBOT_MODEL_ERROR_PLACEHOLDER = "[Assistant reply unavailable due to model error.]"

# Exempt Docker Compose bridge subnets, CGNAT, loopback, and IPv6 ULA ranges from
# nanobot's built-in SSRF filter while keeping link-local metadata (169.254.0.0/16) blocked.
DEFAULT_SSRF_WHITELIST: tuple[str, ...] = (
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "100.64.0.0/10",
    "127.0.0.0/8",
    "::1/128",
    "fc00::/7",
)

# Maps Harbor provider prefix -> (nanobot providers.<key>, candidate API key env vars, candidate base URL env vars).
_PROVIDER_SPECS: dict[str, tuple[str, list[str], list[str]]] = {
    "anthropic": (
        "anthropic",
        ["ANTHROPIC_API_KEY"],
        ["ANTHROPIC_BASE_URL", "ANTHROPIC_API_BASE"],
    ),
    "openai": (
        "openai",
        ["OPENAI_API_KEY"],
        ["OPENAI_BASE_URL", "OPENAI_API_BASE"],
    ),
    "openrouter": (
        "openrouter",
        ["OPENROUTER_API_KEY"],
        ["OPENROUTER_BASE_URL", "OPENROUTER_API_BASE"],
    ),
    "gemini": (
        "gemini",
        ["GEMINI_API_KEY", "GOOGLE_API_KEY"],
        ["GEMINI_API_BASE", "GOOGLE_BASE_URL"],
    ),
    "google": (
        "gemini",
        ["GEMINI_API_KEY", "GOOGLE_API_KEY"],
        ["GEMINI_API_BASE", "GOOGLE_BASE_URL"],
    ),
    "deepseek": (
        "deepseek",
        ["DEEPSEEK_API_KEY"],
        ["DEEPSEEK_BASE_URL", "DEEPSEEK_API_BASE"],
    ),
    "groq": (
        "groq",
        ["GROQ_API_KEY"],
        ["GROQ_BASE_URL", "GROQ_API_BASE"],
    ),
    "mistral": (
        "mistral",
        ["MISTRAL_API_KEY"],
        ["MISTRAL_BASE_URL", "MISTRAL_API_BASE"],
    ),
    "moonshot": (
        "moonshot",
        ["MOONSHOT_API_KEY"],
        ["MOONSHOT_API_BASE"],
    ),
    "minimax": (
        "minimax",
        ["MINIMAX_API_KEY"],
        ["MINIMAX_BASE_URL", "MINIMAX_API_BASE"],
    ),
    "nvidia": (
        "nvidia",
        ["NVIDIA_NIM_API_KEY", "NVIDIA_API_KEY"],
        ["NVIDIA_BASE_URL"],
    ),
    "zai": (
        "zhipu",
        ["ZAI_API_KEY", "GLM_API_KEY"],
        ["GLM_BASE_URL"],
    ),
    "zhipu": (
        "zhipu",
        ["ZAI_API_KEY", "GLM_API_KEY"],
        ["GLM_BASE_URL"],
    ),
}


def _deep_merge(base: dict[str, Any], patch: Mapping[str, Any]) -> dict[str, Any]:
    for key, value in patch.items():
        if isinstance(value, Mapping) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value)
        else:
            base[key] = deepcopy(value)
    return base


def parse_nanobot_version(stdout: str) -> str:
    """Extract semver string from `nanobot --version` output (e.g. `🐈 nanobot v0.4.2`)."""
    match = re.search(r"v?(\d+\.\d+\.\S+)", stdout)
    return match.group(1) if match else stdout.strip()


def resolve_nanobot_provider_prefix(
    model_name: str,
    *,
    skip_model_parsing: bool = False,
) -> tuple[str | None, str]:
    """Split `provider/model_id` for known nanobot providers without invoking LiteLLM."""
    if not skip_model_parsing and "/" in model_name:
        prefix, _, model_id = model_name.partition("/")
        raw_prefix = prefix.strip().lower()
        normalized = raw_prefix.replace("-", "_")
        if normalized in _PROVIDER_SPECS and model_id:
            return normalized, model_id
        if raw_prefix in _PROVIDER_SPECS and model_id:
            return raw_prefix, model_id
    return None, model_name


def mcp_server_to_nanobot(
    server: Any,
    *,
    tool_timeout: int = 60,
) -> dict[str, Any]:
    """Convert a Harbor MCPServerConfig (or mapping) to nanobot's `tools.mcpServers.<name>` entry.

    Harbor uses kebab-case `"streamable-http"` whereas nanobot's Pydantic schema requires
    camelCase `"streamableHttp"`.
    """
    get = server.get if isinstance(server, Mapping) else lambda k, d=None: getattr(server, k, d)
    transport = get("transport", "sse")
    if transport == "stdio":
        return {
            "type": "stdio",
            "command": get("command") or "",
            "args": list(get("args") or []),
            "toolTimeout": tool_timeout,
        }
    transport_type = "sse" if transport == "sse" else "streamableHttp"
    entry: dict[str, Any] = {
        "type": transport_type,
        "url": get("url") or "",
        "toolTimeout": tool_timeout,
    }
    headers = get("headers")
    if headers:
        entry["headers"] = dict(headers)
    return entry


def build_nanobot_config_dict(
    *,
    model_name: str,
    api_key_env_name: str,
    mcp_servers: Iterable[Any] = (),
    workspace_dir: str = "/workspace",
    max_tool_iterations: int = 200,
    mcp_tool_timeout: int = 60,
    execution_base_url: str | None = None,
    reasoning_effort: str | None = None,
    disable_web_search: bool = False,
    skip_model_parsing: bool = False,
    anthropic_custom_api: bool = False,
    config_overlay: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Construct nanobot's runtime `config.json` dictionary."""
    if not model_name:
        raise ValueError("Model name must be specified (e.g. anthropic/claude-sonnet-5-5)")

    provider_prefix, _ = resolve_nanobot_provider_prefix(
        model_name, skip_model_parsing=skip_model_parsing
    )
    spec_entry = _PROVIDER_SPECS.get(provider_prefix or "")
    nanobot_provider = spec_entry[0] if spec_entry is not None else "custom"

    defaults_cfg: dict[str, Any] = {
        "workspace": workspace_dir,
        "model": model_name,
        "provider": nanobot_provider,
        "maxToolIterations": max_tool_iterations,
        "dream": {"enabled": False},
    }
    if reasoning_effort is not None:
        defaults_cfg["reasoningEffort"] = reasoning_effort

    provider_cfg: dict[str, Any] = {
        "apiKey": f"${{{api_key_env_name}}}",
    }
    if execution_base_url:
        provider_cfg["apiBase"] = execution_base_url
    if nanobot_provider == "custom" and anthropic_custom_api:
        provider_cfg["api"] = {
            "supportedApis": ["anthropic_messages"],
            "preferredApi": "anthropic_messages",
        }

    mcp_servers_cfg: dict[str, dict[str, Any]] = {}
    for server in mcp_servers:
        name = server["name"] if isinstance(server, Mapping) else server.name
        mcp_servers_cfg[str(name)] = mcp_server_to_nanobot(
            server, tool_timeout=mcp_tool_timeout
        )

    cfg: dict[str, Any] = {
        "agents": {"defaults": defaults_cfg},
        "gateway": {"heartbeat": {"enabled": False}},
        "providers": {nanobot_provider: provider_cfg},
        "tools": {
            "restrictToWorkspace": False,
            "ssrfWhitelist": list(DEFAULT_SSRF_WHITELIST),
            "exec": {
                "enable": True,
                "allowedEnvKeys": ["PATH"],
            },
            "web": {
                "enable": not disable_web_search,
                "fetch": {"useJinaReader": False},
            },
            "mcpServers": mcp_servers_cfg,
        },
    }

    if config_overlay:
        _deep_merge(cfg, config_overlay)

    return cfg


def build_nanobot_install_command(
    version: str | None = NANOBOT_DEFAULT_VERSION,
    *,
    python_version: str = NANOBOT_PYTHON_VERSION,
) -> str:
    """Build the container shell command that installs a pinned `nanobot-ai` release."""
    version_spec = f"=={version}" if version else ""
    python_ver = shlex.quote(python_version)
    pkg_spec = shlex.quote(f"nanobot-ai{version_spec}")
    return (
        "set -euo pipefail; "
        "if ! command -v uv >/dev/null 2>&1; then "
        "curl -LsSf https://astral.sh/uv/install.sh | sh; "
        "fi && "
        'if [ -f "$HOME/.local/bin/env" ]; then . "$HOME/.local/bin/env"; fi && '
        'export PATH="$HOME/.local/bin:$PATH" && '
        f"uv tool install --python {python_ver} {pkg_spec} && "
        "mkdir -p /tmp/nanobot && "
        '([ -w "${HOME:-}" ] || export HOME=/tmp/nanobot) && '
        "nanobot --version"
    )


def build_nanobot_run_command(
    *,
    config_path: str = NANOBOT_CONFIG_PATH,
    workspace_dir: str = "/workspace",
    session_id: str = NANOBOT_SESSION_ID,
) -> str:
    """Build the non-interactive one-shot `nanobot agent` shell command."""
    workspace = shlex.quote(workspace_dir)
    quoted_cfg = shlex.quote(config_path)
    quoted_session = shlex.quote(session_id)
    return (
        'export PATH="$HOME/.local/bin:$PATH" && '
        "mkdir -p /logs/agent /tmp/nanobot && "
        '([ -w "${HOME:-}" ] || export HOME=/tmp/nanobot) && '
        "nanobot --home /tmp/nanobot agent "
        "--classic --no-markdown --logs "
        f"--config {quoted_cfg} "
        f"--workspace {workspace} "
        f"--session {quoted_session} "
        '-m "$_HARBOR_NANOBOT_INSTRUCTION" '
        "2>&1 </dev/null | stdbuf -oL tee /logs/agent/nanobot.txt"
    )


def _export_nanobot_session_in_container(
    sessions_root_str: str = "/tmp/nanobot/sessions",
    out_path_str: str = "/logs/agent/nanobot-session.json",
) -> None:
    """Stdlib-only helper executed inside the container to export SQLite session state."""
    import json
    from pathlib import Path
    import sqlite3

    sessions_root = Path(sessions_root_str)
    out_path = Path(out_path_str)
    if not sessions_root.is_dir():
        return
    candidates = sorted(
        (p for p in sessions_root.rglob("sessions.sqlite3") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        return
    db_path = candidates[0]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT key, metadata FROM sessions WHERE key = ? ORDER BY updated_at DESC LIMIT 1",
            ("harbor:main",),
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT key, metadata FROM sessions ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()
        if row is None:
            return
        session_key = row["key"]
        metadata = json.loads(row["metadata"]) if row["metadata"] else {}
        messages = [
            json.loads(msg_row["record"])
            for msg_row in conn.execute(
                "SELECT record FROM messages WHERE session_key = ? ORDER BY position",
                (session_key,),
            )
        ]
        out_path.write_text(
            json.dumps(
                {
                    "session_id": session_key,
                    "metadata": metadata,
                    "messages": messages,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        asst = [
            m for m in messages if isinstance(m, dict) and m.get("role") == "assistant"
        ]
        err_marker = "[Assistant reply unavailable due to model error.]"
        if asst and all(
            m.get("content") == err_marker and not m.get("tool_calls") for m in asst
        ):
            print("NANOBOT_SILENT_MODEL_ERROR=1")
    finally:
        conn.close()


def is_nanobot_silent_model_error(session_payload: Mapping[str, Any] | None) -> bool:
    """Detect nanobot's exit-0 failure mode where every assistant turn is a model-error placeholder."""
    if not isinstance(session_payload, Mapping):
        return False
    messages = session_payload.get("messages")
    if not isinstance(messages, list) or not messages:
        return False
    assistant_msgs = [
        m for m in messages if isinstance(m, Mapping) and m.get("role") == "assistant"
    ]
    return bool(assistant_msgs) and all(
        m.get("content") == NANOBOT_MODEL_ERROR_PLACEHOLDER and not m.get("tool_calls")
        for m in assistant_msgs
    )


def _normalize_text_content(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, Mapping):
                if item.get("type") == "text" and isinstance(item.get("text"), str):
                    parts.append(item["text"])
                else:
                    parts.append(json.dumps(dict(item), ensure_ascii=False))
            else:
                parts.append(str(item))
        return "\n".join(p for p in parts if p)
    return str(content)


def convert_nanobot_session_to_atif_dict(
    session_payload: Mapping[str, Any],
    *,
    agent_version: str,
    model_name: str | None,
    session_id: str | None = None,
) -> dict[str, Any] | None:
    """Convert exported nanobot SQLite session JSON into an ATIF-v1.7 dictionary."""
    messages = session_payload.get("messages")
    if not isinstance(messages, list) or not messages:
        return None

    steps: list[dict[str, Any]] = []
    step_id = 1
    i = 0
    while i < len(messages):
        msg = messages[i]
        if not isinstance(msg, Mapping):
            i += 1
            continue
        role = msg.get("role")
        ts = msg.get("timestamp") if isinstance(msg.get("timestamp"), str) else None

        if role == "user":
            text = _normalize_text_content(msg.get("content"))
            if text:
                step: dict[str, Any] = {
                    "step_id": step_id,
                    "source": "user",
                    "message": text,
                }
                if ts:
                    step["timestamp"] = ts
                steps.append(step)
                step_id += 1
            i += 1
            continue

        if role == "assistant":
            text = _normalize_text_content(msg.get("content"))
            raw_reasoning = msg.get("reasoning_content")
            reasoning = (
                raw_reasoning
                if isinstance(raw_reasoning, str) and raw_reasoning.strip()
                else None
            )
            raw_tool_calls = msg.get("tool_calls") or []
            tool_calls: list[dict[str, Any]] = []
            for tc in raw_tool_calls:
                if not isinstance(tc, Mapping):
                    continue
                func = tc.get("function") or {}
                raw_args = func.get("arguments", "{}") if isinstance(func, Mapping) else "{}"
                if isinstance(raw_args, str):
                    try:
                        parsed_args = json.loads(raw_args) if raw_args.strip() else {}
                    except json.JSONDecodeError:
                        parsed_args = {"raw": raw_args}
                elif isinstance(raw_args, Mapping):
                    parsed_args = dict(raw_args)
                else:
                    parsed_args = {}
                func_name = func.get("name") if isinstance(func, Mapping) else None
                tool_calls.append(
                    {
                        "tool_call_id": str(tc.get("id") or f"call_{step_id}_{len(tool_calls) + 1}"),
                        "function_name": str(func_name or "unknown"),
                        "arguments": parsed_args if isinstance(parsed_args, dict) else {"value": parsed_args},
                    }
                )

            obs_results: list[dict[str, Any]] = []
            while (
                i + 1 < len(messages)
                and isinstance(messages[i + 1], Mapping)
                and messages[i + 1].get("role") == "tool"
            ):
                i += 1
                tool_msg = messages[i]
                tool_text = _normalize_text_content(tool_msg.get("content"))
                obs_entry: dict[str, Any] = {}
                if tool_msg.get("tool_call_id"):
                    obs_entry["source_call_id"] = str(tool_msg["tool_call_id"])
                if tool_text:
                    obs_entry["content"] = tool_text
                obs_results.append(obs_entry)

            if text or tool_calls or reasoning:
                agent_step: dict[str, Any] = {
                    "step_id": step_id,
                    "source": "agent",
                    "message": text or "[tool call]",
                }
                if ts:
                    agent_step["timestamp"] = ts
                if model_name:
                    agent_step["model_name"] = model_name
                if reasoning:
                    agent_step["reasoning_content"] = reasoning
                if tool_calls:
                    agent_step["tool_calls"] = tool_calls
                if obs_results:
                    agent_step["observation"] = {"results": obs_results}
                steps.append(agent_step)
                step_id += 1
            i += 1
            continue

        i += 1

    if not steps:
        return None

    metadata = session_payload.get("metadata")
    last_usage = metadata.get("_last_usage") if isinstance(metadata, Mapping) else None
    final_metrics: dict[str, Any] = {"total_steps": len(steps)}
    if isinstance(last_usage, Mapping):
        inp = int(last_usage.get("input_tokens") or 0)
        out = int(last_usage.get("output_tokens") or 0)
        cr = int(last_usage.get("cache_read_tokens") or 0)
        if inp:
            final_metrics["total_prompt_tokens"] = inp
        if out:
            final_metrics["total_completion_tokens"] = out
        if cr:
            final_metrics["total_cached_tokens"] = cr

    resolved_session_id = (
        session_id
        or (str(session_payload.get("session_id")) if session_payload.get("session_id") else None)
        or str(uuid.uuid4())
    )
    agent_info: dict[str, Any] = {
        "name": "nanobot",
        "version": agent_version or "unknown",
    }
    if model_name:
        agent_info["model_name"] = model_name

    return {
        "schema_version": "ATIF-v1.7",
        "session_id": resolved_session_id,
        "agent": agent_info,
        "steps": steps,
        "final_metrics": final_metrics,
    }


try:
    from harbor.agents.agent_auth_resolution import (
        ModelConnectionSpec,
        ProviderAccess,
        parse_model_name,
        require_model_api_key,
        with_api_key_destination,
    )
    from harbor.agents.capabilities import AgentCapabilities
    from harbor.agents.installed.base import BaseInstalledAgent, with_prompt_template
    from harbor.agents.options import InstalledAgentOptions
    from harbor.environments.base import BaseEnvironment
    from harbor.models.agent.context import AgentContext
    from harbor.models.model_api_format import ModelApiFormat
    from harbor.models.trajectories import Trajectory

    _HARBOR_AVAILABLE = True
except ModuleNotFoundError:  # pragma: no cover - pure unit tests without harbor installed
    _HARBOR_AVAILABLE = False


if _HARBOR_AVAILABLE:

    class NanobotOptions(InstalledAgentOptions):
        version: str | None = Field(
            default=NANOBOT_DEFAULT_VERSION,
            description="nanobot-ai PyPI version to install.",
        )
        max_tool_iterations: int = Field(
            default=200,
            ge=1,
            description="Maximum tool-calling iterations per turn.",
        )
        mcp_tool_timeout: int = Field(
            default=60,
            ge=1,
            description="Timeout in seconds for individual MCP tool calls.",
        )
        workspace_dir: str = Field(
            default="/workspace",
            description="Workspace directory inside the task container.",
        )

    class Nanobot(BaseInstalledAgent):
        """Harbor installed-agent adapter for HKUDS/nanobot (`nanobot-ai`)."""

        DEFAULT_SETUP_TIMEOUT_SEC = NANOBOT_SETUP_TIMEOUT_SEC

        capabilities = AgentCapabilities(
            base_url=True,
            reasoning_effort=True,
            atif=True,
            native_config=True,
            native_web_tools=True,
            skills=True,
            mcp_servers=True,
            mcp_http_headers=True,
        )

        MODEL_CONNECTION = ModelConnectionSpec(
            supported_api_formats=[
                ModelApiFormat.ANTHROPIC_MESSAGES,
                ModelApiFormat.OPENAI_CHAT_COMPLETIONS,
                ModelApiFormat.OPENAI_RESPONSES,
            ],
            base_url_destination_names={"default": None},
            agent_provider_access=ProviderAccess(
                api_key_candidate_names=["ANTHROPIC_API_KEY", "OPENAI_API_KEY"],
                base_url_candidate_names=["ANTHROPIC_BASE_URL", "OPENAI_BASE_URL"],
            ),
        )

        options_model = NanobotOptions
        options: NanobotOptions

        def __init__(
            self,
            logs_dir: Path,
            prompt_template_path: Path | str | None = None,
            version: str | None = None,
            extra_env: dict[str, str] | None = None,
            *args: Any,
            **kwargs: Any,
        ) -> None:
            super().__init__(
                logs_dir,
                prompt_template_path=prompt_template_path,
                version=version if version is not None else NANOBOT_DEFAULT_VERSION,
                extra_env=extra_env,
                *args,
                **kwargs,
            )

        @staticmethod
        @override
        def name() -> str:
            return "nanobot"

        @classmethod
        @override
        def check_model_credentials(cls, connection, *, kwargs, env, explicit_env=None) -> None:
            require_model_api_key(connection, cls.name(), allow_empty=True)

        @staticmethod
        @override
        def _parse_model_name_for_connection(
            model_name: str, *, skip_model_parsing: bool = False
        ) -> tuple[str | None, str]:
            provider, model_id = resolve_nanobot_provider_prefix(
                model_name, skip_model_parsing=skip_model_parsing
            )
            if provider is not None:
                return provider, model_id
            return parse_model_name(model_name, skip_model_parsing=skip_model_parsing)

        @classmethod
        @override
        def resolve_model_connection_config(
            cls, model_name: str | None, resolve_env, **connection_kwargs
        ):
            if not model_name:
                raise ValueError("Model name must be specified (e.g. anthropic/claude-sonnet-5-5)")
            provider, _ = cls._parse_model_name_for_connection(
                model_name,
                skip_model_parsing=connection_kwargs.get("skip_model_parsing", False),
            )
            spec_entry = _PROVIDER_SPECS.get(provider or "")
            if spec_entry is not None:
                _, key_candidates, url_candidates = spec_entry
                dest_key = key_candidates[0]
            else:
                api_fmt = connection_kwargs.get("model_api_format")
                if api_fmt == ModelApiFormat.ANTHROPIC_MESSAGES:
                    key_candidates = ["ANTHROPIC_API_KEY"]
                    url_candidates = ["ANTHROPIC_BASE_URL", "ANTHROPIC_API_BASE"]
                    dest_key = "ANTHROPIC_API_KEY"
                else:
                    key_candidates = ["OPENAI_API_KEY"]
                    url_candidates = ["OPENAI_BASE_URL", "OPENAI_API_BASE"]
                    dest_key = "OPENAI_API_KEY"

            connection_kwargs["spec"] = replace(
                cls.MODEL_CONNECTION,
                agent_provider_access=ProviderAccess(
                    api_key_candidate_names=list(key_candidates),
                    base_url_candidate_names=list(url_candidates),
                ),
            )
            access = super().resolve_model_connection_config(
                model_name, resolve_env, **connection_kwargs
            )
            if access.api_key is not None:
                access = with_api_key_destination(access, dest_key)
            return access

        @override
        def get_version_command(self) -> str | None:
            return (
                'export PATH="$HOME/.local/bin:$PATH"; '
                '[ -w "${HOME:-}" ] || export HOME=/tmp/nanobot; '
                "nanobot --version"
            )

        @override
        def parse_version(self, stdout: str) -> str:
            return parse_nanobot_version(stdout)

        @override
        async def install(self, environment: BaseEnvironment) -> None:
            if await self.is_requested_version_installed(environment):
                return

            await self.ensure_system_dependencies(
                environment,
                ("curl", "bash", "git", "ripgrep"),
            )
            target_version = self._version or NANOBOT_DEFAULT_VERSION
            await self.exec_as_agent(
                environment,
                command=build_nanobot_install_command(target_version),
            )

        def build_nanobot_config(
            self,
            *,
            api_key_env_name: str,
            execution_base_url: str | None = None,
        ) -> dict[str, Any]:
            extra_cfg = self.config_source
            if isinstance(extra_cfg, Path):
                extra_cfg = json.loads(extra_cfg.read_text(encoding="utf-8"))
            return build_nanobot_config_dict(
                model_name=self.model_name or "",
                api_key_env_name=api_key_env_name,
                mcp_servers=self.mcp_servers,
                workspace_dir=self.options.workspace_dir,
                max_tool_iterations=self.options.max_tool_iterations,
                mcp_tool_timeout=self.options.mcp_tool_timeout,
                execution_base_url=execution_base_url,
                reasoning_effort=self.options.reasoning_effort,
                disable_web_search=self.options.disable_web_search,
                skip_model_parsing=self.skip_model_parsing,
                anthropic_custom_api=(
                    self._model_api_format == ModelApiFormat.ANTHROPIC_MESSAGES
                ),
                config_overlay=extra_cfg if isinstance(extra_cfg, Mapping) else None,
            )

        def build_run_command(
            self,
            *,
            config_path: str = NANOBOT_CONFIG_PATH,
            session_id: str = NANOBOT_SESSION_ID,
        ) -> str:
            return build_nanobot_run_command(
                config_path=config_path,
                workspace_dir=self.options.workspace_dir,
                session_id=session_id,
            )

        def _build_register_skills_command(self) -> str | None:
            if not self.skills_dir:
                return None
            target = f"{self.options.workspace_dir.rstrip('/')}/skills"
            return (
                f"mkdir -p {shlex.quote(target)} && "
                f"cp -r {shlex.quote(self.skills_dir)}/* {shlex.quote(target)}/ 2>/dev/null || true"
            )

        @staticmethod
        def _build_export_session_command() -> str:
            src = inspect.getsource(_export_nanobot_session_in_container)
            script = f"{src}\n_export_nanobot_session_in_container()\n"
            return f"python3 -c {shlex.quote(script)} || true"

        @override
        def populate_context_post_run(self, context: AgentContext) -> None:
            session_path = self.logs_dir / NANOBOT_SESSION_EXPORT_FILENAME
            if not session_path.is_file():
                return
            try:
                payload = json.loads(session_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                self.logger.debug("Failed to read nanobot session export: %s", exc)
                return

            atif_dict = convert_nanobot_session_to_atif_dict(
                payload,
                agent_version=self.version() or NANOBOT_DEFAULT_VERSION,
                model_name=self.model_name,
                session_id=self.session_id,
            )
            if atif_dict is None:
                return

            trajectory = Trajectory.model_validate(atif_dict)
            try:
                (self.logs_dir / "trajectory.json").write_text(
                    json.dumps(trajectory.to_json_dict(), indent=2),
                    encoding="utf-8",
                )
            except OSError as exc:
                self.logger.debug("Failed to write nanobot ATIF trajectory: %s", exc)

            if trajectory.final_metrics:
                fm = trajectory.final_metrics
                context.n_input_tokens = fm.total_prompt_tokens or 0
                context.n_output_tokens = fm.total_completion_tokens or 0
                context.n_cache_tokens = fm.total_cached_tokens or 0
                if fm.total_cost_usd is not None:
                    context.cost_usd = fm.total_cost_usd
                else:
                    from harbor_ext.pricing import estimate_cost_usd

                    lu = ((payload.get("metadata") if isinstance(payload, Mapping) else None) or {}).get("_last_usage") or {}
                    cr = int(lu.get("cache_read_tokens") or 0)
                    cw = int(lu.get("cache_write_tokens") or 0)
                    tot_in = int(context.n_input_tokens or 0)
                    if cr or cw:
                        context.n_cache_tokens = cr + cw
                        uncached = max(0, tot_in - cr - cw)
                    else:
                        cr = int(context.n_cache_tokens or 0)
                        uncached = max(0, tot_in - cr)
                    context.cost_usd = estimate_cost_usd(
                        self.model_name,
                        uncached_input=uncached,
                        cache_read=cr,
                        cache_write=cw,
                        output=int(context.n_output_tokens or 0),
                    )

        @with_prompt_template
        async def run(
            self,
            instruction: str,
            environment: BaseEnvironment,
            context: AgentContext,
        ) -> None:
            if not self.model_name:
                raise ValueError("Model name must be specified (e.g. anthropic/claude-sonnet-5-5)")

            access = self.model_connection
            api_key_env_name = access.api_key_destination_name or "ANTHROPIC_API_KEY"
            if access.api_key is None:
                raise ValueError(
                    f"No API key found for model '{self.model_name}'; set {api_key_env_name}."
                )

            env: dict[str, str] = {
                **access.env,
                **self.mcp_header_env.env,
                "_HARBOR_NANOBOT_INSTRUCTION": instruction,
            }
            if api_key_env_name not in env:
                env[api_key_env_name] = access.api_key

            execution_base_url = (
                access.user_supplied_base_url
                if _PROVIDER_SPECS.get(access.provider or "") is not None
                else access.execution_base_url
            )
            config_dict = self.build_nanobot_config(
                api_key_env_name=api_key_env_name,
                execution_base_url=execution_base_url,
            )
            config_json = json.dumps(config_dict, indent=2) + "\n"

            try:
                self.logs_dir.mkdir(parents=True, exist_ok=True)
                (self.logs_dir / "nanobot.config.json").write_text(config_json, encoding="utf-8")
                (self.logs_dir / "instruction.txt").write_text(instruction, encoding="utf-8")
            except OSError:
                pass

            marker = f"NANOBOT_CFG_EOF_{uuid.uuid4().hex[:8]}"
            await self.exec_as_agent(
                environment,
                command=(
                    f"mkdir -p {shlex.quote(NANOBOT_RUNTIME_DIR)} /logs/agent && "
                    f"cat > {shlex.quote(NANOBOT_CONFIG_PATH)} << '{marker}'\n"
                    f"{config_json}"
                    f"{marker}\n"
                    f"chmod 600 {shlex.quote(NANOBOT_CONFIG_PATH)}"
                ),
                env=env,
                timeout_sec=15,
            )

            skills_cmd = self._build_register_skills_command()
            if skills_cmd:
                await self.exec_as_agent(environment, command=skills_cmd, env=env, timeout_sec=15)

            run_cmd = self.build_run_command()
            run_result = None
            export_result = None
            try:
                run_result = await self.exec_as_agent(
                    environment,
                    command=run_cmd,
                    env=env,
                    cwd=self.options.workspace_dir,
                )
            finally:
                try:
                    export_result = await self.exec_as_agent(
                        environment,
                        command=self._build_export_session_command(),
                        timeout_sec=30,
                    )
                except Exception:
                    pass

            # nanobot exits 0 even when the model API returns a hard 401/404/429/500
            # error; surface terminal model failures to Harbor's error classifier.
            if (
                run_result is not None
                and export_result is not None
                and "NANOBOT_SILENT_MODEL_ERROR=1" in (export_result.stdout or "")
            ):
                failed = type(
                    "ExecResult",
                    (),
                    {
                        "return_code": 1,
                        "stdout": run_result.stdout or "",
                        "stderr": getattr(run_result, "stderr", "") or "",
                    },
                )()
                raise self._classify_exec_error(run_cmd, failed)

    NanobotAdapter = Nanobot
else:  # pragma: no cover
    Nanobot = None  # type: ignore[assignment,misc]
    NanobotAdapter = None  # type: ignore[assignment,misc]
