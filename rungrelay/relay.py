"""Shared relay engine: rung health, routing plan and prompt execution."""
from http.client import HTTPException
import subprocess
import time

from .limits import deadline
from .providers import Limited
from .routing import order, remaining
from .store import record_call

ERRORS = (OSError, subprocess.SubprocessError, HTTPException, ValueError,
          KeyError, TypeError, IndexError)


def health(r, state, checks_ok, usage, now):
    """Return (status, limited_until)."""
    until = state.get(r["name"], {}).get("limited_until", 0)
    if not r.get("enabled", True):
        return "disabled", None
    if not checks_ok:
        return "unconfigured", None
    if until > now:
        return "cooldown", until
    # Real usage at 100% with a known reset is a cooldown too.
    if usage and remaining(usage) == 0:
        resets = [w.get("resets_at") for w in usage.values()
                  if isinstance(w, dict) and w.get("used", 0) >= 100 and w.get("resets_at")]
        if resets and max(resets) > now:
            return "cooldown", max(resets)
    return "ready", None


def plan(rungs, state, mode, now, checks_fn, usage_fn):
    """Rows in ladder order plus the routing order of healthy rungs."""
    rows, healthy, usages = [], [], {}
    for r in rungs:
        usage = usage_fn(r)
        if usage:
            usages[r["name"]] = usage
        status, until = health(r, state, all(checks_fn(r).values()), usage, now)
        rows.append(dict(rung=r, status=status, limited_until=until, usage=usage))
        if status == "ready":
            healthy.append(r)
    route = order(healthy, state, mode, usages, now, [r["name"] for r in rungs])
    return rows, route


def attempt(route, state, prompt, answer_fn, on_fail=None, now_fn=None):
    """Try rungs in route order. Returns (rung, answer) or (None, None)."""
    now_fn = now_fn or (lambda: time.time())
    for r in route:
        name = r["name"]
        try:
            result = answer_fn(r, prompt)
            if not isinstance(result, str) or not result.strip():
                raise ValueError
        except Limited as exc:
            until = deadline(exc.message, now_fn(), exc.retry)
            reason = "quota limit"
        except ERRORS:
            until = now_fn() + 60
            reason = "provider unavailable or invalid response"
        else:
            record_call(state, name, now_fn())
            return r, result
        state.setdefault(name, {})["limited_until"] = until
        if on_fail:
            on_fail(r, reason, until)
    return None, None
