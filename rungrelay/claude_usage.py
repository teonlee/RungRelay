"""Live Claude subscription usage (5h / 7d windows) for claude-cli rungs.

Privacy and safety contract:
  * Credentials are read locally and READ-ONLY: from
    ``<profile dir>/.credentials.json`` or, on macOS, the login Keychain via
    ``/usr/bin/security``. Nothing is ever written back and tokens are never
    refreshed (a refresh token is single-use; refreshing could sign the user's
    Claude CLI out). An expired access token simply means "usage unavailable".
  * The access token lives only in memory for the duration of one request and
    is sent only to Anthropic's own usage endpoint (``ENDPOINT``). It is never
    logged, cached, printed or put into an exception or status note.
  * The on-disk cache (next to RungRelay's state.json) holds usage numbers,
    timestamps and short fixed notes only.
  * The endpoint throttles hard, so successful results are cached for at
    least ``MIN_TTL`` seconds and a 429 sets a shared ``retry_at`` before which
    no process (CLI, console, tray) touches the network.

Everything that touches the outside world (``security`` runner, HTTP opener,
cache file, clock, platform) is injectable so tests stay fully offline.
"""
from datetime import datetime
from email.utils import parsedate_to_datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request

from . import __version__

ENDPOINT = "https://api.anthropic.com/api/oauth/usage"
BETA = "oauth-2025-04-20"
SERVICE = "Claude Code-credentials"
SECURITY = "/usr/bin/security"
MIN_TTL = 300          # never cache a success for less than 5 minutes
DEFAULT_TTL = 300
BACKOFF = 300          # 429 without a usable Retry-After
MAX_BACKOFF = 86400    # cap absurd Retry-After values
ERROR_BACKOFF = 60     # offline / 5xx / malformed response
FORCE_FLOOR = 15       # manual Refresh: ignore double clicks
EXPIRY_MARGIN = 60     # treat a token expiring within a minute as expired
CACHE_VERSION = 1

NOTES = {
    "disabled": "live Claude usage disabled in config",
    "no_credentials": "not signed in (no local Claude credentials)",
    "expired": "access token expired - run the rung or sign in again",
    "unauthorized": "Anthropic rejected the sign-in - sign in again",
    "rate_limited": "rate-limited by Anthropic - showing last known usage",
    "offline": "usage endpoint unreachable",
    "error": "usage endpoint returned an unexpected response",
    "no_subscription": "no subscription usage windows for this account",
}

_lock = threading.Lock()
_service_hint = {}
# Default hooks; the test suite replaces these with offline fakes.
RUNNER = subprocess.run
OPENER = None


class UsageError(Exception):
    """Carries a fixed, credential-free ``kind`` and an optional retry hint."""

    def __init__(self, kind, retry_after=None):
        super().__init__(kind)
        self.kind = kind
        self.retry_after = retry_after


# -- settings ---------------------------------------------------------------
def settings(config):
    """(enabled, ttl) from the top-level config. Defaults: enabled, 300 s."""
    config = config if isinstance(config, dict) else {}
    enabled = config.get("claude_usage", True) is not False
    ttl = config.get("claude_usage_ttl", DEFAULT_TTL)
    if not isinstance(ttl, (int, float)) or isinstance(ttl, bool):
        ttl = DEFAULT_TTL
    if os.getenv("RUNGRELAY_NO_LIVE_USAGE"):
        enabled = False
    return enabled, max(MIN_TTL, int(ttl))


def cache_path():
    from .store import state_path
    return state_path().with_name("usage-cache.json")


# -- credentials (read-only) -------------------------------------------------
def default_dir():
    return Path.home() / ".claude"


def spellings(raw):
    """Path spellings Claude Code may have hashed: as configured, expanded, resolved."""
    out = []
    for s in (raw, os.path.expanduser(raw), str(Path(raw).expanduser().resolve())):
        for v in (s, s.rstrip("/\\") or s):
            if v and v not in out:
                out.append(v)
    return out


def keychain_services(raw):
    """Keychain service names to try for a profile directory, most likely first."""
    services = []
    try:
        is_default = (not raw or Path(raw).expanduser().resolve() == default_dir().resolve())
    except OSError:
        is_default = False
    if is_default:
        services.append(SERVICE)
    for s in spellings(raw) if raw else ():
        name = SERVICE + "-" + hashlib.sha256(s.encode("utf8")).hexdigest()[:8]
        if name not in services:
            services.append(name)
    return services


def parse_credentials(text):
    """Return (access_token, expires_at_seconds_or_None) or None."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None
    oauth = data.get("claudeAiOauth") if isinstance(data, dict) else None
    if not isinstance(oauth, dict):
        return None
    token = oauth.get("accessToken")
    if not isinstance(token, str) or not token.strip():
        return None
    expires = oauth.get("expiresAt")
    if isinstance(expires, bool) or not isinstance(expires, (int, float)):
        expires = None
    elif expires > 1e11:  # milliseconds
        expires = expires / 1000
    return token.strip(), expires


def _read_file(d):
    f = d / ".credentials.json"
    try:
        if f.is_file() and f.stat().st_size < 1_000_000:
            return parse_credentials(f.read_text(encoding="utf8"))
    except (OSError, UnicodeDecodeError):
        pass
    return None


def _read_keychain(service, runner):
    try:
        proc = runner([SECURITY, "find-generic-password", "-s", service, "-w"],
                      capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if getattr(proc, "returncode", 1) != 0 or not isinstance(proc.stdout, str):
        return None
    return parse_credentials(proc.stdout.strip())


def read_credentials(raw_dir, runner=None, platform=None):
    """Find the rung's OAuth credentials without modifying anything."""
    runner = runner or RUNNER
    platform = platform or sys.platform
    d = Path(raw_dir).expanduser() if raw_dir else default_dir()
    found = _read_file(d)
    if found or platform != "darwin":
        return found
    services = keychain_services(raw_dir)
    hint = _service_hint.get(raw_dir)
    if hint in services:
        services.remove(hint)
        services.insert(0, hint)
    for service in services:
        found = _read_keychain(service, runner)
        if found:
            _service_hint[raw_dir] = service
            return found
    return None


# -- endpoint ----------------------------------------------------------------
def _ts(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.timestamp()


def parse_usage(data):
    """Map the endpoint JSON onto RungRelay's {"5h": {...}, "7d": {...}} shape."""
    if not isinstance(data, dict):
        raise UsageError("error")
    out = {}
    for key, label in (("five_hour", "5h"), ("seven_day", "7d")):
        w = data.get(key)
        if not isinstance(w, dict):
            continue
        used = w.get("utilization")
        if isinstance(used, bool) or not isinstance(used, (int, float)):
            continue
        out[label] = {"used": float(max(0.0, min(100.0, used))), "resets_at": _ts(w.get("resets_at"))}
    return out


def retry_after(value, now):
    """Seconds to wait from a Retry-After header; BACKOFF when missing/0/invalid."""
    seconds = None
    if isinstance(value, str) and value.strip():
        v = value.strip()
        if v.isdigit():
            seconds = int(v)
        else:
            try:
                seconds = parsedate_to_datetime(v).timestamp() - now
            except (TypeError, ValueError, OverflowError, IndexError):
                seconds = None
    if not seconds or seconds <= 0:
        return BACKOFF
    return min(MAX_BACKOFF, seconds)


def _default_opener():
    from .providers import open_url  # refuses redirects
    return open_url


def fetch(token, opener=None, now=None, timeout=8):
    """One GET to the usage endpoint. Raises UsageError with a fixed kind."""
    now = now or time.time()
    opener = opener or OPENER or _default_opener()
    req = Request(ENDPOINT, method="GET")
    req.add_unredirected_header("Authorization", "Bearer " + token)
    req.add_header("anthropic-beta", BETA)
    req.add_header("Accept", "application/json")
    req.add_header("User-Agent", "rungrelay/" + __version__)
    # Errors are raised *outside* the except blocks so no exception carries the
    # original (request-bearing) exception as __context__ / __cause__.
    error = None
    body = None
    try:
        with opener(req, timeout=timeout) as res:
            body = res.read(1_000_000)
    except HTTPError as exc:
        error = _http_error(exc, now)
    except Exception:  # noqa: BLE001 - never surface details that could echo a request
        error = UsageError("offline")
    del req
    if error is None:
        try:
            return parse_usage(json.loads(body))
        except (ValueError, TypeError, UnicodeDecodeError):
            pass
        except UsageError as exc:
            error = UsageError(exc.kind)
        error = error or UsageError("error")
    raise error


def _http_error(exc, now):
    code = exc.code
    try:
        header = exc.headers.get("Retry-After") if exc.headers else None
    except (AttributeError, TypeError):
        header = None
    try:
        exc.close()
    except (OSError, ValueError, AttributeError):
        pass
    if code == 429:
        return UsageError("rate_limited", retry_after(header, now))
    if code in (401, 403):
        return UsageError("unauthorized")
    return UsageError("error")


# -- cache ---------------------------------------------------------------------
def cache_key(raw_dir):
    p = str(Path(raw_dir).expanduser().resolve()) if raw_dir else str(default_dir())
    return hashlib.sha256(p.encode("utf8")).hexdigest()[:16]


def _load(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf8"))
        if isinstance(data, dict) and data.get("v") == CACHE_VERSION and isinstance(data.get("claude"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"v": CACHE_VERSION, "claude": {}}


def _store(path, key, entry):
    from .store import save
    data = _load(path)
    data["claude"][key] = entry
    try:
        save(path, data)
    except OSError:
        pass


def _clean_usage(u):
    if not isinstance(u, dict):
        return None
    out = {}
    for label in ("5h", "7d"):
        w = u.get(label)
        if isinstance(w, dict) and isinstance(w.get("used"), (int, float)):
            r = w.get("resets_at")
            out[label] = {"used": float(w["used"]), "resets_at": r if isinstance(r, (int, float)) else None}
    return out or None


def _serve(u, now):
    """Windows whose reset has passed start fresh (marked stale), like Codex."""
    u = _clean_usage(u)
    if not u:
        return None
    for label, w in u.items():
        if w["resets_at"] and w["resets_at"] < now:
            u[label] = {"used": 0.0, "resets_at": None, "stale": True}
    return u


# -- public entry point ------------------------------------------------------
def get(raw_dir, now=None, force=False, enabled=True, ttl=DEFAULT_TTL, cache_file=None,
        runner=None, opener=None, platform=None):
    """Live 5h / 7d usage for one Claude profile directory.

    Returns a dict: usage ({"5h": ..., "7d": ...} or None), source
    ("anthropic" or None), note (fixed text or None), fetched_at, retry_at.
    Never raises for credential, network or endpoint problems.
    """
    now = now or time.time()
    result = {"usage": None, "source": None, "note": None, "fetched_at": None, "retry_at": None}
    if not enabled:
        result["note"] = NOTES["disabled"]
        return result
    ttl = max(MIN_TTL, int(ttl))
    path = Path(cache_file) if cache_file else cache_path()
    key = cache_key(raw_dir)
    with _lock:
        entry = _load(path)["claude"].get(key)
        entry = entry if isinstance(entry, dict) else {}
        cached = _serve(entry.get("usage"), now)
        fetched = entry.get("fetched_at") if isinstance(entry.get("fetched_at"), (int, float)) else None
        retry = entry.get("retry_at") if isinstance(entry.get("retry_at"), (int, float)) else None
        attempted = entry.get("attempted_at") if isinstance(entry.get("attempted_at"), (int, float)) else 0
        result.update(fetched_at=fetched, retry_at=retry if retry and retry > now else None)

        def served(kind=None):
            result["note"] = NOTES[kind] if kind else entry.get("note")
            if cached:
                result.update(usage=cached, source="anthropic")
            return result

        if retry and retry > now:
            if entry.get("kind") == "unauthorized":
                result["note"] = NOTES["unauthorized"]
                return result
            return served(entry.get("kind") if entry.get("kind") in NOTES else "rate_limited")
        fresh = fetched and now - fetched < ttl and entry.get("kind") in (None, "ok")
        if fresh and not force:
            return served()
        if force and now - attempted < FORCE_FLOOR:
            return served()

        creds = read_credentials(raw_dir, runner, platform)
        if not creds:
            result["note"] = NOTES["no_credentials"]
            return result
        token, expires = creds
        if expires is not None and expires <= now + EXPIRY_MARGIN:
            result["note"] = NOTES["expired"]
            return result
        new = {"usage": entry.get("usage"), "fetched_at": fetched, "attempted_at": now}
        try:
            usage = fetch(token, opener, now)
        except UsageError as exc:
            kind_exc = exc
        except Exception:  # noqa: BLE001 - a usage lookup must never break routing
            kind_exc = UsageError("error")
        else:
            kind_exc = None
        if kind_exc is not None:
            exc = kind_exc
            kind = exc.kind
            wait = exc.retry_after if kind == "rate_limited" else (
                ttl if kind == "unauthorized" else ERROR_BACKOFF)
            new.update(kind=kind, note=NOTES[kind], retry_at=now + wait)
            _store(path, key, new)
            result["retry_at"] = now + wait
            if kind == "unauthorized":
                result["note"] = NOTES[kind]
                return result
            return served(kind)
        if not usage:
            new.update(usage=None, fetched_at=now, kind="ok", note=NOTES["no_subscription"])
            _store(path, key, new)
            result.update(fetched_at=now, note=NOTES["no_subscription"])
            return result
        new.update(usage=usage, fetched_at=now, kind="ok", note=None)
        _store(path, key, new)
        result.update(usage=_serve(usage, now), source="anthropic", fetched_at=now, note=None)
        return result
