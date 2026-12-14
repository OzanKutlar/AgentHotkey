"""Lightweight loopback HTTP daemon for AgentHotkey (zero external server dependencies)."""

from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import threading
from typing import Any

from agenthotkey import __version__
from agenthotkey.agent_engine import AgentEngine
from agenthotkey.config import AgentHotkeyConfig
from agenthotkey.desktop_tools import DesktopToolbox, enable_dpi_awareness

LOGGER = logging.getLogger("agenthotkey.daemon")
MAX_BODY_BYTES = 1_048_576
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class AgentHotkeyHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], engine: AgentEngine, config: AgentHotkeyConfig) -> None:
        self.engine = engine
        self.config = config
        super().__init__(server_address, AgentHotkeyRequestHandler)


class AgentHotkeyRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        LOGGER.info("%s - %s", self.address_string(), fmt % args)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/health":
            cfg = self.server.config  # type: ignore[attr-defined]
            self._send_json(HTTPStatus.OK, {
                "ok": True,
                "version": __version__,
                "llm_base_url": cfg.llm_base_url,
                "llm_model": cfg.llm_model,
                "auto_approve": cfg.auto_approve,
            })
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown route: {path}"})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/v1/shutdown":
            self._send_json(HTTPStatus.OK, {"ok": True, "status": "shutting_down"})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return

        body = self._read_json_body()
        if body is None:
            return

        engine: AgentEngine = self.server.engine  # type: ignore[attr-defined]
        if path == "/v1/agent":
            self._handle_agent(engine, body)
            return
        if path == "/v1/agent/confirm":
            self._handle_confirm(engine, body)
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown route: {path}"})

    def _handle_agent(self, engine: AgentEngine, body: dict[str, Any]) -> None:
        try:
            result = engine.run_turn(
                prompt=str(body.get("prompt", "")),
                session_id=body.get("session_id"),
                auto_approve=body.get("auto_approve"),
                window_hint=str(body.get("window_hint", "") or ""),
                llm_base_url=str(body.get("llm_base_url", "") or ""),
                llm_model=str(body.get("llm_model", "") or ""),
                llm_api_key=str(body.get("llm_api_key", "") or ""),
            )
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        except Exception as exc:
            LOGGER.exception("Agent execution failed")
            self._send_json(HTTPStatus.BAD_GATEWAY, {"ok": False, "error": str(exc)})
            return
        self._send_json(HTTPStatus.OK, {"ok": True, **result.to_dict()})

    def _handle_confirm(self, engine: AgentEngine, body: dict[str, Any]) -> None:
        try:
            result = engine.confirm_tool(
                session_id=str(body.get("session_id", "")),
                confirmation_id=str(body.get("confirmation_id", "")),
                approved=bool(body.get("approved", False)),
                rejection_reason=str(body.get("rejection_reason", "") or ""),
            )
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        except Exception as exc:
            LOGGER.exception("Agent confirmation failed")
            self._send_json(HTTPStatus.BAD_GATEWAY, {"ok": False, "error": str(exc)})
            return
        self._send_json(HTTPStatus.OK, {"ok": True, **result.to_dict()})

    def _read_json_body(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid Content-Length header"})
            return None
        if length < 0 or length > MAX_BODY_BYTES:
            self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"ok": False, "error": "Request body too large"})
            return None
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Invalid JSON body: {exc}"})
            return None
        if not isinstance(parsed, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "JSON body must be an object"})
            return None
        return parsed

    def _send_json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def create_daemon_server(
    config: AgentHotkeyConfig,
    engine: AgentEngine | None = None,
) -> AgentHotkeyHTTPServer:
    if config.host not in LOOPBACK_HOSTS:
        LOGGER.warning("Host '%s' is not loopback; forcing 127.0.0.1 for local desktop safety.", config.host)
        bind_host = "127.0.0.1"
    else:
        bind_host = config.host

    if engine is None:
        toolbox = DesktopToolbox(
            ahk_path=config.ahk_path,
            send_mode=config.send_mode,
            human_typing=config.human_typing,
        )
        engine = AgentEngine(config=config, toolbox=toolbox)
    return AgentHotkeyHTTPServer((bind_host, config.port), engine=engine, config=config)


def serve_forever(config: AgentHotkeyConfig) -> None:
    LOGGER.info("DPI awareness: %s", enable_dpi_awareness())
    server = create_daemon_server(config)
    host, port = server.server_address
    LOGGER.info(
        "AgentHotkey daemon v%s listening on http://%s:%d (LLM: %s, model: %s, approve: %s)",
        __version__,
        host,
        port,
        config.llm_base_url,
        config.llm_model,
        config.auto_approve,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        LOGGER.info("AgentHotkey daemon stopped.")
    finally:
        server.server_close()
