"""HTTP integration tests for the AgentHotkey loopback daemon."""

from __future__ import annotations

import json
import threading
from typing import Any

import httpx

from agenthotkey.agent_engine import AgentEngine
from agenthotkey.config import AgentHotkeyConfig
from agenthotkey.daemon import create_daemon_server
from agenthotkey.desktop_tools import DesktopToolbox


class StubEngine(AgentEngine):
    def __init__(self, config: AgentHotkeyConfig, replies: list[dict[str, Any]]) -> None:
        super().__init__(config=config, toolbox=DesktopToolbox())
        self._replies = list(replies)

    def _request_chat_completion(self, session: Any) -> dict[str, Any]:
        return self._replies.pop(0)


def test_daemon_health_and_agent_utf8_roundtrip() -> None:
    cfg = AgentHotkeyConfig(host="127.0.0.1", port=0, auto_approve="ui")
    engine = StubEngine(cfg, [{"content": "Yarın saat 15:00'te görüşelim - Oğuz Bey"}])
    server = create_daemon_server(cfg, engine=engine)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        with httpx.Client(timeout=5.0, trust_env=False, headers={"Authorization": "Bearer " + server.token}) as client:
            health = client.get(f"{base}/health")
            assert health.status_code == 200
            assert health.json()["ok"] is True

            resp = client.post(
                f"{base}/v1/agent",
                json={"request_id": "0123456789abcdef", "prompt": "Reply with Oğuz Bey's latest message", "auto_approve": "ui"},
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["ok"] is True
            assert body["status"] == "completed"
            assert body["reply"] == "Yarın saat 15:00'te görüşelim - Oğuz Bey"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3.0)


def test_daemon_confirm_endpoint_handles_rejection() -> None:
    cfg = AgentHotkeyConfig(host="127.0.0.1", port=0, auto_approve="ui")
    engine = StubEngine(
        cfg,
        [
            {
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "function": {
                            "name": "manage_window",
                            "arguments": json.dumps({"action": "close_window", "target": "Notepad"}),
                        },
                    }
                ],
            },
            {"content": "Understood, did not close Notepad."},
        ],
    )
    server = create_daemon_server(cfg, engine=engine)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        with httpx.Client(timeout=5.0, trust_env=False, headers={"Authorization": "Bearer " + server.token}) as client:
            first = client.post(f"{base}/v1/agent", json={"request_id": "0123456789abcdef", "prompt": "Close Notepad"}).json()
            assert first["status"] == "confirmation_required"
            conf_id = first["pending_confirmation"]["confirmation_id"]

            second = client.post(
                f"{base}/v1/agent/confirm",
                json={
                    "request_id": "0123456789abcdef",
                    "session_id": first["session_id"],
                    "confirmation_id": conf_id,
                    "approved": False,
                    "rejection_reason": "Keep it open",
                },
            ).json()
            assert second["ok"] is False
            assert second["status"] == "rejected"
            assert len(engine._replies) == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3.0)
