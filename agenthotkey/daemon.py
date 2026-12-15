"""Lightweight loopback HTTP daemon for AgentHotkey (zero external server dependencies)."""

from __future__ import annotations

import errno
import http.client
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import threading
import os
import re
import secrets
import socket
from pathlib import Path
from typing import Any

from agenthotkey import __version__
from agenthotkey.agent_engine import AgentEngine
from agenthotkey.config import AgentHotkeyConfig
from agenthotkey.desktop_tools import DesktopToolbox, enable_dpi_awareness

LOGGER = logging.getLogger("agenthotkey.daemon")
MAX_BODY_BYTES = 1_048_576
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def token_path_for_port(port: int) -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "AgentHotkey" / f"daemon-{port}.token"


def _is_addr_in_use(exc: OSError) -> bool:
    return exc.errno == errno.EADDRINUSE or getattr(exc, "winerror", None) == 10048


def _is_port_actively_listening(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


class AgentHotkeyHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], engine: AgentEngine, config: AgentHotkeyConfig) -> None:
        self.engine = engine
        self.config = config
        if server_address[0] == "::1":
            self.address_family = socket.AF_INET6
        self.token = secrets.token_hex(32)
        super().__init__(server_address, AgentHotkeyRequestHandler)

    def server_bind(self) -> None:
        if os.name == "nt" and not self.allow_reuse_address and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def service_actions(self):
        self.engine.expire_idle()

    def publish_token(self):
        dest = token_path_for_port(self.server_port)
        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temp = dest.with_suffix("." + secrets.token_hex(8))
        with os.fdopen(os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as stream:
            stream.write(self.token)
        temp.replace(dest)

    def remove_token(self) -> None:
        dest = token_path_for_port(self.server_port)
        try:
            if dest.is_file() and dest.read_text(encoding="utf-8") == self.token:
                dest.unlink()
        except OSError:
            pass


class AgentHotkeyRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        LOGGER.info("%s - %s", self.address_string(), fmt % args)

    timeout = 10

    def _authorized(self):
        self.close_connection = True
        self.connection.settimeout(10)
        host = self.headers.get("Host", "").lower()
        allowed = {f"{h}:{self.server.server_port}" for h in ("127.0.0.1", "localhost", "[::1]")}
        auth = self.headers.get("Authorization", "")
        if (host not in allowed or "Origin" in self.headers or not auth.isascii()
                or not secrets.compare_digest(auth, "Bearer " + self.server.token)):
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Local authorization required"})
            return False
        return True

    def do_GET(self) -> None:
        if not self._authorized():
            return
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
        if not self._authorized():
            return
        if self.headers.get_content_type() != "application/json" or "Transfer-Encoding" in self.headers:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Expected JSON with Content-Length"})
            return
        path = self.path.split("?", 1)[0]
        if path == "/v1/shutdown":
            self.server.engine.cancel()
            self._send_json(HTTPStatus.OK, {"ok": True, "status": "shutting_down"})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return

        body = self._read_json_body()
        if body is None:
            return

        engine: AgentEngine = self.server.engine  # type: ignore[attr-defined]
        rid = body.get("request_id")
        if not isinstance(rid, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{16,80}", rid):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Missing or invalid request_id"})
            return
        if path == "/v1/agent/cancel":
            found = engine.cancel(rid)
            self._send_json(HTTPStatus.OK, {"ok": True, "active": found})
            return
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
                prompt=body.get("prompt"),
                request_id=body["request_id"],
                timeout_s=body.get("timeout_s", 120),
                session_id=body.get("session_id"),
                auto_approve=body.get("auto_approve"),
                window_hint=body.get("window_hint", ""),
                llm_base_url=body.get("llm_base_url", ""),
                llm_model=body.get("llm_model", ""),
                llm_api_key=body.get("llm_api_key", ""),
            )
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        except Exception as exc:
            LOGGER.exception("Agent execution failed")
            self._send_json(HTTPStatus.BAD_GATEWAY, {"ok": False, "error": str(exc)})
            return
        self._send_result(result)

    def _handle_confirm(self, engine: AgentEngine, body: dict[str, Any]) -> None:
        try:
            result = engine.confirm_tool(
                session_id=str(body.get("session_id", "")),
                confirmation_id=str(body.get("confirmation_id", "")),
                approved=body.get("approved"),
                request_id=body["request_id"],
                rejection_reason=str(body.get("rejection_reason", "") or ""),
            )
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        except Exception as exc:
            LOGGER.exception("Agent confirmation failed")
            self._send_json(HTTPStatus.BAD_GATEWAY, {"ok": False, "error": str(exc)})
            return
        self._send_result(result)

    def _send_result(self, result):
        ok = result.status in {"completed", "confirmation_required"}
        self._send_json(HTTPStatus.OK, {"ok": ok, "error": "" if ok else result.reply, **result.to_dict()})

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
        data = json.dumps(payload, ensure_ascii=True).encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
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


def stop_daemon(host: str = "127.0.0.1", port: int = 18765, timeout_s: float = 3.0) -> tuple[bool, str]:
    bind_host = host if host in LOOPBACK_HOSTS else "127.0.0.1"
    dest = token_path_for_port(port)
    try:
        token = dest.read_text(encoding="utf-8").strip()
    except OSError:
        token = ""

    if not re.fullmatch(r"[a-f0-9]{64}", token):
        if _is_port_actively_listening(bind_host, port):
            return (
                False,
                f"No valid token file found for port {port}, but a process is listening on {bind_host}:{port}. "
                f"It may be an older AgentHotkey daemon or another app. "
                f"Inspect with: netstat -ano | findstr :{port}",
            )
        return False, f"No AgentHotkey daemon appears to be running on {bind_host}:{port}."

    conn = http.client.HTTPConnection(bind_host, port, timeout=timeout_s)
    try:
        conn.request(
            "POST",
            "/v1/shutdown",
            body=b"{}",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
        )
        resp = conn.getresponse()
        resp.read()
        if resp.status == HTTPStatus.OK:
            return True, f"Stopped AgentHotkey daemon on {bind_host}:{port}."
        return False, f"Daemon on {bind_host}:{port} rejected shutdown (HTTP {resp.status})."
    except OSError as exc:
        return False, f"Could not connect to AgentHotkey daemon on {bind_host}:{port}: {exc}"
    finally:
        conn.close()


def serve_forever(config: AgentHotkeyConfig) -> int:
    LOGGER.info("DPI awareness: %s", enable_dpi_awareness())
    try:
        server = create_daemon_server(config)
    except OSError as exc:
        if _is_addr_in_use(exc):
            bind_host = config.host if config.host in LOOPBACK_HOSTS else "127.0.0.1"
            if _is_port_actively_listening(bind_host, config.port):
                LOGGER.error(
                    "Cannot bind http://%s:%d because another process is already listening on that port "
                    "(likely an existing AgentHotkey daemon). Stop it with 'python -m agenthotkey stop --port %d', "
                    "check 'netstat -ano | findstr :%d', or start on another port with '--port <port>'.",
                    bind_host,
                    config.port,
                    config.port,
                    config.port,
                )
            else:
                LOGGER.error(
                    "Cannot bind http://%s:%d because the port is temporarily busy (likely in TIME_WAIT "
                    "after a recent shutdown). Wait a few seconds and retry, or pass '--port <port>'.",
                    bind_host,
                    config.port,
                )
            return 1
        raise

    server.publish_token()
    host, port = server.server_address[:2]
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
        server.engine.cancel()
        server.remove_token()
        server.server_close()
    return 0
