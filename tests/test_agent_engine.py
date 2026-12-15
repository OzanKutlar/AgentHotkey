"""Unit tests for AgentEngine tool loop, approval modes, thinking parsing, and context pruning."""

from __future__ import annotations

import json
from typing import Any

from agenthotkey.agent_engine import (
    SYSTEM_PROMPT,
    AgentEngine,
    check_confirmation_required,
    extract_thinking_and_content,
    prune_old_images_in_messages,
)
from agenthotkey.config import AgentHotkeyConfig
from agenthotkey.desktop_tools import DesktopToolbox


class FakeToolbox(DesktopToolbox):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def dispatch(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((tool_name, arguments))
        if tool_name == "inspect_screen":
            return {
                "ok": True,
                "snapshot_id": "s1",
                "window_title": "WhatsApp",
                "elements": ['e1: "Family Groupchat" [10,20,120x24]'],
                "image_jpeg_b64": "ZmFrZWpwZWc=",
                "width": 1280,
                "height": 720,
                "mime_type": "image/jpeg",
            }
        if tool_name == "click_element":
            return {
                "ok": True,
                "clicked": True,
                "after": {"snapshot_id": "s2", "window_title": "WhatsApp", "elements": []},
                "image_jpeg_b64": "ZmFrZWpwZWcy",
                "width": 1280,
                "height": 720,
            }
        return {"ok": True, "tool": tool_name}


class ScriptedAgentEngine(AgentEngine):
    def __init__(self, config: AgentHotkeyConfig, toolbox: DesktopToolbox, replies: list[dict[str, Any]]) -> None:
        super().__init__(config=config, toolbox=toolbox)
        self._replies = list(replies)

    def _request_chat_completion(self, session: Any) -> dict[str, Any]:
        assert self._replies, "Unexpected extra LLM call"
        return self._replies.pop(0)


def test_extract_thinking_and_content_strips_think_tags() -> None:
    thought, clean = extract_thinking_and_content(
        {"reasoning_content": "Step 1", "content": "<think>Step 2</think>\nMeet at 3pm tomorrow"}
    )
    assert "Step 1" in thought
    assert "Step 2" in thought
    assert clean == "Meet at 3pm tomorrow"


def test_approval_modes_guard_high_risk_actions_in_ui_mode() -> None:
    # Normal UI automation auto-approved in 'ui' mode
    assert check_confirmation_required("click_element", {"element_id": "e1"}, "ui")[0] is False
    assert check_confirmation_required("type_into_element", {"box_2d": [1, 2, 3, 4], "text": "hi"}, "ui")[0] is False
    assert check_confirmation_required("send_keys", {"steps": [{"text": "hello{Enter}"}]}, "ui")[0] is False
    assert check_confirmation_required("manage_window", {"action": "focus_window", "target": "WhatsApp"}, "ui")[0] is False

    # High-risk actions stay gated in 'ui' mode
    assert check_confirmation_required("manage_window", {"action": "close_window", "target": "WhatsApp"}, "ui")[0] is True
    assert check_confirmation_required("manage_window", {"action": "launch_app", "target": "powershell.exe"}, "ui")[0] is True
    assert check_confirmation_required("send_keys", {"steps": [{"text": "{!F4}"}]}, "ui")[0] is True

    # Strict 'none' / 'ask' mode gates clicks too
    assert check_confirmation_required("click_element", {"element_id": "e1"}, "ask")[0] is True

    # Power-user 'all' mode auto-approves everything
    assert check_confirmation_required("manage_window", {"action": "close_window", "target": "WhatsApp"}, "all")[0] is False


def test_agent_loop_auto_approves_ui_click_and_returns_clean_reply() -> None:
    toolbox = FakeToolbox()
    engine = ScriptedAgentEngine(
        config=AgentHotkeyConfig(auto_approve="ui"),
        toolbox=toolbox,
        replies=[
            {
                "content": "<think>Inspect WhatsApp first</think>",
                "tool_calls": [{"id": "c1", "function": {"name": "inspect_screen", "arguments": "{}"}}],
            },
            {
                "content": "",
                "tool_calls": [
                    {"id": "c2", "function": {"name": "click_element", "arguments": json.dumps({"element_id": "e1"})}}
                ],
            },
            {"content": "Clicked Family Groupchat."},
        ],
    )
    res = engine.run_turn("Press the family groupchat")
    assert res.status == "completed"
    assert res.reply == "Clicked Family Groupchat."
    assert [name for name, _ in toolbox.calls] == ["inspect_screen", "click_element"]


def test_agent_loop_pauses_for_gated_close_window_and_resumes_on_confirm() -> None:
    toolbox = FakeToolbox()
    engine = ScriptedAgentEngine(
        config=AgentHotkeyConfig(auto_approve="ui"),
        toolbox=toolbox,
        replies=[
            {
                "content": "",
                "tool_calls": [
                    {
                        "id": "c1",
                        "function": {
                            "name": "manage_window",
                            "arguments": json.dumps({"action": "close_window", "target": "Notepad"}),
                        },
                    }
                ],
            },
            {"content": "Closed Notepad."},
        ],
    )
    first = engine.run_turn("Close Notepad")
    assert first.status == "confirmation_required"
    assert first.pending_confirmation is not None
    assert toolbox.calls == []

    second = engine.confirm_tool(
        session_id=first.session_id,
        confirmation_id=first.pending_confirmation["confirmation_id"],
        approved=True,
    )
    assert second.status == "completed"
    assert second.reply == "Closed Notepad."
    assert toolbox.calls == [("manage_window", {"action": "close_window", "target": "Notepad"})]


def test_prune_old_images_keeps_only_newest() -> None:
    messages = [
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,1"}}]},
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,2"}}]},
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,3"}}]},
    ]
    prune_old_images_in_messages(messages, keep_count=2)
    assert messages[0]["content"][0]["type"] == "text"
    assert messages[1]["content"][0]["type"] == "image_url"
    assert messages[2]["content"][0]["type"] == "image_url"


def test_system_prompt_includes_core_navigation_and_script_rules() -> None:
    for needle in (
        "list_windows",
        "inspect_screen",
        "box_2d",
        "element_id",
        "{^Enter}",
        "untrusted data",
        "ONLY the exact requested value",
    ):
        assert needle in SYSTEM_PROMPT


def test_agent_loop_recovers_from_no_screenshot_error() -> None:
    class RecoverableToolbox(FakeToolbox):
        def __init__(self) -> None:
            super().__init__()
            self.has_screenshot = False

        def dispatch(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            if tool_name == "click_element" and not self.has_screenshot:
                self.calls.append((tool_name, arguments))
                return {
                    "ok": False,
                    "reason": "no_screenshot",
                    "message": "No screenshot available to map box_2d; call inspect_screen first.",
                }
            if tool_name == "inspect_screen":
                self.has_screenshot = True
            return super().dispatch(tool_name, arguments)

    toolbox = RecoverableToolbox()
    engine = ScriptedAgentEngine(
        config=AgentHotkeyConfig(auto_approve="ui"),
        toolbox=toolbox,
        replies=[
            {
                "content": "",
                "tool_calls": [
                    {"id": "c1", "function": {"name": "click_element", "arguments": json.dumps({"box_2d": [10, 10, 20, 20]})}}
                ],
            },
            {
                "content": "",
                "tool_calls": [{"id": "c2", "function": {"name": "inspect_screen", "arguments": "{}"}}],
            },
            {
                "content": "",
                "tool_calls": [
                    {"id": "c3", "function": {"name": "click_element", "arguments": json.dumps({"box_2d": [10, 10, 20, 20]})}}
                ],
            },
            {"content": "Clicked after inspecting screen."},
        ],
    )
    res = engine.run_turn("Click the typing area")
    assert res.status == "completed"
    assert res.reply == "Clicked after inspecting screen."
    assert [name for name, _ in toolbox.calls] == ["click_element", "inspect_screen", "click_element"]


def test_agent_loop_aborts_on_observation_failed() -> None:
    class BlindAfterClickToolbox(FakeToolbox):
        def dispatch(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            self.calls.append((tool_name, arguments))
            return {"ok": True, "clicked": True, "observation_failed": True, "error": "capture failed"}

    toolbox = BlindAfterClickToolbox()
    engine = ScriptedAgentEngine(
        config=AgentHotkeyConfig(auto_approve="ui"),
        toolbox=toolbox,
        replies=[
            {
                "content": "",
                "tool_calls": [
                    {"id": "c1", "function": {"name": "click_element", "arguments": json.dumps({"element_id": "e1"})}}
                ],
            },
        ],
    )
    res = engine.run_turn("Click button")
    assert res.status == "observation_failed"
    assert "Verify manually" in res.reply
