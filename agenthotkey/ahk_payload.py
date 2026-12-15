"""Builds safe AutoHotkey v1.1 Send units from literal text and brace key tokens."""

from __future__ import annotations

import re

MAX_TEXT_CHARS = 8000
SPECIAL_LITERAL_CHARS = frozenset({"^", "+", "!", "#", "{", "}"})

# Matches brace tokens like {Enter}, {Tab}, {^a}, {^+Tab}, {!F4}, {Backspace 2}, {Alt down}
BRACE_TOKEN_RE = re.compile(r"\{([^{}\r\n]{1,32})\}")
MODIFIER_PREFIX_RE = re.compile(r"^([+!#^]+)(.+)$")
SIMPLE_MODIFIER_KEYS = frozenset({"^", "+", "!", "#"})

NAMED_KEYS = frozenset({
    "enter", "return", "tab", "space", "backspace", "bs", "delete", "del",
    "escape", "esc", "up", "down", "left", "right", "home", "end",
    "pgup", "pgdn", "insert", "ins", "appskey", "printscreen", "pause",
    "capslock", "numlock", "scrolllock", "lwin", "rwin",
    "f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9", "f10", "f11", "f12",
    "volume_up", "volume_down", "volume_mute",
    "media_next", "media_prev", "media_stop", "media_play_pause",
})


def _translate_brace_token(inner: str) -> str:
    """Converts a normalized AgentHotkey brace token into valid AHK v1.1 Send syntax."""
    stripped = inner.strip()
    if not stripped:
        return "{{}{}}"

    # Direct literal brace escapes like {{} or {}}
    if stripped in ("{", "}"):
        return f"{{{stripped}}}"

    # Combined modifier token, e.g. {^a}, {^Enter}, {^+Tab}, {!F4}
    mod_match = MODIFIER_PREFIX_RE.match(stripped)
    if mod_match:
        mods, remainder = mod_match.group(1), mod_match.group(2).strip()
        if remainder and len(mods) <= 4:
            if len(remainder) == 1 and remainder not in SPECIAL_LITERAL_CHARS:
                return f"{mods}{remainder}"
            if remainder.lower().split()[0] in NAMED_KEYS:
                return f"{mods}{{{remainder}}}"

    first_word = stripped.lower().split()[0]
    if first_word in NAMED_KEYS or first_word in ("alt", "ctrl", "control", "shift", "lalt", "ralt", "lctrl", "rctrl", "lshift", "rshift"):
        return f"{{{stripped}}}"

    # Single literal special char inside braces, e.g. {!}
    if len(stripped) == 1 and stripped in SPECIAL_LITERAL_CHARS:
        return f"{{{stripped}}}"

    # Unknown brace sequence: treat literally so AHK does not choke.
    return "{{}" + "".join(_escape_literal_char(ch) for ch in inner) + "{}}"


def _escape_literal_char(ch: str) -> str:
    if ch == "\n":
        return "{Enter}"
    if ch == "\t":
        return "{Tab}"
    if ch in SPECIAL_LITERAL_CHARS:
        return f"{{{ch}}}"
    return ch


def build_send_units(text: str) -> list[str]:
    """Splits text into pre-escaped AHK v1.1 Send units."""
    if not isinstance(text, str):
        raise ValueError("Keystroke text must be a string")
    if len(text) > MAX_TEXT_CHARS:
        raise ValueError(f"Keystroke text exceeds maximum of {MAX_TEXT_CHARS} characters")

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    units: list[str] = []
    cursor = 0
    length = len(normalized)

    for match in BRACE_TOKEN_RE.finditer(normalized):
        start, end = match.span()
        if start > cursor:
            for ch in normalized[cursor:start]:
                units.append(_escape_literal_char(ch))
        units.append(_translate_brace_token(match.group(1)))
        cursor = end

    if cursor < length:
        for ch in normalized[cursor:]:
            units.append(_escape_literal_char(ch))

    return units


def plan_typing_delay_ms(unit_count: int, human_typing: bool) -> int:
    """Returns per-unit pacing delay in milliseconds (0 = instant burst)."""
    if not human_typing or unit_count <= 1:
        return 0
    if unit_count <= 80:
        return 18
    if unit_count <= 250:
        return 10
    return 5


def literal_units(text: str) -> list[str]:
    if not text or len(text) > MAX_TEXT_CHARS or any(ord(ch) < 32 for ch in text):
        raise ValueError("Expected single-line literal text")
    return [_escape_literal_char(ch) for ch in text]
