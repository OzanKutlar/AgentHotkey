"""Windows desktop automation tools: Win32 windows, OCR/vision screen inspect, clicks, typing, clipboard."""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import glob
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from typing import Any
from urllib.parse import urlparse
import webbrowser

from agenthotkey.ahk_payload import build_send_units, plan_typing_delay_ms, literal_units
from agenthotkey.runtime import check, run_helper, pause, Stopped
from agenthotkey import winapi
from agenthotkey.screen_elements import (
    FrameMemo,
    ScreenSnapshot,
    SnapshotCache,
    box_2d_to_region_point,
    build_elements,
    clamp_offset,
    frame_staleness_reason,
    resolve_text_target,
    staleness_reason,
)

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parent
HELPERS_DIR = REPO_ROOT / "ahk" / "helpers"
SCREEN_SCRIPT = PACKAGE_DIR / "screen_capture.ps1"
MOUSE_AHK_SCRIPT = HELPERS_DIR / "mouse_action.ahk"
SEND_KEYS_AHK_SCRIPT = HELPERS_DIR / "send_keys.ahk"
WINDOW_AHK_SCRIPT = HELPERS_DIR / "window_action.ahk"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

DPI_AWARENESS_CONTEXT_PER_MONITOR_V2 = -4
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
GA_ROOT = 2
SM_CXSCREEN = 0
SM_CYSCREEN = 1
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

MAX_WINDOWS_RETURNED = 60
MAX_VISIBLE_WINDOWS_LISTED = 12
MAX_MACRO_STEPS = 25
MAX_STEP_WAIT_MS = 5000
MAX_SCROLL_NOTCHES = 15
DEFAULT_SCROLL_NOTCHES = 3
MAX_TYPE_CHARS = 4000
MAX_CLIPBOARD_CHARS = 100_000
SCREEN_SCRIPT_TIMEOUT_S = 20
AHK_TIMEOUT_S = 25
MOUSE_AHK_TIMEOUT_S = 6
WINDOW_AHK_TIMEOUT_S = 6
SCREENSHOT_DEFAULT_MAX_WIDTH = 1280
SCREENSHOT_MIN_WIDTH = 320
SCREENSHOT_MAX_WIDTH = 1920
SCREENSHOT_MAX_BYTES = 700_000
AFTER_ACTION_DELAY_S = 0.35
AFTER_ACTION_ELEMENT_LIMIT = 80
FOCUS_SETTLE_S = 0.12
TYPE_AFTER_CLICK_DELAY_S = 0.12

MOUSE_BUTTONS = {"left": "Left", "right": "Right"}

APP_LAUNCH_ALIASES: dict[str, str] = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "explorer": "explorer.exe",
    "paint": "mspaint.exe",
    "mspaint": "mspaint.exe",
    "code": "code",
    "vscode": "code",
    "visual studio code": "code",
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "msedge",
    "msedge": "msedge",
    "firefox": "firefox",
    "spotify": "spotify",
    "discord": "discord",
    "terminal": "wt",
    "wt": "wt",
}

WINDOW_TITLE_HINTS: dict[str, str] = {
    "vscode": "Visual Studio Code",
    "code": "Visual Studio Code",
    "chrome": "Chrome",
    "edge": "Edge",
    "msedge": "Edge",
    "notepad": "Notepad",
    "terminal": "Terminal",
    "wt": "Terminal",
}


def is_windows() -> bool:
    return os.name == "nt" and hasattr(ctypes, "windll")


def enable_dpi_awareness() -> str:
    """Enables per-monitor DPI awareness so Win32 rects, OCR boxes, and clicks share pixels."""
    if not is_windows():
        return "unsupported_os"
    user32 = ctypes.windll.user32
    try:
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(DPI_AWARENESS_CONTEXT_PER_MONITOR_V2)):
            return "per_monitor_v2"
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return "per_monitor"
    except (AttributeError, OSError):
        pass
    try:
        user32.SetProcessDPIAware()
        return "system"
    except (AttributeError, OSError):
        return "unaware"


def find_autohotkey_v1(explicit_path: str = "") -> Path:
    """Locates AutoHotkey v1.1 (Unicode 64-bit preferred) on Windows."""
    candidates: list[str] = []
    if explicit_path:
        candidates.append(explicit_path)
    env_path = os.environ.get("AGENTHOTKEY_AHK_PATH") or os.environ.get("AHK_PATH")
    if env_path:
        candidates.append(env_path)

    for base in (r"C:\Program Files\AutoHotkey", r"C:\Program Files (x86)\AutoHotkey"):
        candidates.extend(sorted(glob.glob(os.path.join(base, "v1.1*", "AutoHotkeyU64.exe")), reverse=True))
        candidates.extend(sorted(glob.glob(os.path.join(base, "v1.1*", "AutoHotkey.exe")), reverse=True))
        candidates.append(os.path.join(base, "AutoHotkeyU64.exe"))
        candidates.append(os.path.join(base, "AutoHotkey.exe"))

    for exe_name in ("AutoHotkeyU64.exe", "AutoHotkey.exe"):
        resolved = shutil.which(exe_name)
        if resolved:
            candidates.append(resolved)

    for candidate in candidates:
        path = Path(candidate)
        if path.is_file():
            return path

    raise FileNotFoundError(
        "AutoHotkey v1.1 executable not found. Install AutoHotkey v1.1 or set ahk_path in config.json."
    )


def validate_http_url(url: str) -> str:
    cleaned = str(url or "").strip()
    if not cleaned:
        raise ValueError("URL must not be empty")
    if "://" not in cleaned:
        cleaned = "https://" + cleaned
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid HTTP/HTTPS URL: {url}")
    return cleaned


def filter_windows_list(
    windows: list[dict[str, Any]],
    query: str = "",
    include_minimized: bool = True,
) -> list[dict[str, Any]]:
    tokens = [tok for tok in str(query or "").strip().lower().split() if tok]
    filtered: list[dict[str, Any]] = []
    for win in windows:
        if not include_minimized and win.get("state") == "minimized":
            continue
        if tokens:
            haystack = " ".join(
                str(win.get(key, "")) for key in ("title", "process_name", "class_name", "pid", "hwnd")
            ).lower()
            if not all(tok in haystack for tok in tokens):
                continue
        filtered.append(win)
        if len(filtered) >= MAX_WINDOWS_RETURNED:
            break
    return filtered


class DesktopToolbox:
    """Executes local Windows desktop tools for the AgentHotkey engine."""

    def __init__(
        self,
        ahk_path: str = "",
        send_mode: str = "Input",
        human_typing: bool = False,
    ) -> None:
        self._explicit_ahk_path = ahk_path
        self._ahk_exe: Path | None = None
        self.send_mode = send_mode
        self.human_typing = human_typing
        if is_windows():
            winapi.configure()
        self.reset_capture()

    def reset_capture(self):
        if hasattr(self, "snapshots"):
            self.snapshots.clear()
        else:
            self.snapshots = SnapshotCache()
        self.frames = FrameMemo()

    def ahk_executable(self) -> Path:
        if self._ahk_exe is None:
            self._ahk_exe = find_autohotkey_v1(self._explicit_ahk_path)
        return self._ahk_exe

    def dispatch(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        check()
        if tool_name == "send_keys" and self.frames.latest():
            self._require_foreground(self.frames.latest().hwnd)
        if tool_name in {"send_keys", "manage_window", "open_url"}:
            self.reset_capture()
        if tool_name == "list_windows":
            return self.run_list_windows(arguments)
        if tool_name == "inspect_screen":
            return self.run_inspect_screen(arguments)
        if tool_name == "click_element":
            return self.run_click_element(arguments)
        if tool_name == "type_into_element":
            return self.run_type_into_element(arguments)
        if tool_name == "scroll":
            return self.run_scroll(arguments)
        if tool_name == "move_mouse":
            return self.run_move_mouse(arguments)
        if tool_name == "send_keys":
            return self.run_send_keys(arguments)
        if tool_name == "manage_window":
            return self.run_manage_window(arguments)
        if tool_name == "open_url":
            return self.run_open_url(arguments)
        if tool_name == "read_clipboard":
            return self.run_read_clipboard()
        if tool_name == "write_clipboard":
            return self.run_write_clipboard(arguments)
        raise ValueError(f"Unsupported desktop tool: {tool_name}")

    # ------------------------------------------------------------ Windows

    def run_list_windows(self, arguments: dict[str, Any]) -> dict[str, Any]:
        query = str(arguments.get("query", "") or "")
        include_minimized = bool(arguments.get("include_minimized", True))
        all_windows = self._enumerate_win32_windows()
        matched = filter_windows_list(all_windows, query=query, include_minimized=include_minimized)
        public = [{k: v for k, v in win.items() if not k.startswith("_")} for win in matched]
        return {"ok": True, "count": len(public), "windows": public}

    def run_manage_window(self, arguments: dict[str, Any]) -> dict[str, Any]:
        action = str(arguments.get("action", "") or "").strip().lower()
        target = str(arguments.get("target", "") or "").strip()
        if not target:
            raise ValueError(f"'target' is required for action '{action}'")

        if action in ("focus_window", "close_window"):
            mode = "focus" if action == "focus_window" else "close"
            return self._run_window_ahk(mode, target)
        if action == "launch_app":
            return self._launch_application(target)
        raise ValueError(f"Unsupported manage_window action: {action}")

    def run_open_url(self, arguments: dict[str, Any]) -> dict[str, Any]:
        valid = validate_http_url(str(arguments.get("url", "")))
        check()
        opened = webbrowser.open(valid)
        return {"ok": bool(opened), "url": valid}

    # ------------------------------------------------------------ Screen Inspect

    def run_inspect_screen(self, arguments: dict[str, Any]) -> dict[str, Any]:
        window_query = str(arguments.get("window_query", "") or "").strip()
        include_ocr = bool(arguments.get("include_ocr", True))
        max_width = self._clamp_width(arguments.get("max_width"))

        target_win = self._find_target_window(window_query)
        if not target_win:
            return {"ok": False, "reason": "window_not_found"}
        if window_query:
            self._focus_hwnd(target_win["_hwnd_int"])
        visible = self._visible_window_titles()
        snapshot, img_payload, status = self._capture_snapshot_and_image(
            target_win,
            include_ocr=include_ocr,
            max_width=max_width,
        )
        result: dict[str, Any] = {
            "ok": snapshot is not None or bool(img_payload.get("image_jpeg_b64")),
            "ocr_status": status,
            "visible_windows": visible,
        }
        if snapshot is not None:
            result.update(self._snapshot_payload(snapshot))
        result.update(img_payload)
        return result

    # ------------------------------------------------------------ Click, Type, Scroll, Hover

    def run_click_element(self, arguments: dict[str, Any]) -> dict[str, Any]:
        target = self.resolve_pointer_target(arguments, allow_center=False)
        if not target.get("ok"):
            return target
        self._verify_target(target)
        clicks = "2" if bool(arguments.get("double", False)) else "1"
        button = MOUSE_BUTTONS.get(str(arguments.get("button", "left") or "left").strip().lower(), "Left")
        self._run_mouse_ahk(["click", str(target["x"]), str(target["y"]), button, clicks], target["hwnd"])
        return self._after_action_result(target, "clicked")

    def run_type_into_element(self, arguments: dict[str, Any]) -> dict[str, Any]:
        text = str(arguments.get("text", ""))
        if not text:
            raise ValueError("'text' to type must not be empty")
        if len(text) > MAX_TYPE_CHARS:
            raise ValueError(f"'text' exceeds {MAX_TYPE_CHARS} characters")
        literal_units(text)
        target = self.resolve_pointer_target(arguments, allow_center=False)
        if not target.get("ok"):
            return target
        self._verify_target(target)
        self._run_mouse_ahk(["click", str(target["x"]), str(target["y"]), "Left", "1"], target["hwnd"])
        pause(TYPE_AFTER_CLICK_DELAY_S)
        self._require_foreground(target["hwnd"])
        self._execute_ahk_send(text, literal=True, hwnd=target["hwnd"])
        return self._after_action_result(target, "typed")

    def run_scroll(self, arguments: dict[str, Any]) -> dict[str, Any]:
        direction = str(arguments.get("direction", "down") or "down").strip().lower()
        if direction not in ("up", "down"):
            raise ValueError("direction must be 'up' or 'down'")
        raw_amt = arguments.get("amount", DEFAULT_SCROLL_NOTCHES)
        try:
            amount = max(1, min(int(raw_amt), MAX_SCROLL_NOTCHES))
        except (TypeError, ValueError):
            amount = DEFAULT_SCROLL_NOTCHES
        target = self.resolve_pointer_target(arguments, allow_center=True)
        if not target.get("ok"):
            return target
        self._verify_target(target)
        self._run_mouse_ahk(["scroll", str(target["x"]), str(target["y"]), direction, str(amount)], target["hwnd"])
        return self._after_action_result(target, "scrolled")

    def run_move_mouse(self, arguments: dict[str, Any]) -> dict[str, Any]:
        target = self.resolve_pointer_target(arguments, allow_center=False)
        if not target.get("ok"):
            return target
        self._verify_target(target)
        self._run_mouse_ahk(["move", str(target["x"]), str(target["y"]), "-", "-"], target["hwnd"])
        return self._after_action_result(target, "moved")

    def run_send_keys(self, arguments: dict[str, Any]) -> dict[str, Any]:
        raw_steps = arguments.get("steps")
        if not isinstance(raw_steps, list) or not raw_steps:
            raise ValueError("steps must be a non-empty list")
        if len(raw_steps) > MAX_MACRO_STEPS:
            raise ValueError(f"Macro exceeds maximum of {MAX_MACRO_STEPS} steps")

        hwnd = self._foreground_hwnd()
        self._require_foreground(hwnd)
        executed = 0
        for step in raw_steps:
            if not isinstance(step, dict):
                continue
            text = str(step.get("text", ""))
            try:
                wait_ms = max(0, min(int(step.get("wait_ms", 120)), MAX_STEP_WAIT_MS))
            except (TypeError, ValueError):
                wait_ms = 120
            if text:
                self._require_foreground(hwnd)
                self._execute_ahk_send(text, hwnd=hwnd)
                executed += 1
            if wait_ms > 0:
                pause(wait_ms / 1000.0)
        if executed == 0:
            raise ValueError("send_keys contained no non-empty text steps")
        return {"ok": True, "steps_executed": executed}

    # ------------------------------------------------------------ Clipboard

    def run_read_clipboard(self) -> dict[str, Any]:
        if not is_windows():
            return {"ok": False, "error": "Clipboard access is only supported on Windows"}
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        if not user32.OpenClipboard(None):
            return {"ok": False, "error": "Could not open Windows clipboard"}
        try:
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return {"ok": True, "text": ""}
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                raise RuntimeError("Could not lock clipboard data")
            try:
                text = ctypes.wstring_at(ptr)
            finally:
                kernel32.GlobalUnlock(handle)
            return {"ok": True, "text": text[:MAX_CLIPBOARD_CHARS]}
        finally:
            user32.CloseClipboard()

    def run_write_clipboard(self, arguments: dict[str, Any]) -> dict[str, Any]:
        text = str(arguments.get("text", ""))
        if len(text) > MAX_CLIPBOARD_CHARS:
            raise ValueError(f"Clipboard text exceeds {MAX_CLIPBOARD_CHARS} characters")
        if not is_windows():
            return {"ok": False, "error": "Clipboard access is only supported on Windows"}
        kernel32 = ctypes.windll.kernel32
        encoded = (text + "\0").encode("utf-16-le")
        hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
        if not hmem:
            raise RuntimeError("GlobalAlloc failed for clipboard write")
        try:
            ptr = kernel32.GlobalLock(hmem)
            if not ptr:
                raise RuntimeError("GlobalLock failed")
            try:
                ctypes.memmove(ptr, encoded, len(encoded))
            finally:
                kernel32.GlobalUnlock(hmem)
            with winapi.clipboard_owner() as owner:
                check()
                if not owner.EmptyClipboard():
                    raise RuntimeError("EmptyClipboard failed")
                if not owner.SetClipboardData(CF_UNICODETEXT, hmem):
                    raise RuntimeError("SetClipboardData failed")
                hmem = None
        finally:
            if hmem:
                kernel32.GlobalFree(hmem)
        return {"ok": True, "chars": len(text)}

    # ------------------------------------------------------------ Target Resolution

    def resolve_pointer_target(self, arguments: dict[str, Any], allow_center: bool) -> dict[str, Any]:
        if str(arguments.get("element_id", "") or "").strip():
            return self._resolve_by_element_id(arguments)
        if str(arguments.get("target_text", "") or "").strip():
            return self._resolve_by_target_text(arguments)
        if arguments.get("box_2d") is not None:
            return self._resolve_by_box_2d(arguments)
        if arguments.get("x") is not None and arguments.get("y") is not None:
            return self._resolve_by_point(arguments)
        if allow_center:
            return self._foreground_center_target()
        return {
            "ok": False,
            "reason": "missing_target",
            "message": "Provide element_id, target_text, box_2d [y1,x1,y2,x2], or x and y.",
        }

    def _resolve_by_element_id(self, arguments: dict[str, Any]) -> dict[str, Any]:
        element_id = str(arguments.get("element_id", "")).strip().lower()
        snapshot_id = str(arguments.get("snapshot_id", "") or "").strip()
        snap = self.snapshots.get(snapshot_id) if snapshot_id else self.snapshots.latest()
        if snap is None:
            return {"ok": False, "reason": "no_snapshot", "message": "No snapshot available; call inspect_screen first."}
        current_rect = self._get_window_rect(snap.hwnd) if snap.hwnd else None
        stale = staleness_reason(snap, current_rect, time.monotonic(), self.snapshots.ttl_s)
        if stale:
            return {"ok": False, "reason": "stale_snapshot", "message": stale}
        for el in snap.elements:
            if el.element_id.lower() == element_id:
                cx, cy = el.center()
                return {
                    "ok": True,
                    "mode": "element_id",
                    "snapshot_id": snap.snapshot_id,
                    "element_id": el.element_id,
                    "display_text": el.text,
                    "window_title": snap.window_title,
                    "hwnd": snap.hwnd,
                    "x": cx + clamp_offset(arguments.get("offset_x", 0)),
                    "y": cy + clamp_offset(arguments.get("offset_y", 0)),
                    "box": el.box_dict(),
                }
        return {
            "ok": False,
            "reason": "no_match",
            "message": f"Element '{element_id}' was not found in snapshot {snap.snapshot_id}.",
        }

    def _resolve_by_target_text(self, arguments: dict[str, Any]) -> dict[str, Any]:
        target_text = str(arguments.get("target_text", "")).strip()
        raw_occ = arguments.get("occurrence")
        occurrence: int | None = None
        if raw_occ is not None and not isinstance(raw_occ, bool):
            try:
                occurrence = int(raw_occ)
            except (TypeError, ValueError):
                occurrence = None
        sid = str(arguments.get("snapshot_id") or "")
        snap = self.snapshots.get(sid) if sid else self.snapshots.latest()
        if not snap and sid:
            return {"ok": False, "reason": "no_snapshot"}
        if snap is None:
            fg = self._foreground_window_info()
            snap, _img, _status = self._capture_snapshot_and_image(fg, include_ocr=True, max_width=SCREENSHOT_DEFAULT_MAX_WIDTH)
        if snap is None:
            return {"ok": False, "reason": "no_snapshot", "message": "Could not capture screen for OCR lookup."}
        rect = self._get_window_rect(snap.hwnd) if snap.hwnd else None
        stale = staleness_reason(snap, rect, time.monotonic(), self.snapshots.ttl_s)
        if stale:
            return {"ok": False, "reason": "stale_snapshot", "message": stale}
        found = resolve_text_target(snap.elements, target_text, occurrence)
        if not found.get("ok"):
            return found
        el = found["element"]
        cx, cy = el.center()
        return {
            "ok": True,
            "mode": "target_text",
            "snapshot_id": snap.snapshot_id,
            "element_id": el.element_id,
            "display_text": el.text,
            "window_title": snap.window_title,
            "hwnd": snap.hwnd,
            "x": cx + clamp_offset(arguments.get("offset_x", 0)),
            "y": cy + clamp_offset(arguments.get("offset_y", 0)),
            "box": el.box_dict(),
        }

    def _resolve_by_box_2d(self, arguments: dict[str, Any]) -> dict[str, Any]:
        frame = self.frames.latest()
        sid = arguments.get("snapshot_id")
        if sid and (not self.snapshots.latest() or self.snapshots.latest().snapshot_id != sid):
            return {"ok": False, "reason": "stale_screenshot"}
        if frame is None:
            return {
                "ok": False,
                "reason": "no_screenshot",
                "message": "No screenshot available to map box_2d; call inspect_screen first.",
            }
        current_rect = self._get_window_rect(frame.hwnd) if frame.hwnd else None
        stale = frame_staleness_reason(frame, current_rect, time.monotonic(), self.snapshots.ttl_s)
        if stale:
            return {"ok": False, "reason": "stale_screenshot", "message": stale}
        mapped = box_2d_to_region_point(arguments.get("box_2d"), frame.region)
        if not mapped.get("ok"):
            return mapped
        x = int(mapped["x"]) + clamp_offset(arguments.get("offset_x", 0))
        y = int(mapped["y"]) + clamp_offset(arguments.get("offset_y", 0))
        hwnd = frame.hwnd or self._root_window_at(x, y)
        return {
            "ok": True,
            "mode": "box_2d",
            "snapshot_id": "",
            "element_id": "",
            "display_text": str(arguments.get("label", "") or "").strip(),
            "window_title": self._get_window_title(hwnd) or frame.window_title,
            "hwnd": hwnd,
            "x": x,
            "y": y,
            "box": mapped["box"],
            "box_2d": mapped["box_2d"],
        }

    def _resolve_by_point(self, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            x = int(arguments["x"]) + clamp_offset(arguments.get("offset_x", 0))
            y = int(arguments["y"]) + clamp_offset(arguments.get("offset_y", 0))
        except (TypeError, ValueError, KeyError):
            return {"ok": False, "reason": "bad_point", "message": "x and y must be integers."}
        hwnd = self._root_window_at(x, y)
        return {
            "ok": True,
            "mode": "point",
            "snapshot_id": "",
            "element_id": "",
            "display_text": str(arguments.get("label", "") or "").strip(),
            "window_title": self._get_window_title(hwnd),
            "hwnd": hwnd,
            "x": x,
            "y": y,
        }

    def _foreground_center_target(self) -> dict[str, Any]:
        fg = self._foreground_window_info()
        if fg is None:
            return {"ok": False, "reason": "no_foreground", "message": "No foreground window found."}
        b = fg["bounds"]
        return {
            "ok": True,
            "mode": "center",
            "hwnd": fg["_hwnd_int"],
            "element_id": "",
            "display_text": "",
            "window_title": fg["title"],
            "x": b["x"] + b["width"] // 2,
            "y": b["y"] + b["height"] // 2,
        }

    # ------------------------------------------------------------ Internal Capture & AHK

    def _capture_snapshot_and_image(
        self,
        target_win: dict[str, Any] | None,
        include_ocr: bool,
        max_width: int,
    ) -> tuple[ScreenSnapshot | None, dict[str, Any], str]:
        if not SCREEN_SCRIPT.is_file():
            raise FileNotFoundError(f"Missing screen capture script: {SCREEN_SCRIPT}")

        hwnd = int(target_win.get("_hwnd_int", 0)) if target_win else 0
        win_title = str(target_win.get("title", "Full Screen")) if target_win else "Full Screen"
        bounds = target_win.get("bounds") if target_win else None

        if not hwnd or not bounds or min(bounds["width"], bounds["height"]) < 40:
            raise RuntimeError("No usable target window")
        self._require_foreground(hwnd)
        bounds = self._get_window_rect(hwnd)
        if not bounds or min(bounds["width"], bounds["height"]) < 40:
            raise RuntimeError("Window unavailable")
        self.reset_capture()
        fd, img_path = tempfile.mkstemp(prefix="agenthotkey_screen_", suffix=".jpg")
        os.close(fd)
        try:
            cmd = [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(SCREEN_SCRIPT),
                "-WindowHandle", str(hwnd),
                "-MaxWidth",
                str(max_width),
                "-ImageOutPath",
                img_path,
            ]
            if isinstance(bounds, dict) and int(bounds.get("width", 0)) >= 40 and int(bounds.get("height", 0)) >= 40:
                cmd.extend([
                    "-X", str(int(bounds["x"])),
                    "-Y", str(int(bounds["y"])),
                    "-Width", str(int(bounds["width"])),
                    "-Height", str(int(bounds["height"])),
                ])
            if include_ocr:
                cmd.append("-IncludeOcr")

            proc = run_helper(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=SCREEN_SCRIPT_TIMEOUT_S,
                creationflags=CREATE_NO_WINDOW,
            )
            if proc.returncode != 0:
                err = proc.stderr.strip() or proc.stdout.strip()
                return None, {"error": f"Screen capture failed: {err[:240]}"}, "capture_failed"

            raw_out = proc.stdout.strip()
            payload = json.loads(raw_out) if raw_out else {}
            self._require_foreground(hwnd)
            region = payload.get("region")
            if region != bounds or bounds != self._get_window_rect(hwnd):
                raise RuntimeError("Window changed during capture or exceeds capture limits")
            data = Path(img_path).read_bytes()
            if not data or len(data) > SCREENSHOT_MAX_BYTES:
                raise RuntimeError("Missing or oversized JPEG. Retry with smaller max_width.")
            self.frames.set(hwnd=hwnd, window_title=win_title, region=region)
            elements = build_elements(payload.get("lines"))
            snap = self.snapshots.add(hwnd=hwnd, window_title=win_title, region=region, elements=elements)

            img_info: dict[str, Any] = {
                "width": int(payload.get("width", 0) or 0),
                "height": int(payload.get("height", 0) or 0),
                "mime_type": "image/jpeg",
            }
            img_info["image_jpeg_b64"] = base64.b64encode(data).decode("ascii")
            return snap, img_info, str(payload.get("ocr_status", "ok"))
        finally:
            try:
                if os.path.exists(img_path):
                    os.remove(img_path)
            except OSError:
                pass

    def _after_action_result(self, target: dict[str, Any], action: str) -> dict[str, Any]:
        self.reset_capture()
        pause(AFTER_ACTION_DELAY_S)
        try:
            fg = self._foreground_window_info()
            snap, img_info, status = self._capture_snapshot_and_image(
                fg, include_ocr=True, max_width=SCREENSHOT_DEFAULT_MAX_WIDTH)
            if snap is None:
                raise RuntimeError(img_info.get("error", status))
        except Stopped:
            raise
        except Exception as exc:
            return {"ok": True, action: True, "observation_failed": True, "error": str(exc)}
        result: dict[str, Any] = {
            "ok": True,
            action: True,
            "element_id": target.get("element_id", ""),
            "display_text": target.get("display_text", ""),
            "point": {"x": target["x"], "y": target["y"]},
        }
        if snap is not None:
            result["after"] = {"ocr_status": status, **self._snapshot_payload(snap, AFTER_ACTION_ELEMENT_LIMIT)}
        else:
            result["after"] = {"ocr_status": status}
        result.update(img_info)
        return result

    @staticmethod
    def _snapshot_payload(snapshot: ScreenSnapshot, limit: int = 140) -> dict[str, Any]:
        return {
            "snapshot_id": snapshot.snapshot_id,
            "window_title": snapshot.window_title,
            "region": snapshot.region,
            "element_count": len(snapshot.elements),
            "elements": [el.compact_line() for el in snapshot.elements[:limit]],
        }

    def _execute_ahk_send(self, text: str, *, hwnd: int, literal=False) -> None:
        if not SEND_KEYS_AHK_SCRIPT.is_file():
            raise FileNotFoundError(f"Missing AHK script: {SEND_KEYS_AHK_SCRIPT}")
        units = literal_units(text) if literal else build_send_units(text)
        if not units:
            raise ValueError("Keystroke payload has nothing to type")
        delay_ms = plan_typing_delay_ms(len(units), self.human_typing)
        payload = "\n".join(units) if delay_ms > 0 else "".join(units)

        fd, temp_path = tempfile.mkstemp(prefix="agenthotkey_keys_", suffix=".txt")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
            result = run_helper(
                [str(self.ahk_executable()), str(SEND_KEYS_AHK_SCRIPT), temp_path, self.send_mode, str(delay_ms), str(hwnd)],
                capture_output=True,
                text=True,
                timeout=AHK_TIMEOUT_S + len(units) * (delay_ms + 20) / 1000,
                creationflags=CREATE_NO_WINDOW,
            )
            if result.returncode != 0:
                raise RuntimeError(f"send_keys.ahk failed with code {result.returncode}: {result.stderr.strip()}")
        finally:
            try:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
            except OSError:
                pass

    def _run_mouse_ahk(self, args: list[str], hwnd: int) -> None:
        if not MOUSE_AHK_SCRIPT.is_file():
            raise FileNotFoundError(f"Missing AHK script: {MOUSE_AHK_SCRIPT}")
        result = run_helper(
            [str(self.ahk_executable()), str(MOUSE_AHK_SCRIPT), *args, str(hwnd)],
            capture_output=True,
            text=True,
            timeout=MOUSE_AHK_TIMEOUT_S,
            creationflags=CREATE_NO_WINDOW,
        )
        if result.returncode != 0:
            raise RuntimeError(f"mouse_action.ahk '{args[0]}' failed with code {result.returncode}")

    def _run_window_ahk(self, mode: str, target: str) -> dict[str, Any]:
        if not WINDOW_AHK_SCRIPT.is_file():
            raise FileNotFoundError(f"Missing AHK script: {WINDOW_AHK_SCRIPT}")
        lookup = WINDOW_TITLE_HINTS.get(target.lower(), target)
        result = run_helper(
            [str(self.ahk_executable()), str(WINDOW_AHK_SCRIPT), mode, lookup],
            capture_output=True,
            text=True,
            timeout=WINDOW_AHK_TIMEOUT_S,
            creationflags=CREATE_NO_WINDOW,
        )
        if result.returncode == 0:
            return {"ok": True, "action": mode, "target": lookup}
        if result.returncode == 4:
            raise RuntimeError(f"No open window matching '{target}' was found")
        raise RuntimeError(f"window_action.ahk '{mode}' failed with code {result.returncode}")

    def _launch_application(self, target: str) -> dict[str, Any]:
        executable = APP_LAUNCH_ALIASES.get(target.strip().lower(), target.strip())
        resolved = shutil.which(executable)
        check()
        try:
            if resolved:
                subprocess.Popen([resolved], creationflags=CREATE_NO_WINDOW)
            elif os.name == "nt" and hasattr(os, "startfile"):
                os.startfile(executable)  # type: ignore[attr-defined]
            else:
                subprocess.Popen([executable])
        except OSError as exc:
            raise RuntimeError(f"Could not launch '{target}': {exc}") from exc
        return {"ok": True, "action": "launch_app", "launched": executable}

    def _require_foreground(self, hwnd):
        check()
        if not hwnd or self._foreground_hwnd() != hwnd:
            raise RuntimeError("Foreground window changed")

    def _verify_target(self, target):
        hwnd = target["hwnd"]
        self._require_foreground(hwnd)
        if self._root_window_at(target["x"], target["y"]) != hwnd:
            raise RuntimeError("Point outside intended window or obscured")
        rect = self._get_window_rect(hwnd)
        if not rect:
            raise RuntimeError("Window unavailable")
        if target["mode"] in ("target_text", "element_id", "box_2d"):
            frame = self.frames.latest() if target["mode"] == "box_2d" else self.snapshots.get(target["snapshot_id"])
            if not frame or frame.region != rect:
                raise RuntimeError("Target moved")

    def _focus_hwnd(self, hwnd: int) -> None:
        if hwnd <= 0 or hwnd == self._foreground_hwnd():
            return
        self._run_window_ahk("focus", f"ahk_id {hwnd}")
        pause(FOCUS_SETTLE_S)
        self._require_foreground(hwnd)

    @staticmethod
    def _clamp_width(raw: Any) -> int:
        try:
            val = int(raw) if raw is not None and not isinstance(raw, bool) else SCREENSHOT_DEFAULT_MAX_WIDTH
        except (TypeError, ValueError):
            val = SCREENSHOT_DEFAULT_MAX_WIDTH
        return max(SCREENSHOT_MIN_WIDTH, min(val, SCREENSHOT_MAX_WIDTH))

    # ------------------------------------------------------------ Win32 Enumeration

    def _find_target_window(self, window_query: str) -> dict[str, Any] | None:
        if window_query:
            matches = filter_windows_list(self._enumerate_win32_windows(), query=window_query, include_minimized=False)
            return matches[0] if len(matches) == 1 else None
        return self._foreground_window_info()

    def _visible_window_titles(self) -> list[str]:
        wins = filter_windows_list(self._enumerate_win32_windows(), include_minimized=False)
        return [str(w["title"]) for w in wins[:MAX_VISIBLE_WINDOWS_LISTED] if w.get("title")]

    @staticmethod
    def _foreground_hwnd() -> int:
        if not is_windows():
            return 0
        return int(ctypes.windll.user32.GetForegroundWindow() or 0)

    @staticmethod
    def _get_window_title(hwnd: int) -> str:
        if hwnd <= 0 or not is_windows():
            return ""
        user32 = ctypes.windll.user32
        length = int(user32.GetWindowTextLengthW(wintypes.HWND(hwnd)) or 0)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(wintypes.HWND(hwnd), buf, length + 1)
        return buf.value.strip()

    @staticmethod
    def _get_window_rect(hwnd: int) -> dict[str, int] | None:
        if hwnd <= 0 or not is_windows():
            return None
        user32 = ctypes.windll.user32
        if not user32.IsWindow(wintypes.HWND(hwnd)):
            return None
        rect = wintypes.RECT()
        if not user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
            return None
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        if w <= 0 or h <= 0:
            return None
        return {"x": int(rect.left), "y": int(rect.top), "width": int(w), "height": int(h)}

    @staticmethod
    def _root_window_at(x: int, y: int) -> int:
        if not is_windows():
            return 0
        user32 = ctypes.windll.user32
        pt = wintypes.POINT(int(x), int(y))
        hwnd = int(user32.WindowFromPoint(pt) or 0)
        if not hwnd:
            return 0
        root = int(user32.GetAncestor(wintypes.HWND(hwnd), GA_ROOT) or 0)
        return root or hwnd

    def _foreground_window_info(self) -> dict[str, Any] | None:
        hwnd = self._foreground_hwnd()
        if not hwnd:
            return None
        rect = self._get_window_rect(hwnd)
        if rect is None:
            return None
        return {"_hwnd_int": hwnd, "title": self._get_window_title(hwnd), "bounds": rect, "is_foreground": True}

    def _enumerate_win32_windows(self) -> list[dict[str, Any]]:
        if not is_windows():
            return []
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        fg_hwnd = self._foreground_hwnd()
        windows: list[dict[str, Any]] = []

        enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _callback(hwnd_val: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd_val):
                return True
            title = self._get_window_title(hwnd_val)
            if not title:
                return True
            rect = self._get_window_rect(hwnd_val)
            if rect is None:
                return True
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd_val, ctypes.byref(pid))
            proc_name = self._process_name_for_pid(kernel32, int(pid.value))
            cls_buf = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd_val, cls_buf, 128)
            if user32.IsIconic(hwnd_val):
                state = "minimized"
            elif user32.IsZoomed(hwnd_val):
                state = "maximized"
            else:
                state = "normal"
            windows.append({
                "_hwnd_int": int(hwnd_val),
                "hwnd": hex(int(hwnd_val)),
                "pid": int(pid.value),
                "process_name": proc_name,
                "title": title,
                "class_name": cls_buf.value,
                "state": state,
                "is_foreground": int(hwnd_val) == fg_hwnd,
                "bounds": rect,
            })
            return len(windows) < MAX_WINDOWS_RETURNED * 2

        user32.EnumWindows(enum_proc_type(_callback), 0)
        return windows

    @staticmethod
    def _process_name_for_pid(kernel32: Any, pid: int) -> str:
        if pid <= 0:
            return ""
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(512)
            buf = ctypes.create_unicode_buffer(512)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return Path(buf.value).name
            return ""
        finally:
            kernel32.CloseHandle(handle)
