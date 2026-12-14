"""Configuration loading for AgentHotkey (config.json + environment variables)."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = REPO_ROOT / "config.json"
VALID_APPROVE_MODES = frozenset({"none", "ui", "all"})
VALID_SEND_MODES = frozenset({"Input", "Event", "Play"})


@dataclass(frozen=True)
class AgentHotkeyConfig:
    llm_base_url: str = "http://127.0.0.1:34501/v1"
    llm_model: str = "llama-server"
    llm_api_key: str = "local"
    enable_thinking: bool = True
    host: str = "127.0.0.1"
    port: int = 18765
    auto_approve: str = "ui"
    send_mode: str = "Input"
    human_typing: bool = False
    ahk_path: str = ""


def normalize_approve_mode(raw: Any, default: str = "ui") -> str:
    clean = str(raw or "").strip().lower()
    if clean == "ask":
        return "none"
    return clean if clean in VALID_APPROVE_MODES else default


def _parse_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("1", "true", "yes", "on"):
            return True
        if lowered in ("0", "false", "no", "off"):
            return False
    return default


def _parse_port(value: Any, default: int = 18765) -> int:
    try:
        port = int(value)
    except (TypeError, ValueError):
        return default
    return port if 1 <= port <= 65535 else default


def _read_json_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def load_config(config_path: Path | None = None) -> AgentHotkeyConfig:
    """Loads configuration from config.json and AGENTHOTKEY_* environment variables."""
    path = config_path if config_path is not None else DEFAULT_CONFIG_PATH
    file_cfg = _read_json_file(path)

    def _pick(key: str, env_key: str, default: Any) -> Any:
        env_val = os.environ.get(env_key)
        if env_val is not None and env_val.strip() != "":
            return env_val.strip()
        if key in file_cfg and file_cfg[key] not in (None, ""):
            return file_cfg[key]
        return default

    llm_base_url = str(_pick("llm_base_url", "AGENTHOTKEY_LLM_URL", "http://127.0.0.1:34501/v1")).rstrip("/")
    llm_model = str(_pick("llm_model", "AGENTHOTKEY_LLM_MODEL", "llama-server")).strip()
    llm_api_key = str(_pick("llm_api_key", "AGENTHOTKEY_LLM_API_KEY", "local")).strip() or "local"
    enable_thinking = _parse_bool(_pick("enable_thinking", "AGENTHOTKEY_ENABLE_THINKING", True), True)
    host = str(_pick("host", "AGENTHOTKEY_HOST", "127.0.0.1")).strip() or "127.0.0.1"
    port = _parse_port(_pick("port", "AGENTHOTKEY_PORT", 18765), 18765)
    auto_approve = normalize_approve_mode(_pick("auto_approve", "AGENTHOTKEY_AUTO_APPROVE", "ui"), "ui")
    raw_send_mode = str(_pick("send_mode", "AGENTHOTKEY_SEND_MODE", "Input")).strip()
    send_mode = raw_send_mode if raw_send_mode in VALID_SEND_MODES else "Input"
    human_typing = _parse_bool(_pick("human_typing", "AGENTHOTKEY_HUMAN_TYPING", False), False)
    ahk_path = str(_pick("ahk_path", "AGENTHOTKEY_AHK_PATH", "")).strip()

    return AgentHotkeyConfig(
        llm_base_url=llm_base_url,
        llm_model=llm_model,
        llm_api_key=llm_api_key,
        enable_thinking=enable_thinking,
        host=host,
        port=port,
        auto_approve=auto_approve,
        send_mode=send_mode,
        human_typing=human_typing,
        ahk_path=ahk_path,
    )
