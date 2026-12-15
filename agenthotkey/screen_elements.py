"""OCR element indexing, snapshot staleness checks, and normalized box_2d pixel mapping."""

from __future__ import annotations

from dataclasses import dataclass
import math
import time
from typing import Any

MAX_ELEMENTS = 140
MAX_CACHED_SNAPSHOTS = 10
DEFAULT_SNAPSHOT_TTL_S = 30.0
MAX_WINDOW_DRIFT_PX = 12
MAX_OFFSET_PX = 300
MAX_CANDIDATES = 6
BOX_2D_SCALE = 1000.0


@dataclass(frozen=True)
class ScreenElement:
    element_id: str
    text: str
    x: int
    y: int
    w: int
    h: int

    def center(self) -> tuple[int, int]:
        return self.x + self.w // 2, self.y + self.h // 2

    def box_dict(self) -> dict[str, int]:
        return {"x": self.x, "y": self.y, "w": self.w, "h": self.h}

    def compact_line(self) -> str:
        return f"{self.element_id}: \"{self.text}\" [{self.x},{self.y},{self.w}x{self.h}]"


@dataclass(frozen=True)
class ScreenSnapshot:
    snapshot_id: str
    created_at: float
    hwnd: int
    window_title: str
    region: dict[str, int]
    elements: tuple[ScreenElement, ...]


@dataclass(frozen=True)
class ScreenshotFrame:
    created_at: float
    hwnd: int
    window_title: str
    region: dict[str, int]


class SnapshotCache:
    """Bounded in-memory cache of recent OCR snapshots."""

    def __init__(self, max_items: int = MAX_CACHED_SNAPSHOTS, ttl_s: float = DEFAULT_SNAPSHOT_TTL_S) -> None:
        self._max_items = max(1, max_items)
        self.ttl_s = max(1.0, ttl_s)
        self._counter = 0
        self._items: list[ScreenSnapshot] = []

    def add(
        self,
        hwnd: int,
        window_title: str,
        region: dict[str, int],
        elements: list[ScreenElement],
        now: float | None = None,
    ) -> ScreenSnapshot:
        self._counter += 1
        snap = ScreenSnapshot(
            snapshot_id=f"s{self._counter}",
            created_at=time.monotonic() if now is None else now,
            hwnd=hwnd,
            window_title=window_title,
            region=dict(region),
            elements=tuple(elements),
        )
        self._items.append(snap)
        if len(self._items) > self._max_items:
            self._items = self._items[-self._max_items :]
        return snap

    def clear(self):
        self._items.clear()

    def latest(self) -> ScreenSnapshot | None:
        return self._items[-1] if self._items else None

    def get(self, snapshot_id: str) -> ScreenSnapshot | None:
        clean = snapshot_id.strip().lower()
        for snap in reversed(self._items):
            if snap.snapshot_id.lower() == clean:
                return snap
        return None

    def invalidate_window(self, hwnd: int) -> None:
        if hwnd <= 0:
            return
        self._items = [snap for snap in self._items if snap.hwnd != hwnd]


class FrameMemo:
    """Stores the screen region of the latest screenshot seen by the vision model."""

    def __init__(self) -> None:
        self._latest: ScreenshotFrame | None = None

    def set(
        self,
        hwnd: int,
        window_title: str,
        region: dict[str, int],
        now: float | None = None,
    ) -> ScreenshotFrame:
        frame = ScreenshotFrame(
            created_at=time.monotonic() if now is None else now,
            hwnd=hwnd,
            window_title=window_title,
            region=dict(region),
        )
        self._latest = frame
        return frame

    def latest(self) -> ScreenshotFrame | None:
        return self._latest


def build_elements(raw_lines: Any, limit: int = MAX_ELEMENTS) -> list[ScreenElement]:
    """Converts raw OCR lines into sorted, bounded ScreenElement records (e1..eN)."""
    if not isinstance(raw_lines, list):
        return []
    cleaned: list[tuple[int, int, str, int, int, int, int]] = []
    for item in raw_lines:
        if not isinstance(item, dict):
            continue
        text = " ".join(str(item.get("text", "") or "").split())
        if not text:
            continue
        try:
            x = int(item.get("x", 0))
            y = int(item.get("y", 0))
            w = max(1, int(item.get("w", 1)))
            h = max(1, int(item.get("h", 1)))
        except (TypeError, ValueError):
            continue
        cleaned.append((y // 8, x, text, x, y, w, h))

    cleaned.sort(key=lambda row: (row[0], row[1]))
    elements: list[ScreenElement] = []
    for idx, (_band, _sort_x, text, x, y, w, h) in enumerate(cleaned[: max(1, limit)], start=1):
        elements.append(ScreenElement(element_id=f"e{idx}", text=text, x=x, y=y, w=w, h=h))
    return elements


def clamp_offset(value: Any) -> int:
    if value is None or isinstance(value, bool):
        return 0
    try:
        num = int(value)
    except (TypeError, ValueError):
        return 0
    return max(-MAX_OFFSET_PX, min(num, MAX_OFFSET_PX))


def staleness_reason(
    snapshot: ScreenSnapshot,
    current_rect: dict[str, int] | None,
    now: float,
    ttl_s: float = DEFAULT_SNAPSHOT_TTL_S,
) -> str:
    if (now - snapshot.created_at) > ttl_s:
        return f"Snapshot {snapshot.snapshot_id} expired; call inspect_screen again."
    if snapshot.hwnd > 0 and current_rect is None:
        return "Window no longer available; inspect again."
    if snapshot.hwnd > 0 and current_rect is not None:
        if _rect_drifted(snapshot.region, current_rect):
            return f"Window moved or resized since snapshot {snapshot.snapshot_id}; call inspect_screen again."
    return ""


def frame_staleness_reason(
    frame: ScreenshotFrame,
    current_rect: dict[str, int] | None,
    now: float,
    ttl_s: float = DEFAULT_SNAPSHOT_TTL_S,
) -> str:
    if (now - frame.created_at) > ttl_s:
        return "Latest screenshot expired; call inspect_screen again."
    if frame.hwnd > 0 and current_rect is None:
        return "Window no longer available; inspect again."
    if frame.hwnd > 0 and current_rect is not None:
        if _rect_drifted(frame.region, current_rect):
            return "Window moved or resized since the latest screenshot; call inspect_screen again."
    return ""


def _rect_drifted(old: dict[str, int], new: dict[str, int]) -> bool:
    for key in ("x", "y", "width", "height"):
        if abs(int(old.get(key, 0)) - int(new.get(key, 0))) > MAX_WINDOW_DRIFT_PX:
            return True
    return False


def resolve_text_target(
    elements: tuple[ScreenElement, ...] | list[ScreenElement],
    target_text: str,
    occurrence: int | None = None,
) -> dict[str, Any]:
    """Finds an element by exact or substring text match with disambiguation support."""
    needle = " ".join(str(target_text or "").split()).lower()
    if not needle:
        return {"ok": False, "reason": "empty_target", "message": "target_text must not be empty."}

    exact = [el for el in elements if el.text.lower() == needle]
    matches = exact if exact else [el for el in elements if needle in el.text.lower()]
    if not matches:
        return {
            "ok": False,
            "reason": "no_match",
            "message": f"No on-screen text matched '{target_text}'.",
        }

    if occurrence is not None:
        if 1 <= occurrence <= len(matches):
            chosen = matches[occurrence - 1]
            return {"ok": True, "element": chosen}
        return {
            "ok": False,
            "reason": "bad_occurrence",
            "message": f"occurrence={occurrence} is out of range (found {len(matches)} matches).",
        }

    if len(matches) == 1:
        return {"ok": True, "element": matches[0]}

    return {
        "ok": False,
        "reason": "ambiguous",
        "message": f"Multiple elements matched '{target_text}'; pass element_id or occurrence (1..{len(matches)}).",
        "candidates": [el.compact_line() for el in matches[:MAX_CANDIDATES]],
    }


def box_2d_to_region_point(raw_box: Any, region: dict[str, int]) -> dict[str, Any]:
    """Maps normalized [y1, x1, y2, x2] (0..1000) on a screenshot region to physical screen pixels."""
    if not isinstance(raw_box, (list, tuple)) or len(raw_box) != 4:
        return {"ok": False, "reason": "bad_box", "message": "box_2d must be a 4-number list [y1, x1, y2, x2]."}

    coords: list[float] = []
    for val in raw_box:
        if isinstance(val, bool):
            return {"ok": False, "reason": "bad_box", "message": "box_2d values must be numbers."}
        try:
            num = float(val)
        except (TypeError, ValueError):
            return {"ok": False, "reason": "bad_box", "message": "box_2d values must be numbers."}
        if not math.isfinite(num) or num < 0.0 or num > BOX_2D_SCALE:
            return {"ok": False, "reason": "bad_box", "message": "box_2d values must be between 0 and 1000."}
        coords.append(num)

    y1, x1, y2, x2 = coords
    if y1 > y2:
        y1, y2 = y2, y1
    if x1 > x2:
        x1, x2 = x2, x1

    reg_x = int(region.get("x", 0))
    reg_y = int(region.get("y", 0))
    reg_w = max(1, int(region.get("width", 1)))
    reg_h = max(1, int(region.get("height", 1)))

    px_x1 = reg_x + int(round((x1 / BOX_2D_SCALE) * reg_w))
    px_y1 = reg_y + int(round((y1 / BOX_2D_SCALE) * reg_h))
    px_x2 = reg_x + int(round((x2 / BOX_2D_SCALE) * reg_w))
    px_y2 = reg_y + int(round((y2 / BOX_2D_SCALE) * reg_h))

    px_x1 = min(px_x1, reg_x + reg_w - 1)
    px_y1 = min(px_y1, reg_y + reg_h - 1)
    box_w = max(1, px_x2 - px_x1)
    box_h = max(1, px_y2 - px_y1)
    center_x = px_x1 + box_w // 2
    center_y = px_y1 + box_h // 2

    return {
        "ok": True,
        "x": center_x,
        "y": center_y,
        "box": {"x": px_x1, "y": px_y1, "w": box_w, "h": box_h},
        "box_2d": [round(y1, 1), round(x1, 1), round(y2, 1), round(x2, 1)],
    }
