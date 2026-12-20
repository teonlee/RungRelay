"""Local web console: stdlib http.server bound to 127.0.0.1 only.

Security model:
  * binds 127.0.0.1, rejects any Host header other than 127.0.0.1/localhost
    on the bound port (blocks DNS rebinding);
  * every state-changing POST needs JSON, a same-origin Origin (when sent)
    and the per-process random X-RungRelay-Token that is only embedded in the
    served page (cross-site pages cannot read it);
  * no CORS headers, strict CSP with a per-process script nonce.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import os
from pathlib import Path
import random
import secrets
import shutil
import sys
import threading
import time
import webbrowser

from . import __version__, accounts, claude_usage
from .menubar import items as tray_items, plain as tray_plain
from .providers import CLI, Limited, answer, checks
from .relay import attempt, plan
from .routing import remaining
from .store import (MODES, TYPES, Events, validate, calls_since, color_of, load_config, load_state,
                    save, save_config, state_path)

HTML = Path(__file__).with_name("static") / "console.html"
EDITABLE = ("badge", "color", "label", "enabled")
FIELDS = ("name", "type", "dir", "model", "base_url", "api_key_env", "badge", "color", "label")


class ApiError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


def _home(path):
    home = str(Path.home())
    return "~" + path[len(home):] if path and path.startswith(home) else path


class Backend:
    """Real mode: the user's config, state and CLIs."""
    demo = False

    def __init__(self, config_path):
        self.config_path = Path(config_path).expanduser()
        self.lock = threading.RLock()
        self.events = Events()
        self.live = (True, claude_usage.DEFAULT_TTL)
        self.force = False
        self.info = {}

    # -- data sources (overridden by DemoBackend) -------------------------
    def config(self):
        if not self.config_path.exists():
            return {"mode": "priority", "rungs": []}
        return load_config(self.config_path)

    def write_config(self, config):
        save_config(self.config_path, config)

    def state(self):
        return load_state(state_path())

    def write_state(self, state):
        save(state_path(), state)

    def checks(self, r):
        return checks(r)

    def usage(self, r):
        if r["type"] == "claude-cli":
            if not r.get("enabled", True):
                return None
            live, ttl = self.live
            result = accounts.live_usage(r, None, live, ttl, self.force)
            self.info[r["name"]] = result
            return result["usage"] if result else None
        return accounts.usage(r)

    def usage_info(self, r):
        """Credential-free note / retry time for the last live usage lookup."""
        info = self.info.get(r["name"]) if r["type"] == "claude-cli" else None
        if not info:
            return dict(usage_note=None, usage_retry_at=None, usage_fetched_at=None)
        return dict(usage_note=info["note"], usage_retry_at=info["retry_at"],
                    usage_fetched_at=info["fetched_at"])

    def account(self, r):
        mail, source = accounts.email(r)
        return dict(email=mail, email_source=source, connected=accounts.connected(r),
                    signin=accounts.signin_line(r))

    def answer(self, r, prompt):
        return answer(r, prompt)

    def usage_source(self, r, usage):
        if not usage:
            return None
        return "anthropic usage api" if r["type"] == "claude-cli" else "codex session log"

    def tick(self, state, now):
        """Hook for the demo to advance its simulation."""

    # -- views ------------------------------------------------------------
    def status(self):
        with self.lock:
            now = time.time()
            config, state = self.config(), self.state()
            self.live = claude_usage.settings(config)
            self.tick(state, now)
            mode = config.get("mode", "priority")
            rungs = config["rungs"]
            rows, route = plan(rungs, state, mode, now, self.checks, self.usage)
            out = []
            for i, row in enumerate(rows):
                r, entry = row["rung"], state.get(row["rung"]["name"], {})
                item = dict(name=r["name"], type=r["type"], rank=i + 1,
                            enabled=r.get("enabled", True), badge=r.get("badge", ""),
                            color=color_of(r), label=r.get("label", ""),
                            dir=_home(r.get("dir", "")), model=r.get("model", ""),
                            base_url=r.get("base_url", ""), status=row["status"],
                            limited_until=row["limited_until"], usage=row["usage"],
                            usage_source=self.usage_source(r, row["usage"]),
                            remaining=remaining(row["usage"]),
                            calls_5h=calls_since(entry, now - 5 * 3600),
                            calls_7d=calls_since(entry, now - 7 * 86400),
                            last_used=entry.get("last_used"),
                            cli=r["type"] in CLI)
                item.update(self.usage_info(r))
                item.update(self.account(r))
                out.append(item)
            ranks = {r["name"]: i + 1 for i, r in enumerate(rungs)}
            active = route[0]["name"] if route else None
            self.events.observe_active(active, ranks, now, log=mode == "priority")
            status = dict(version=__version__, demo=self.demo, mode=mode, active=active,
                          route=[r["name"] for r in route], now=now, rungs=out,
                          events=self.events.recent())
            segs = tray_items(status, now)
            status["tray"] = segs
            status["tray_text"] = tray_plain(segs)
            return status

    def refresh(self):
        """Manual Refresh: bypass the cache TTL (429 backoff still applies)."""
        with self.lock:
            self.force = True
            try:
                return self.status()
            finally:
                self.force = False

    def public_config(self):
        with self.lock:
            return self.config()

    def doctor(self):
        results = []
        for exe in ("claude", "codex"):
            results.append(dict(check=f"{exe} CLI", ok=bool(shutil.which(exe)),
                                detail="installed" if shutil.which(exe) else "not on PATH"))
        results.append(dict(check="config", ok=self.config_path.exists(),
                            detail=_home(str(self.config_path))))
        for r in self.config()["rungs"]:
            for label, ok in checks(r, True).items():
                words = ("unset", "set") if label.startswith("env ") else ("missing", "ok")
                results.append(dict(check=f"{r['name']} {label}", ok=ok, detail=words[ok]))
        self.events.add("doctor", f"Doctor: {sum(x['ok'] for x in results)}/{len(results)} checks ok")
        return results

    # -- mutations --------------------------------------------------------
    def _sync(self, message, kind="config"):
        """Record a manual change without logging it as failover/recovery."""
        status = self.status()
        self.events.data["active"] = status["active"]
        self.events.add(kind, message)

    def set_mode(self, mode):
        if mode not in MODES:
            raise ApiError(400, "unknown mode")
        with self.lock:
            config = self.config()
            config["mode"] = mode
            self.write_config(config)
            self._sync("Routing mode set to " + mode, "mode")

    def reorder(self, names):
        with self.lock:
            config = self.config()
            current = [r["name"] for r in config["rungs"]]
            if not isinstance(names, list) or sorted(names) != sorted(current):
                raise ApiError(400, "names must be a permutation of the ladder")
            by = {r["name"]: r for r in config["rungs"]}
            config["rungs"] = [by[n] for n in names]
            self.write_config(config)
            self._sync("Ladder reordered: " + " > ".join(names))

    def update_rung(self, body):
        with self.lock:
            config = self.config()
            if "delete" in body:
                before = len(config["rungs"])
                config["rungs"] = [r for r in config["rungs"] if r["name"] != body["delete"]]
                if len(config["rungs"]) == before:
                    raise ApiError(404, "unknown rung")
                self.write_config(config)
                self._sync(f"Removed rung {body['delete']}")
                return
            if "create" in body:
                new = {k: v for k, v in body["create"].items()
                       if k in FIELDS and v not in ("", None)}
                if new.get("type") not in TYPES or not str(new.get("name", "")).strip():
                    raise ApiError(400, "name and a valid type are required")
                new["name"] = new["name"].strip()
                if new["type"] in CLI and not new.get("dir"):
                    base = "~/.claude-accounts/" if new["type"] == "claude-cli" else "~/.codex-accounts/"
                    new["dir"] = base + "".join(c for c in new["name"] if c.isalnum() or c in "-_")
                config["rungs"].append(new)
                self._write_checked(config)
                self._sync(f"Added rung #{len(config['rungs'])} {new['name']}")
                return
            rung = next((r for r in config["rungs"] if r["name"] == body.get("name")), None)
            if rung is None:
                raise ApiError(404, "unknown rung")
            for key in EDITABLE:
                if key in body:
                    rung[key] = body[key]
            if rung.get("color") in ("", None):
                rung.pop("color", None)
            self._write_checked(config)
            self._sync(f"Updated {rung['name']}")

    def _write_checked(self, config):
        try:
            self.write_config(config)
        except ValueError as exc:
            raise ApiError(400, str(exc)) from None

    def clear(self, name):
        with self.lock:
            state = self.state()
            if name == "all":
                for entry in state.values():
                    if isinstance(entry, dict):
                        entry.pop("limited_until", None)
            elif name in state:
                state[name].pop("limited_until", None)
            elif not any(r["name"] == name for r in self.config()["rungs"]):
                raise ApiError(404, "unknown rung")
            self.write_state(state)
            self._sync("Cooldown cleared: " + name, "clear")

    def test(self, prompt):
        if not isinstance(prompt, str) or not prompt.strip():
            raise ApiError(400, "Provide a nonempty prompt")
        with self.lock:
            config, state = self.config(), self.state()
            mode = config.get("mode", "priority")
            self.live = claude_usage.settings(config)
            rows, route = plan(config["rungs"], state, mode, time.time(), self.checks, self.usage)
            ranks = {r["name"]: i + 1 for i, r in enumerate(config["rungs"])}
        start = time.time()

        def failed(r, reason, until):
            self.events.add("limit" if reason == "quota limit" else "error",
                            f"#{ranks[r['name']]} {r['name']}: {reason}")

        rung, result = attempt(route, state, prompt, self.answer, failed)
        latency = round((time.time() - start) * 1000)
        with self.lock:
            merged = self.state()
            for name, entry in state.items():
                merged[name] = entry
            self.write_state(merged)
        if rung is None:
            self.events.add("error", "Test run: no rung succeeded")
            return dict(ok=False, rung=None, latency_ms=latency,
                        answer="No rung succeeded. Run Doctor.")
        self.events.add("run", f"Test run answered by #{ranks[rung['name']]} {rung['name']} "
                        f"in {latency} ms")
        return dict(ok=True, rung=rung["name"], rank=ranks[rung["name"]], latency_ms=latency,
                    answer=result[:4000], mode=mode)

    def signin(self, name):
        rung = next((r for r in self.config()["rungs"] if r["name"] == name), None)
        if rung is None:
            raise ApiError(404, "unknown rung")
        if rung["type"] not in CLI:
            raise ApiError(400, "Sign In applies to Claude and Codex CLI rungs")
        launched, line = accounts.launch_signin(rung)
        self.events.add("signin", ("Opened isolated sign-in for " if launched
                                   else "Run this to sign in: ") + name)
        return dict(launched=launched, command=line)

    def simulate(self):
        raise ApiError(404, "simulate is only available in --demo")


# ---------------------------------------------------------------------------
DEMO_RUNGS = [
    dict(name="claude-gmail", type="claude-cli", dir="~/.rungrelay-demo/claude-a",
         badge="g", label="alex@gmail.com"),
    dict(name="claude-uni", type="claude-cli", dir="~/.rungrelay-demo/claude-b",
         badge="u", label="alex@uni.edu"),
    dict(name="codex-gmail", type="codex-cli", dir="~/.rungrelay-demo/codex-a",
         badge="g", label="dev@gmail.com"),
    dict(name="codex-uni", type="codex-cli", dir="~/.rungrelay-demo/codex-b",
         badge="u", label="alex@uni.edu"),
    dict(name="grok-api", type="openai-compat", base_url="https://api.x.ai/v1",
         model="grok-demo", api_key_env="GROK_API_KEY", badge=""),
    dict(name="deepseek-api", type="openai-compat", base_url="https://api.deepseek.com",
         model="deepseek-demo", api_key_env="DEEPSEEK_API_KEY", badge=""),
    dict(name="local-ollama", type="ollama", base_url="http://127.0.0.1:11434",
         model="llama3.2", badge="o"),
]


class DemoBackend(Backend):
    """Fake rungs and simulated usage. Never reads or writes real config,
    state or credentials and never runs a real CLI or network request."""
    demo = True

    def __init__(self):
        self.lock = threading.RLock()
        self.events = Events(persist=False)
        self.live, self.force, self.info = (False, claude_usage.DEFAULT_TTL), False, {}
        now = time.time()
        self._config = {"mode": "priority", "rungs": [dict(r) for r in DEMO_RUNGS]}
        h5, d7 = 5 * 3600, 7 * 86400
        self._usage = {
            "claude-gmail": {"5h": {"used": 58.0, "resets_at": now + 2 * 3600 + 14 * 60},
                             "7d": {"used": 31.0, "resets_at": now + 4 * 86400}},
            "claude-uni": {"5h": {"used": 9.0, "resets_at": now + 4 * 3600},
                           "7d": {"used": 6.0, "resets_at": now + 5 * 86400}},
            "codex-gmail": {"5h": {"used": 12.0, "resets_at": now + 3 * 3600},
                            "7d": {"used": 100.0, "resets_at": now + 2 * 86400 + 4 * 3600 + 120}},
            "codex-uni": {"5h": {"used": 0.0, "resets_at": now + h5},
                          "7d": {"used": 0.0, "resets_at": now + d7}},
            "grok-api": {"5h": {"used": 1.0, "resets_at": now + h5}},
            "deepseek-api": {"credit": 5.27},
        }
        self._state = {"codex-gmail": {"limited_until": now + 2 * 86400 + 4 * 3600 + 120,
                                       "calls": [now - 3600 * k for k in range(9)]},
                       "claude-gmail": {"calls": [now - 900 * k for k in range(14)]},
                       "claude-uni": {"calls": [now - 5000]}}
        self._connected = {"claude-gmail", "claude-uni", "codex-gmail", "codex-uni"}
        self.events.add("info", "Demo mode - fake rungs, placeholder emails, no real CLIs", now - 60)
        self.events.add("limit", "#3 codex-gmail hit its 7d limit - resets in 2d4h", now - 40)
        self.events.data["active"] = "claude-gmail"

    def config(self):
        return json.loads(json.dumps(self._config))

    def write_config(self, config):
        from .store import check_config
        check_config(config)
        self._config = json.loads(json.dumps(config))

    def state(self):
        return json.loads(json.dumps(self._state))

    def write_state(self, state):
        self._state = json.loads(json.dumps(state))

    def checks(self, r):
        return {"demo": r["type"] not in CLI or r["name"] in self._connected}

    def usage(self, r):
        return json.loads(json.dumps(self._usage.get(r["name"]))) if r["name"] in self._usage else None

    def usage_source(self, r, usage):
        return "simulated" if usage else None

    def usage_info(self, r):
        return dict(usage_note=None, usage_retry_at=None,
                    usage_fetched_at=time.time() if r["name"] in self._usage else None)

    def account(self, r):
        cli = r["type"] in CLI
        line = None
        if cli:
            var = CLI[r["type"]][1]
            line = f"{var}={r.get('dir', '')} " + ("claude /login" if r["type"] == "claude-cli"
                                                    else "codex login")
        return dict(email=r.get("label", ""), email_source="label" if r.get("label") else None,
                    connected=(r["name"] in self._connected) if cli else None, signin=line)

    def tick(self, state, now):
        # A simulated window that has passed its reset starts fresh.
        for name, entry in list(self._state.items()):
            until = entry.get("limited_until")
            if until and until <= now:
                entry.pop("limited_until")
                state.get(name, {}).pop("limited_until", None)
                for w in (self._usage.get(name) or {}).values():
                    if isinstance(w, dict) and w.get("used", 0) >= 100:
                        w["used"], w["resets_at"] = 3.0, now + 5 * 3600

    def answer(self, r, prompt):
        time.sleep(random.uniform(0.25, 0.7) if r["type"] in CLI else random.uniform(0.4, 1.1))
        u = self._usage.get(r["name"])
        if u and "credit" in u:
            u["credit"] = round(max(0.0, u["credit"] - 0.01), 2)
        elif u:
            for w in u.values():
                w["used"] = min(100.0, w["used"] + random.choice((1, 1, 2)))
        short = " ".join(prompt.split())[:80]
        return f"(demo) {r['name']} answered: “{short}” - no real CLI was called."

    def doctor(self):
        out = [dict(check="demo mode", ok=True, detail="real config, state and CLIs untouched")]
        for r in self._config["rungs"]:
            ok = r["type"] not in CLI or r["name"] in self._connected
            out.append(dict(check=r["name"], ok=ok, detail=("signed in (simulated)" if r["type"] in CLI
                                                            else "endpoint ok (simulated)")
                            if ok else "not signed in"))
        self.events.add("doctor", f"Doctor: {sum(x['ok'] for x in out)}/{len(out)} checks ok")
        return out

    def signin(self, name):
        rung = next((r for r in self._config["rungs"] if r["name"] == name), None)
        if rung is None:
            raise ApiError(404, "unknown rung")
        if rung["type"] not in CLI:
            raise ApiError(400, "Sign In applies to Claude and Codex CLI rungs")
        self._connected.add(name)
        line = self.account(rung)["signin"]
        self.events.add("signin", f"Demo: would open `{line}` in a new terminal")
        return dict(launched=False, demo=True, command=line)

    def simulate(self):
        with self.lock:
            status = self.status()
            active = status["active"]
            if not active:
                raise ApiError(409, "no healthy rung to limit")
            now = time.time()
            until = now + 75
            self._state.setdefault(active, {})["limited_until"] = until
            u = self._usage.setdefault(active, {})
            u["5h"] = {"used": 100.0, "resets_at": until}
            rank = next(r["rank"] for r in status["rungs"] if r["name"] == active)
            self.events.add("limit", f"#{rank} {active} hit its 5h limit (simulated) - resets in 1m15s")
        self.status()  # logs the failover to the next healthy rung
        return dict(limited=active, resets_at=until)


# ---------------------------------------------------------------------------
def make_handler(backend, token, nonce):
    page = None

    class Handler(BaseHTTPRequestHandler):
        server_version = "RungRelay/" + __version__
        sys_version = ""

        def log_message(self, *args):
            pass

        def _allowed_host(self):
            port = self.server.server_address[1]
            return self.headers.get("Host", "") in (f"127.0.0.1:{port}", f"localhost:{port}")

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            if ctype == "text/html":
                self.send_header("Content-Security-Policy",
                                 f"default-src 'none'; script-src 'nonce-{nonce}'; "
                                 "style-src 'unsafe-inline'; img-src 'self' data:; "
                                 "connect-src 'self'; base-uri 'none'; form-action 'none'; "
                                 "frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            nonlocal page
            if not self._allowed_host():
                return self._send(421, {"error": "bad host"})
            path = self.path.split("?")[0]
            try:
                if path in ("/", "/index.html"):
                    if page is None:
                        page = (HTML.read_text(encoding="utf8")
                                .replace("__NONCE__", nonce).replace("__TOKEN__", token)
                                .replace("__DEMO__", "true" if backend.demo else "false"))
                    return self._send(200, page.encode(), "text/html")
                if path == "/api/status":
                    return self._send(200, backend.status())
                if path == "/api/config":
                    return self._send(200, backend.public_config())
                if path == "/api/doctor":
                    return self._send(200, {"checks": backend.doctor()})
                if path == "/favicon.ico":
                    return self._send(204, b"", "image/x-icon")
                return self._send(404, {"error": "not found"})
            except ApiError as exc:
                return self._send(exc.status, {"error": exc.message})
            except (OSError, ValueError) as exc:
                return self._send(500, {"error": str(exc) if type(exc) is ValueError
                                        else type(exc).__name__})

        def do_POST(self):
            if not self._allowed_host():
                return self._send(421, {"error": "bad host"})
            port = self.server.server_address[1]
            origin = self.headers.get("Origin")
            if origin is not None and origin not in (f"http://127.0.0.1:{port}",
                                                     f"http://localhost:{port}"):
                return self._send(403, {"error": "cross-origin request refused"})
            if self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
                return self._send(403, {"error": "cross-site request refused"})
            if not hmac.compare_digest(self.headers.get("X-RungRelay-Token", ""), token):
                return self._send(403, {"error": "missing or invalid token"})
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                return self._send(415, {"error": "expected application/json"})
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 <= length <= 65536:
                    raise ApiError(413, "body too large")
                body = json.loads(self.rfile.read(length) or b"{}", object_hook=validate)
                if not isinstance(body, dict):
                    raise ApiError(400, "expected a JSON object")
                path = self.path.split("?")[0]
                if path == "/api/mode":
                    backend.set_mode(body.get("mode"))
                elif path == "/api/reorder":
                    backend.reorder(body.get("names"))
                elif path == "/api/rung":
                    backend.update_rung(body)
                elif path == "/api/clear":
                    backend.clear(body.get("name", "all"))
                elif path == "/api/test":
                    return self._send(200, backend.test(body.get("prompt")))
                elif path == "/api/signin":
                    return self._send(200, backend.signin(body.get("name")))
                elif path == "/api/simulate":
                    return self._send(200, backend.simulate())
                elif path == "/api/doctor":
                    return self._send(200, {"checks": backend.doctor()})
                elif path == "/api/refresh":
                    return self._send(200, backend.refresh())
                else:
                    raise ApiError(404, "not found")
                return self._send(200, backend.status())
            except ApiError as exc:
                return self._send(exc.status, {"error": exc.message})
            except ValueError as exc:
                return self._send(400, {"error": str(exc)})
            except OSError as exc:
                return self._send(500, {"error": type(exc).__name__})

    return Handler


def make_server(config_path=None, demo=False, port=8787, backend=None):
    """Create (but do not start) the console server. Returns (server, token)."""
    backend = backend or (DemoBackend() if demo else Backend(config_path))
    token, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(16)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(backend, token, nonce))
    except OSError:
        if port == 0:
            raise
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(backend, token, nonce))
    server.daemon_threads = True
    server.backend = backend
    server.token = token
    return server, token


def serve(config_path, demo=False, port=8787, open_browser=True):
    server, _ = make_server(config_path, demo, port)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    if server.server_address[1] != port:
        print(f"Port {port} is busy; using {server.server_address[1]} instead.", file=sys.stderr)
    print(f"RungRelay console{' (demo)' if demo else ''}: {url}  - Ctrl-C to stop", file=sys.stderr)
    if not demo and not Path(config_path).expanduser().exists():
        print("No config yet - run `rungrelay init` or add rungs in the console.", file=sys.stderr)
    if open_browser and not os.getenv("RUNGRELAY_NO_BROWSER"):
        threading.Timer(0.4, webbrowser.open, (url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
