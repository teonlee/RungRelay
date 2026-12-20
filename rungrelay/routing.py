"""The three routing modes. Pure functions, easy to test.

Each function receives the *healthy* rungs (enabled, configured and not in
cooldown) in configured priority order and returns the order in which they
should be tried for the next request. Failover always continues down the
returned list, so a quota error on the first pick still reaches a rung that
works.
"""
from .store import MODES, calls_since

FIVE_HOURS = 5 * 3600


def remaining(usage):
    """Remaining quota % from known 5h / 7d windows, or None if unknown."""
    if not usage:
        return None
    used = [w["used"] for k, w in usage.items()
            if k in ("5h", "7d") and isinstance(w, dict) and isinstance(w.get("used"), (int, float))]
    return None if not used else max(0.0, 100.0 - max(used))


def priority(healthy, state, usages, now, ladder):
    """Strict #1 -> #N. Because every request starts from the top, a
    higher rung is used again as soon as its reset time has passed."""
    return list(healthy)


def round_robin(healthy, state, usages, now, ladder):
    """Rotate through healthy rungs: start just after the most recently used
    rung in ladder order. Cooled-down rungs are skipped but keep their slot."""
    used = [(state.get(n, {}).get("last_used", 0), -i, n) for i, n in enumerate(ladder)
            if isinstance(state.get(n), dict)]
    last = max(used, default=(0, 0, None))
    if not last[0]:
        return list(healthy)
    pos = ladder.index(last[2])
    index = {n: i for i, n in enumerate(ladder)}
    after = [r for r in healthy if index.get(r["name"], -1) > pos]
    return after + [r for r in healthy if index.get(r["name"], -1) <= pos]


def balanced(healthy, state, usages, now, ladder):
    """Rungs with known 5h / 7d usage come first, highest remaining % first.
    Rungs without usage data follow, fewest local calls (last 5h) first.
    Ties keep priority order (sorts are stable)."""
    def key(r):
        rem = remaining(usages.get(r["name"]))
        if rem is not None:
            return (0, -rem)
        return (1, calls_since(state.get(r["name"], {}), now - FIVE_HOURS))
    return sorted(healthy, key=key)


ROUTERS = {"priority": priority, "round-robin": round_robin, "balanced": balanced}
assert tuple(ROUTERS) == MODES


def order(healthy, state, mode="priority", usages=None, now=0, ladder=None):
    ladder = ladder if ladder is not None else [r["name"] for r in healthy]
    return ROUTERS[mode](healthy, state, usages or {}, now, ladder)
