"""Unit tests for OCR element indexing, box_2d mapping, snapshot staleness, and AHK payload escaping."""

from __future__ import annotations

import pytest

from agenthotkey.ahk_payload import build_send_units, plan_typing_delay_ms
from agenthotkey.screen_elements import (
    SnapshotCache,
    box_2d_to_region_point,
    build_elements,
    resolve_text_target,
    staleness_reason,
)


def test_build_elements_sorts_top_to_bottom_and_assigns_ids() -> None:
    raw = [
        {"text": "Bottom", "x": 10, "y": 200, "w": 50, "h": 20},
        {"text": "  Top   Right ", "x": 150, "y": 10, "w": 60, "h": 20},
        {"text": "Top Left", "x": 10, "y": 12, "w": 60, "h": 20},
        {"text": "   ", "x": 0, "y": 0, "w": 10, "h": 10},
    ]
    els = build_elements(raw)
    assert [e.element_id for e in els] == ["e1", "e2", "e3"]
    assert [e.text for e in els] == ["Top Left", "Top Right", "Bottom"]


def test_resolve_text_target_handles_exact_substring_and_ambiguity() -> None:
    els = build_elements([
        {"text": "Family Groupchat", "x": 20, "y": 40, "w": 120, "h": 24},
        {"text": "Oğuz Bey", "x": 20, "y": 80, "w": 100, "h": 24},
        {"text": "Oğuz Bey (Work)", "x": 20, "y": 120, "w": 140, "h": 24},
    ])
    exact = resolve_text_target(els, "Oğuz Bey")
    assert exact["ok"] is True
    assert exact["element"].element_id == "e2"

    ambig = resolve_text_target(els, "Oğuz")
    assert ambig["ok"] is False
    assert ambig["reason"] == "ambiguous"
    assert len(ambig["candidates"]) == 2

    second = resolve_text_target(els, "Oğuz", occurrence=2)
    assert second["ok"] is True
    assert second["element"].element_id == "e3"


def test_box_2d_maps_normalized_coordinates_to_physical_region() -> None:
    region = {"x": 100, "y": 200, "width": 1000, "height": 500}
    mapped = box_2d_to_region_point([500, 200, 700, 400], region)
    assert mapped["ok"] is True
    assert mapped["x"] == 400  # 100 + 300
    assert mapped["y"] == 500  # 200 + 300
    assert mapped["box"] == {"x": 300, "y": 450, "w": 200, "h": 100}


def test_box_2d_rejects_out_of_range_values() -> None:
    res = box_2d_to_region_point([-10, 0, 500, 500], {"x": 0, "y": 0, "width": 1920, "height": 1080})
    assert res["ok"] is False
    assert res["reason"] == "bad_box"


def test_snapshot_staleness_detects_ttl_and_window_move() -> None:
    cache = SnapshotCache(ttl_s=30.0)
    snap = cache.add(hwnd=42, window_title="WhatsApp", region={"x": 0, "y": 0, "width": 800, "height": 600}, elements=[], now=100.0)
    assert staleness_reason(snap, {"x": 5, "y": 0, "width": 800, "height": 600}, now=110.0, ttl_s=30.0) == ""
    assert "moved or resized" in staleness_reason(snap, {"x": 50, "y": 0, "width": 800, "height": 600}, now=110.0, ttl_s=30.0)
    assert "expired" in staleness_reason(snap, {"x": 0, "y": 0, "width": 800, "height": 600}, now=135.0, ttl_s=30.0)


def test_ahk_payload_escapes_special_chars_and_translates_brace_tokens() -> None:
    units = build_send_units("Oğuz! +100% {^a}{Backspace}Hello{^Enter}")
    assert "".join(units) == "Oğuz{!} {+}100% ^a{Backspace}Hello^{Enter}"
    assert plan_typing_delay_ms(20, False) == 0
    assert plan_typing_delay_ms(20, True) > 0


def test_ahk_payload_rejects_oversized_text() -> None:
    with pytest.raises(ValueError):
        build_send_units("a" * 9000)
