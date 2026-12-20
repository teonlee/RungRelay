"""Config, state and event files. Standard library only."""
import json
import os
from pathlib import Path
import re
import tempfile
import time

from .providers import CLI

MODES = ("priority", "round-robin", "balanced")
TYPES = (*CLI, "ollama", "openai-compat")
BADGE = re.compile(r"[a-z0-9]{0,2}")
COLOR = re.compile(r"#[0-9A-Fa-f]{6}")
DEFAULT_COLORS = {"claude-cli": "#F97316", "codex-cli": "#22C55E", "grok": "#38BDF8",
                  "openai-compat": "#A78BFA", "ollama": "#14B8A6"}
WEEK = 7 * 86400


def location(env, default, filename):
    return Path(os.getenv(env) or Path.home() / default) / "rungrelay" / filename


def default_config_path():
    return location("XDG_CONFIG_HOME", ".config", "config.json")


def state_path():
    return location("XDG_STATE_HOME", ".local/state", "state.json")


def validate(obj):
    if any(k.lower() == "api_key" for k in obj):
        raise ValueError("Raw api_key forbidden. Use api_key_env.")
    return obj


def check_config(config):
    if not isinstance(config, dict) or not isinstance(config.get("rungs"), list):
        raise ValueError("Expected a rungs array")
    if config.get("mode", "priority") not in MODES:
        raise ValueError("mode must be one of " + ", ".join(MODES))
    if not isinstance(config.get("claude_usage", True), bool):
        raise ValueError("claude_usage must be true or false")
    ttl = config.get("claude_usage_ttl", 300)
    if isinstance(ttl, bool) or not isinstance(ttl, (int, float)) or not 0 < ttl <= 86400:
        raise ValueError("claude_usage_ttl must be seconds (minimum effective value 300)")
    names = {"all"}
    for r in config["rungs"]:
        if (not isinstance(r, dict) or not isinstance(r.get("name"), str)
                or not r["name"].isprintable() or not r["name"].strip()
                or r["name"] in names or r.get("type") not in TYPES
                or not isinstance(r.get("enabled", True), bool)
                or any(not isinstance(r.get(k, ""), str)
                       for k in ("dir", "model", "base_url", "api_key_env", "label"))):
            raise ValueError("Invalid rung or duplicate/reserved name")
        if not isinstance(r.get("badge", ""), str) or not BADGE.fullmatch(r.get("badge", "")):
            raise ValueError("badge must be 0-2 lowercase letters or digits")
        if "color" in r and not (isinstance(r["color"], str) and COLOR.fullmatch(r["color"])):
            raise ValueError("color must be a #RRGGBB hex value")
        if len(r.get("label", "")) > 120 or not r.get("label", "").isprintable():
            raise ValueError("label too long")
        names.add(r["name"])
    validate(config)
    return config


def load_config(path):
    config = json.loads(Path(path).read_text(encoding="utf8"), object_hook=validate)
    return check_config(config)


def load(path):
    """v0.1 compatible: return just the rungs list."""
    return load_config(path)["rungs"]


def save(path, data, indent=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w",
                                     encoding="utf8") as f:
        try:
            json.dump(data, f, indent=indent)
            f.close()
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def save_config(path, config):
    save(path, check_config(config), indent=2)


def load_state(file=None):
    file = file or state_path()
    state = json.loads(file.read_text()) if file.exists() else {}
    if not isinstance(state, dict):
        raise ValueError("Invalid state")
    return state


def color_of(r):
    if r.get("color"):
        return r["color"].upper()
    if r["type"] == "openai-compat" and "x.ai" in r.get("base_url", ""):
        return DEFAULT_COLORS["grok"]
    return DEFAULT_COLORS.get(r["type"], "#A78BFA")


def record_call(state, name, now):
    entry = state.setdefault(name, {})
    calls = [t for t in entry.get("calls", []) if isinstance(t, (int, float)) and t > now - WEEK]
    calls.append(now)
    entry["calls"] = calls[-500:]
    entry["last_used"] = now


def calls_since(entry, since):
    return sum(1 for t in entry.get("calls", []) if isinstance(t, (int, float)) and t > since)


class Events:
    """Small capped JSON log of failover / recovery events next to state.json."""

    def __init__(self, file=None, persist=True):
        self.file = file or state_path().with_name("events.json")
        self.persist = persist
        self.data = {"active": None, "events": []}
        if persist and self.file.exists():
            try:
                data = json.loads(self.file.read_text())
                if isinstance(data, dict) and isinstance(data.get("events"), list):
                    self.data = data
            except (OSError, ValueError):
                pass

    def add(self, kind, message, now=None):
        self.data["events"].append({"t": now or time.time(), "kind": kind, "message": message})
        self.data["events"] = self.data["events"][-200:]
        self.flush()

    def observe_active(self, active, ranks, now=None, log=True):
        """Log failover / auto-return when the priority-routed rung changes."""
        before = self.data.get("active")
        if active == before:
            return
        self.data["active"] = active
        if log and before and active and before in ranks and active in ranks:
            if ranks[active] < ranks[before]:
                self.add("recovery", f"#{ranks[active]} {active} reset passed - auto-returned "
                         f"from #{ranks[before]} {before}", now)
                return
            self.add("failover", f"#{ranks[before]} {before} -> #{ranks[active]} {active}", now)
            return
        self.flush()

    def flush(self):
        if self.persist:
            try:
                save(self.file, self.data)
            except OSError:
                pass

    def recent(self, n=60):
        return list(reversed(self.data["events"][-n:]))
