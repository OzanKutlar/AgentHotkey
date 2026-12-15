"""Offline regression tests. Desktop actions and LLM responses are simulated."""
import json
import os
import socket
import sys
import threading
import time
from unittest.mock import Mock

import httpx
import pytest

from agenthotkey.agent_engine import AgentEngine, check_confirmation_required
from agenthotkey.ahk_payload import literal_units
from agenthotkey.config import AgentHotkeyConfig, load_config
from agenthotkey.daemon import create_daemon_server, serve_forever, stop_daemon, token_path_for_port
from agenthotkey.desktop_tools import DesktopToolbox
from agenthotkey.runtime import Budget, Stopped, current, run_helper
from agenthotkey.screen_elements import build_elements, box_2d_to_region_point, staleness_reason


def call(name="list_windows", cid="one", **kw):
    return {"id": cid, "function": {"name": name, "arguments": json.dumps(kw)}}


def scripted(*messages, config=None):
    box = DesktopToolbox()
    box.dispatch = Mock(return_value={"ok": True})
    engine = AgentEngine(config or AgentHotkeyConfig(), box)
    engine._request_chat_completion = Mock(side_effect=messages)
    return engine


def test_no_false_success():
    assert scripted({"content": ""}).run_turn("step").status == "empty_response"
    msg = {"content": "working", "tool_calls": [call()]}
    assert scripted(*([msg] * 16)).run_turn("step").status == "iteration_limit"
    assert scripted({"tool_calls": [call()] * 9}).run_turn("step").status == "batch_limit"


def test_invalid_batch_never_dispatched():
    invalid = call("scroll")
    invalid["function"]["arguments"] = "{"
    engine = scripted({"tool_calls": [call(), invalid]})
    with pytest.raises(ValueError):
        engine.run_turn("step")
    engine.toolbox.dispatch.assert_not_called()


def test_tool_failure_ends_batch():
    engine = scripted({"tool_calls": [call(), call(cid="two")]}, {"content": "recovered"})
    engine.toolbox.dispatch.return_value = {"ok": False, "error": "failed"}
    result = engine.run_turn("step")
    assert result.status == "completed"
    assert result.reply == "recovered"
    assert engine.toolbox.dispatch.call_count == 1
    second_call_messages = engine._request_chat_completion.call_args_list[1].args[0].messages
    tool_msgs = [m for m in second_call_messages if m.get("role") == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["one", "two"]
    assert json.loads(tool_msgs[1]["content"])["skipped"] is True


def test_pending_turn_is_exclusive_and_retains_budget():
    msg = {"tool_calls": [call("click_element", element_id="e1")]}
    engine = scripted(msg, {"content": "done"}, config=AgentHotkeyConfig(auto_approve="none"))
    first = engine.run_turn("step", auto_approve="all")
    assert first.status == "confirmation_required"
    cid = first.pending_confirmation["confirmation_id"]
    with pytest.raises(ValueError):
        engine.run_turn("interrupt", first.session_id)
    with pytest.raises(ValueError):
        engine.confirm_tool(first.session_id, cid, "false")
    engine._active.budget.remaining_steps = 0
    assert engine.confirm_tool(first.session_id, cid, True).status == "iteration_limit"
    assert len(engine._sessions[first.session_id].messages) == 1


def test_endpoint_change_drops_credentials_and_history():
    e = scripted({"content": "secret"}, {"content": "ok"}, config=AgentHotkeyConfig(llm_api_key="private"))
    r = e.run_turn("private")
    e.run_turn("public", r.session_id, llm_base_url="http://localhost:9999/v1")
    view = e._request_chat_completion.call_args.args[0]
    assert view.llm_api_key == "local" and len(view.messages) == 2


def test_cancel_while_model_is_blocked():
    entered, release = threading.Event(), threading.Event()
    e = scripted()
    def slow(session):
        entered.set()
        release.wait(4)
        return {"tool_calls": [call()]}
    e._request_chat_completion = slow
    out = []
    t = threading.Thread(target=lambda: out.append(e.run_turn("wait", request_id="job")))
    t.start()
    try:
        assert entered.wait(2)
        with pytest.raises(ValueError):
            e.run_turn("other")
        assert e.cancel("job")
        t.join(2)
        assert out[0].status == "cancelled"
    finally:
        release.set()
        t.join(3)
    e.toolbox.dispatch.assert_not_called()


def test_helper_deadline():
    token = current.set(Budget("x", time.monotonic() + .15))
    try:
        with pytest.raises(Stopped, match="timeout"):
            run_helper([sys.executable, "-c", "import time; time.sleep(5)"], timeout=10)
    finally:
        current.reset(token)


def test_image_and_history_bounds():
    msg = {"tool_calls": [call("click_element", str(i), element_id="e1") for i in range(3)]}
    e = scripted(*([msg] * 10), {"content": "ok"})
    e.toolbox.dispatch.return_value = {"ok": True, "image_jpeg_b64": "Zm9v"}
    assert e.run_turn("original").status == "completed"
    for invocation in e._request_chat_completion.call_args_list:
        messages = invocation.args[0].messages
        assert len(messages) <= 36
        assert any(m.get("content") == "original" for m in messages)
        assert sum(p["type"] == "image_url" for m in messages if isinstance(m["content"], list)
                   for p in m["content"]) <= 2


def test_stale_text_closed_window_and_box_edge():
    box = DesktopToolbox()
    rect = dict(x=0, y=0, width=800, height=600)
    snap = box.snapshots.add(1, "test", rect, build_elements([{"text": "A"}]), now=time.monotonic()-999)
    assert box._resolve_by_target_text({"target_text": "A"})["reason"] == "stale_snapshot"
    assert staleness_reason(snap, None, snap.created_at)
    p = box_2d_to_region_point([1000]*4, rect)
    assert (p["x"], p["y"]) == (799, 599)
    box._enumerate_win32_windows = Mock(return_value=[])
    box._foreground_window_info = Mock(return_value={"title": "Wrong"})
    assert box._find_target_window("missing") is None


def test_post_action_capture_failure(monkeypatch):
    monkeypatch.setattr("agenthotkey.desktop_tools.pause", lambda _: None)
    box = DesktopToolbox()
    box._capture_snapshot_and_image = Mock(side_effect=TimeoutError("capture failed"))
    box._foreground_window_info = Mock(return_value=None)
    result = box._after_action_result({"x": 1, "y": 2}, "clicked")
    assert result["clicked"] and result["observation_failed"] and result["ok"]


def test_literal_text_and_approval():
    assert "".join(literal_units("{Enter}")) == "{{}Enter{}}"
    for name in ("move_mouse", "scroll"):
        assert check_confirmation_required(name, {}, "none")[0]
    assert check_confirmation_required("send_keys", {"steps": [{"text": "{Delete 2}"}]}, "ui")[0]


@pytest.mark.parametrize("data", ["{", "[]", '{"port":-2}', '{"unknown":1}', '{"auto_approve":"typo"}'])
def test_config_invalid(tmp_path, monkeypatch, data):
    for k in list(os.environ):
        if k.startswith("AGENTHOTKEY_"):
            monkeypatch.delenv(k)
    path = tmp_path / "config.json"
    path.write_text(data)
    with pytest.raises(ValueError):
        load_config(path)


def test_authenticated_server(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    config = AgentHotkeyConfig(port=0)
    engine = scripted({"tool_calls": [call("manage_window", action="close_window", target="Test")]})
    with create_daemon_server(config, engine) as server:
        server.publish_token()
        assert (tmp_path / "AgentHotkey" / f"daemon-{server.server_port}.token").read_text() == server.token
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{server.server_port}", trust_env=False) as c:
                assert c.get("/health").status_code == 403
                c.headers["Authorization"] = "Bearer " + server.token
                assert c.get("/health", headers={"Origin":"null"}).status_code == 403
                data = {"request_id": "a"*32, "prompt": "step"}
                res = c.post("/v1/agent", json=data).json()
                data.update(session_id=res["session_id"], confirmation_id=res["pending_confirmation"]["confirmation_id"])
                assert c.post("/v1/agent/confirm", json=dict(data, approved="false")).status_code == 400
                assert c.post("/v1/agent/cancel", json=data).json()["active"]
                assert c.post("/v1/agent/confirm", json=dict(data, approved=True)).status_code == 400
                engine.toolbox.dispatch.assert_not_called()
        finally:
            server.shutdown()
            t.join(2)


@pytest.mark.skipif(not socket.has_ipv6, reason="IPv6 unavailable")
def test_ipv6_loopback():
    with create_daemon_server(AgentHotkeyConfig(host="::1", port=0)) as server:
        assert server.address_family == socket.AF_INET6


def test_clipboard_ownership_and_cleanup(monkeypatch):
    import ctypes
    from contextlib import nullcontext
    import agenthotkey.desktop_tools as tools
    box = DesktopToolbox()
    kernel, owner = Mock(), Mock()
    kernel.GlobalAlloc.return_value = 2**40
    buf = ctypes.create_string_buffer(100)
    kernel.GlobalLock.return_value = ctypes.addressof(buf)
    monkeypatch.setattr(tools, "is_windows", lambda: True)
    libraries = Mock(kernel32=kernel)
    monkeypatch.setattr(ctypes, "windll", libraries, raising=False)
    monkeypatch.setattr(tools.winapi, "clipboard_owner", lambda: nullcontext(owner))
    assert box.run_write_clipboard({"text": "Oğuz"})["ok"]
    assert buf.raw.startswith("Oğuz".encode("utf-16-le"))
    kernel.GlobalFree.assert_not_called()
    owner.SetClipboardData.assert_called_once_with(13, 2**40)
    owner.EmptyClipboard.return_value = False
    with pytest.raises(RuntimeError):
        box.run_write_clipboard({"text": "B"})
    kernel.GlobalFree.assert_called_once_with(2**40)


def test_human_typing_timeout(monkeypatch):
    import agenthotkey.desktop_tools as tools
    box = DesktopToolbox(human_typing=True)
    monkeypatch.setattr(box, "ahk_executable", lambda: "fake")
    helper = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr(tools, "run_helper", helper)
    box._execute_ahk_send("a"*8000, hwnd=1)
    assert helper.call_args.kwargs["timeout"] > 40


def test_failed_focus_never_sends(monkeypatch):
    import agenthotkey.desktop_tools as tools
    box = DesktopToolbox()
    box._foreground_hwnd = Mock(return_value=101)
    box._run_window_ahk = Mock()
    box._run_mouse_ahk = Mock()
    monkeypatch.setattr(tools, "pause", lambda _: None)
    with pytest.raises(RuntimeError):
        box._focus_hwnd(202)
    with pytest.raises(RuntimeError):
        box._verify_target({"hwnd": 202})
    box._run_mouse_ahk.assert_not_called()


def test_provider_protocol(monkeypatch):
    original = httpx.Client
    def respond(request):
        assert request.headers["Authorization"] == "Bearer local"
        assert json.loads(request.content)["messages"][-1]["content"] == "query"
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                                                      "message": {"content": "Oğuz"}}]})
    monkeypatch.setattr(httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(respond), **kw))
    e = AgentEngine(AgentHotkeyConfig(llm_api_key="other"), DesktopToolbox())
    assert e.run_turn("query", llm_base_url="http://localhost:2345/v1").reply == "Oğuz"


def test_idle_pending_expiration():
    e = scripted({"tool_calls": [call("click_element", element_id="e1")]}, {"content": "next"})
    r = e.run_turn("pending", auto_approve="ask")
    e._active.budget.deadline = time.monotonic() - 1
    e.expire_idle()
    assert e._active is None
    assert len(e._sessions[r.session_id].messages) == 1
    assert e.run_turn("again", r.session_id).reply == "next"


@pytest.mark.skipif(os.name != "nt", reason="Requires native Win32 APIs")
def test_native_pointer_sizes():
    import ctypes
    DesktopToolbox()
    kernel = ctypes.windll.kernel32
    assert kernel.GlobalLock.restype == ctypes.c_void_p
    handle = kernel.GlobalAlloc(2, 32)
    assert handle
    try:
        assert kernel.GlobalLock(handle)
        kernel.GlobalUnlock(handle)
    finally:
        assert not kernel.GlobalFree(handle)


def test_daemon_token_cleanup_on_shutdown(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    with create_daemon_server(AgentHotkeyConfig(port=0)) as server:
        server.publish_token()
        tpath = token_path_for_port(server.server_port)
        assert tpath.is_file()
        server.remove_token()
        assert not tpath.exists()

        tpath.write_text("0" * 64, encoding="utf-8")
        server.remove_token()
        assert tpath.is_file()


def test_serve_forever_handles_port_in_use_cleanly():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen(1)
        port = occupied.getsockname()[1]
        assert serve_forever(AgentHotkeyConfig(host="127.0.0.1", port=port)) == 1


def test_stop_daemon_shuts_down_running_server(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    with create_daemon_server(AgentHotkeyConfig(port=0)) as server:
        server.publish_token()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            ok, msg = stop_daemon("127.0.0.1", server.server_port)
            assert ok is True
            assert "Stopped" in msg
            thread.join(timeout=3.0)
            assert not thread.is_alive()
        finally:
            server.shutdown()
            server.remove_token()
            thread.join(timeout=2.0)


@pytest.mark.skipif(os.name != "nt" or os.getenv("AGENTHOTKEY_TEST_CAPTURE") != "1",
                    reason="Opt in on Windows with a non-sensitive test window focused")
def test_native_capture():
    from agenthotkey.desktop_tools import enable_dpi_awareness
    enable_dpi_awareness()
    box = DesktopToolbox()
    result = box.run_inspect_screen({})
    assert result["ok"] and result["image_jpeg_b64"]
    assert box.frames.latest().region == box._get_window_rect(box.frames.latest().hwnd)
