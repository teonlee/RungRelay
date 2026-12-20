"""Menu bar label model (pure, cross-platform, unit-tested).

Approved look:
  * Normal: brand-coloured number + small lowercase subscript badge in the
    same colour. No pills, bars or dots.          42g  91u  33g  100u  99  5.27
  * Exhausted / cooldown only: a small red dot right before the
    brand-coloured countdown + badge.             ● 45m   ● 1:20   ● 2d4h
  * When the cooldown expires the plain number returns (no dot).
"""
import math

from .routing import remaining

RED = "#FF3B30"


def countdown(seconds):
    """<1h -> '45m', 1-24h -> '1:20' (h:mm), >=24h -> '2d4h'."""
    seconds = max(0, int(math.ceil(seconds)))
    if seconds < 3600:
        return f"{max(1, math.ceil(seconds / 60))}m" if seconds else "0m"
    if seconds < 86400:
        return f"{seconds // 3600}:{seconds % 3600 // 60:02d}"
    return f"{seconds // 86400}d{seconds % 86400 // 3600}h"


def item(rung, now):
    """One menu bar segment for a rung from /api/status, or None to hide it."""
    status = rung.get("status")
    if status == "disabled":
        return None
    seg = {"name": rung["name"], "badge": rung.get("badge", ""),
           "color": rung.get("color", "#A78BFA"), "dot": False, "dim": False}
    if status == "cooldown" and rung.get("limited_until"):
        left = rung["limited_until"] - now
        if left > 0:
            seg.update(dot=True, text=countdown(left))
            return seg
    usage = rung.get("usage") or {}
    rem = remaining(usage)
    if isinstance(usage.get("credit"), (int, float)):
        seg["text"] = f"{usage['credit']:.2f}"
    elif rem is not None:
        seg["text"] = str(int(round(rem)))
    elif rung.get("type") == "ollama" and status == "ready":
        seg["text"] = "∞"  # local model: no quota
    else:
        seg["text"] = "–"  # honest: usage unavailable
        seg["dim"] = status != "ready"
    return seg


def items(status, now):
    return [s for s in (item(r, now) for r in status.get("rungs", [])) if s]


def plain(segments):
    """Plain-text rendering, e.g. '42g 91u ●2d4h 100u 99 5.27'."""
    return "  ".join(("● " if s["dot"] else "") + s["text"] + s["badge"] for s in segments)
