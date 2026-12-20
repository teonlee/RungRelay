import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from rungrelay.__main__ import main
from rungrelay import accounts, console, menubar, routing, tray
from rungrelay.relay import health, plan
from rungrelay.store import Events, check_config, color_of


def R(name, **kw):
    return dict(name=name, type=kw.pop("type", "ollama"), **kw)


LADDER = [R("a"), R("b"), R("c"), R("d")]


class Routing(unittest.TestCase):
    def test_priority_is_strict_order(self):
        self.assertEqual([r["name"] for r in routing.order(LADDER, {}, "priority")],
                         ["a", "b", "c", "d"])

    def test_round_robin_rotates_and_skips_cooldown(self):
        ladder = [r["name"] for r in LADDER]
        state = {"b": {"last_used": 10}, "a": {"last_used": 5}}
        got = routing.order(LADDER, state, "round-robin", ladder=ladder)
        self.assertEqual([r["name"] for r in got], ["c", "d", "a", "b"])
        # c is cooling down -> excluded from healthy; rotation continues after b
        healthy = [r for r in LADDER if r["name"] != "c"]
        got = routing.order(healthy, state, "round-robin", ladder=ladder)
        self.assertEqual([r["name"] for r in got], ["d", "a", "b"])
        # last used rung itself in cooldown keeps its slot
        state = {"c": {"last_used": 99}}
        got = routing.order(healthy, state, "round-robin", ladder=ladder)
        self.assertEqual([r["name"] for r in got], ["d", "a", "b"])
        self.assertEqual([r["name"] for r in routing.order(LADDER, {}, "round-robin", ladder=ladder)],
                         ["a", "b", "c", "d"])

    def test_balanced_prefers_highest_remaining(self):
        usages = {"a": {"5h": {"used": 80}, "7d": {"used": 10}},
                  "b": {"5h": {"used": 5}, "7d": {"used": 40}},
                  "c": {"5h": {"used": 50}}, "d": {"5h": {"used": 5}, "7d": {"used": 5}}}
        got = routing.order(LADDER, {}, "balanced", usages)
        self.assertEqual([r["name"] for r in got], ["d", "b", "c", "a"])  # 95, 60, 50, 20 left

    def test_balanced_falls_back_to_fewest_recent_calls(self):
        now = 100000
        state = {"a": {"calls": [now - 10] * 3}, "b": {"calls": [now - 10]},
                 "c": {"calls": [now - 6 * 3600] * 9}}  # c's calls are outside the 5h window
        got = routing.order(LADDER, state, "balanced", {}, now)
        self.assertEqual([r["name"] for r in got], ["c", "d", "b", "a"])
        # known usage ranks ahead of unknown
        got = routing.order(LADDER, state, "balanced", {"a": {"5h": {"used": 99}}}, now)
        self.assertEqual(got[0]["name"], "a")

    def test_remaining(self):
        self.assertIsNone(routing.remaining(None))
        self.assertIsNone(routing.remaining({"credit": 4.0}))
        self.assertEqual(routing.remaining({"5h": {"used": 30}, "7d": {"used": 60}}), 40)

    def test_cooldown_expiry_auto_returns_to_first(self):
        ok = lambda r: {"x": True}
        state = {"a": {"limited_until": 1000}}
        _, route = plan(LADDER, state, "priority", 999, ok, lambda r: None)
        self.assertEqual(route[0]["name"], "b")
        _, route = plan(LADDER, state, "priority", 1000, ok, lambda r: None)
        self.assertEqual(route[0]["name"], "a")

    def test_full_usage_with_reset_is_cooldown(self):
        usage = {"7d": {"used": 100, "resets_at": 500}}
        self.assertEqual(health(R("a"), {}, True, usage, 100), ("cooldown", 500))
        self.assertEqual(health(R("a"), {}, True, usage, 600)[0], "ready")

    def test_events_log_failover_and_recovery(self):
        ev = Events(persist=False)
        ranks = {"a": 1, "b": 2}
        ev.observe_active("a", ranks)
        ev.observe_active("b", ranks)
        ev.observe_active("a", ranks)
        self.assertEqual([e["kind"] for e in ev.data["events"]], ["failover", "recovery"])
        ev.observe_active("b", ranks, log=False)
        self.assertEqual(len(ev.data["events"]), 2)


class MenuBar(unittest.TestCase):
    def test_countdown_formats(self):
        c = menubar.countdown
        self.assertEqual(c(45 * 60), "45m")
        self.assertEqual(c(59), "1m")
        self.assertEqual(c(3599), "60m")
        self.assertEqual(c(3600), "1:00")
        self.assertEqual(c(80 * 60), "1:20")
        self.assertEqual(c(23 * 3600 + 59 * 60), "23:59")
        self.assertEqual(c(86400), "1d0h")
        self.assertEqual(c(2 * 86400 + 4 * 3600 + 30), "2d4h")

    def test_red_dot_only_in_cooldown_and_reverts(self):
        rung = dict(name="a", type="codex-cli", badge="g", color="#22C55E", status="cooldown",
                    limited_until=1000 + 45 * 60, usage={"5h": {"used": 58}})
        seg = menubar.item(rung, 1000)
        self.assertEqual((seg["dot"], seg["text"], seg["badge"], seg["color"]),
                         (True, "45m", "g", "#22C55E"))
        expired = menubar.item(rung, 1000 + 46 * 60)
        self.assertEqual((expired["dot"], expired["text"]), (False, "42"))
        ready = menubar.item(dict(rung, status="ready", limited_until=None), 1000)
        self.assertFalse(ready["dot"])
        self.assertEqual(ready["text"], "42")

    def test_segments_and_plain(self):
        status = {"rungs": [
            dict(name="a", type="claude-cli", badge="g", color="#F97316", status="ready",
                 usage={"5h": {"used": 58}}),
            dict(name="b", type="openai-compat", badge="", color="#A78BFA", status="ready",
                 usage={"credit": 5.27}),
            dict(name="c", type="ollama", badge="o", color="#14B8A6", status="ready"),
            dict(name="d", type="claude-cli", badge="u", color="#F97316", status="ready"),
            dict(name="e", type="claude-cli", badge="x", color="#F97316", status="disabled"),
            dict(name="f", type="codex-cli", badge="u", color="#22C55E", status="cooldown",
                 limited_until=1000 + 5 * 3600 + 20 * 60)]}
        segs = menubar.items(status, 1000)
        self.assertEqual(menubar.plain(segs), "42g  5.27  ∞o  –u  ● 5:20u")
        self.assertEqual([s["dot"] for s in segs], [False, False, False, False, True])


class Config(unittest.TestCase):
    def base(self, **kw):
        return {"rungs": [dict(name="a", type="claude-cli", dir="~/x", **kw)]}

    def test_badge_and_color_validation(self):
        check_config(self.base(badge="cg", color="#F97316"))
        check_config(self.base(badge=""))
        for bad in (dict(badge="ABC"), dict(badge="G"), dict(badge="g!"), dict(color="red"),
                    dict(color="#FFF"), dict(badge=3)):
            with self.assertRaises(ValueError, msg=bad):
                check_config(self.base(**bad))
        with self.assertRaises(ValueError):
            check_config(dict(self.base(), mode="random"))
        check_config(dict(self.base(), mode="round-robin"))

    def test_default_colors(self):
        self.assertEqual(color_of(dict(type="claude-cli")), "#F97316")
        self.assertEqual(color_of(dict(type="codex-cli")), "#22C55E")
        self.assertEqual(color_of(dict(type="ollama")), "#14B8A6")
        self.assertEqual(color_of(dict(type="openai-compat", base_url="https://api.x.ai/v1")), "#38BDF8")
        self.assertEqual(color_of(dict(type="openai-compat")), "#A78BFA")
        self.assertEqual(color_of(dict(type="ollama", color="#abcdef")), "#ABCDEF")


class Home(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        p = patch.dict(os.environ, {"HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home),
                                    "XDG_STATE_HOME": str(self.home)}, clear=True)
        p.start()
        self.addCleanup(p.stop)
        self.config = self.home / "rungrelay/config.json"

    def write(self, data):
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text(json.dumps(data))


class Accounts(Home):
    def test_claude_email_detected_without_tokens(self):
        d = self.home / "claude-a"
        d.mkdir()
        (d / ".claude.json").write_text(json.dumps(
            {"oauthAccount": {"emailAddress": "alex@gmail.com"}, "other": 1}))
        r = dict(name="a", type="claude-cli", dir=str(d), label="fallback")
        self.assertEqual(accounts.email(r), ("alex@gmail.com", "detected"))
        self.assertTrue(accounts.connected(r))
        r2 = dict(r, dir=str(self.home / "missing"))
        self.assertEqual(accounts.email(r2), ("fallback", "label"))
        self.assertFalse(accounts.connected(r2))

    def test_codex_auth_never_opened_and_usage_from_session_log(self):
        d = self.home / "codex-a"
        day = d / "sessions/2026/01/02"
        day.mkdir(parents=True)
        (d / "auth.json").write_text('{"tokens": {"id_token": "SECRET"}}')
        now = 1767268800
        line = {"type": "event_msg", "payload": {"type": "token_count", "rate_limits": {
            "primary": {"used_percent": 19.0, "window_minutes": 300, "resets_at": now + 600},
            "secondary": {"used_percent": 16.0, "window_minutes": 10080, "resets_at": now + 9000}}}}
        (day / "rollout-x.jsonl").write_text('{"type":"other"}\n' + json.dumps(line) + "\n")
        r = dict(name="c", type="codex-cli", dir=str(d), label="dev@gmail.com")
        real_open = Path.open

        def guarded(path, *a, **kw):
            assert path.name != "auth.json", "auth.json must never be opened"
            return real_open(path, *a, **kw)
        with patch.object(Path, "open", guarded), patch.object(Path, "read_text",
                                                               side_effect=AssertionError):
            self.assertTrue(accounts.connected(r))
            u = accounts.usage(r, now)
            self.assertEqual(accounts.email(r), ("dev@gmail.com", "label"))
        self.assertEqual(u["5h"], {"used": 19.0, "resets_at": now + 600})
        self.assertEqual(u["7d"]["used"], 16.0)
        self.assertIsNone(accounts.usage(dict(r, type="claude-cli"), now))

    def test_signin_uses_isolated_dir(self):
        r = dict(name="a", type="codex-cli", dir="~/.codex-accounts/work")
        env, argv = accounts.signin_command(r)
        self.assertEqual(env, {"CODEX_HOME": str(self.home / ".codex-accounts/work")})
        self.assertEqual(argv, ["codex", "login"])
        with patch("shutil.which", return_value="/bin/codex"), \
                patch("subprocess.Popen") as popen, patch("sys.platform", "darwin"):
            launched, line = accounts.launch_signin(r)
        self.assertTrue(launched)
        self.assertIn("CODEX_HOME=", line)
        self.assertEqual(popen.call_args.args[0][:3], ["open", "-a", "Terminal"])
        self.assertIsNone(accounts.signin_command(dict(type="ollama", name="o")))


class CLI(Home):
    def call(self, *args, code=0):
        with patch("sys.stdout", io.StringIO()) as out, patch("sys.stderr", io.StringIO()) as err:
            result = main(args)
        self.assertEqual(result, code, err.getvalue())
        return out.getvalue()

    def test_mode_command_and_flag(self):
        self.write({"rungs": [R("a", base_url="http://127.0.0.1:1", model="m"),
                              R("b", base_url="http://127.0.0.1:1", model="m")]})
        self.assertEqual(self.call("mode").strip(), "priority")
        self.assertEqual(self.call("mode", "round-robin").strip(), "round-robin")
        self.assertEqual(json.loads(self.config.read_text())["mode"], "round-robin")
        self.assertEqual(json.loads(self.call("status", "--json"))["mode"], "round-robin")
        self.assertEqual(json.loads(self.call("status", "--json", "--mode", "balanced"))["mode"],
                         "balanced")
        with patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
            main(["mode", "bogus"])

    def test_round_robin_run_rotates(self):
        self.write({"mode": "round-robin", "rungs": [
            R("a", base_url="http://127.0.0.1:1", model="m"),
            R("b", base_url="http://127.0.0.1:1", model="m")]})
        seen = []

        def fake(r, prompt):
            seen.append(r["name"])
            return "ok"
        with patch("rungrelay.__main__.answer", fake):
            for _ in range(3):
                self.call("run", "--prompt", "hi")
        self.assertEqual(seen, ["a", "b", "a"])

    def test_tray_unsupported_is_graceful(self):
        with patch("sys.platform", "linux"), patch("sys.stderr", io.StringIO()) as err:
            self.assertEqual(tray.run_tray(self.config), 1)
        self.assertIn("macOS only", err.getvalue())
        with patch("sys.platform", "darwin"), patch("shutil.which", return_value=None):
            self.assertIn("xcode-select --install", tray.unsupported_message())


class Api(Home):
    def start(self, demo=False):
        server, token = console.make_server(self.config, demo=demo, port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_address[1]}"
        self.token = token
        return server

    def req(self, path, body=None, headers=None, token=True):
        h = {"Content-Type": "application/json"} if body is not None else {}
        if token and body is not None:
            h["X-RungRelay-Token"] = self.token
        h.update(headers or {})
        data = None if body is None else json.dumps(body).encode()
        try:
            with urlopen(Request(self.url + path, data, h), timeout=10) as res:
                return res.status, json.loads(res.read() or b"null"), res.headers
        except HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read() or b"null"), exc.headers

    def test_real_mode_endpoints(self):
        cdir = self.home / "claude-a"
        cdir.mkdir()
        (cdir / ".claude.json").write_text(json.dumps({"oauthAccount": {"emailAddress": "alex@uni.edu"}}))
        self.write({"rungs": [
            dict(name="claude-a", type="claude-cli", dir=str(cdir), badge="u"),
            R("local", base_url="http://127.0.0.1:11434", model="m")]})
        self.start()
        with urlopen(self.url + "/", timeout=5) as res:
            page = res.read().decode()
            self.assertIn(self.token, page)
            self.assertIn("default-src 'none'", res.headers["Content-Security-Policy"])
        code, st, _ = self.req("/api/status")
        self.assertEqual(code, 200)
        a = st["rungs"][0]
        self.assertEqual((a["email"], a["email_source"], a["badge"], a["color"]),
                         ("alex@uni.edu", "detected", "u", "#F97316"))
        self.assertIsNone(a["usage"])  # Claude: never fabricated
        self.assertFalse(st["demo"])
        self.assertEqual(self.req("/api/config")[1]["rungs"][1]["name"], "local")

        self.assertEqual(self.req("/api/mode", {"mode": "balanced"})[1]["mode"], "balanced")
        self.assertEqual(self.req("/api/mode", {"mode": "nope"})[0], 400)
        code, st, _ = self.req("/api/reorder", {"names": ["local", "claude-a"]})
        self.assertEqual([r["name"] for r in st["rungs"]], ["local", "claude-a"])
        self.assertEqual(self.req("/api/reorder", {"names": ["local"]})[0], 400)
        code, st, _ = self.req("/api/rung", {"name": "local", "badge": "o", "color": "#123ABC",
                                             "label": "home box"})
        self.assertEqual((st["rungs"][0]["badge"], st["rungs"][0]["color"]), ("o", "#123ABC"))
        saved = json.loads(self.config.read_text())
        self.assertEqual((saved["mode"], saved["rungs"][0]["color"]), ("balanced", "#123ABC"))
        self.assertEqual(self.req("/api/rung", {"name": "local", "badge": "BAD"})[0], 400)
        self.assertEqual(self.req("/api/rung", {"name": "local", "color": "red"})[0], 400)
        code, st, _ = self.req("/api/rung", {"create": {"name": "codex-b", "type": "codex-cli",
                                                        "badge": "cu"}})
        self.assertEqual(st["rungs"][-1]["dir"], "~/.codex-accounts/codex-b")
        self.assertEqual(self.req("/api/rung", {"create": {"name": "k", "type": "openai-compat",
                                                           "api_key": "x"}})[0], 400)
        self.assertEqual(self.req("/api/rung", {"delete": "codex-b"})[0], 200)

        state = self.home / "rungrelay/state.json"
        state.write_text(json.dumps({"local": {"limited_until": time.time() + 999, "calls": [1]}}))
        code, st, _ = self.req("/api/status")
        self.assertEqual(st["rungs"][0]["status"], "cooldown")
        self.assertTrue(st["tray"][0]["dot"])
        self.req("/api/clear", {"name": "local"})
        self.assertNotIn("limited_until", json.loads(state.read_text())["local"])

        with patch("rungrelay.console.answer", return_value="hello there"):
            code, res, _ = self.req("/api/test", {"prompt": "hi"})
        self.assertEqual((res["ok"], res["rung"], res["answer"]), (True, "local", "hello there"))
        self.assertEqual(self.req("/api/test", {"prompt": " "})[0], 400)
        with patch("shutil.which", return_value=None):
            code, res, _ = self.req("/api/signin", {"name": "claude-a"})
        self.assertEqual(code, 200)
        self.assertFalse(res["launched"])
        self.assertIn("CLAUDE_CONFIG_DIR=", res["command"])
        self.assertEqual(self.req("/api/signin", {"name": "local"})[0], 400)
        code, res, _ = self.req("/api/doctor")
        self.assertTrue(any(c["check"].startswith("local") for c in res["checks"]))
        self.assertEqual(self.req("/api/simulate", {})[0], 404)

    def test_csrf_and_host_protection(self):
        self.write({"rungs": []})
        self.start()
        self.assertEqual(self.req("/api/mode", {"mode": "balanced"}, token=False)[0], 403)
        self.assertEqual(self.req("/api/mode", {"mode": "balanced"},
                                  {"X-RungRelay-Token": "wrong"})[0], 403)
        self.assertEqual(self.req("/api/mode", {"mode": "balanced"},
                                  {"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.req("/api/mode", {"mode": "balanced"},
                                  {"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.req("/api/mode", {"mode": "balanced"},
                                  {"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.req("/api/status", headers={"Host": "evil.example:80"})[0], 421)
        self.assertNotIn("mode", json.loads(self.config.read_text()))
        self.assertIsNone(self.req("/api/status")[2].get("Access-Control-Allow-Origin"))

    def test_server_binds_loopback_only(self):
        self.write({"rungs": []})
        server = self.start()
        self.assertEqual(server.server_address[0], "127.0.0.1")

    def test_demo_failover_and_auto_return(self):
        server = self.start(demo=True)
        code, st, _ = self.req("/api/status")
        self.assertTrue(st["demo"])
        emails = {r["email"] for r in st["rungs"] if r["email"]}
        self.assertEqual(emails, {"alex@gmail.com", "alex@uni.edu", "dev@gmail.com"})
        self.assertEqual(st["active"], "claude-gmail")
        self.assertFalse(self.config.exists())
        backend = server.backend
        with patch("time.sleep"):
            code, res, _ = self.req("/api/test", {"prompt": "hi"})
        self.assertEqual(res["rung"], "claude-gmail")
        code, res, _ = self.req("/api/simulate", {})
        self.assertEqual(res["limited"], "claude-gmail")
        st = self.req("/api/status")[1]
        self.assertEqual(st["active"], "claude-uni")
        seg = st["tray"][0]
        self.assertTrue(seg["dot"])
        self.assertEqual(seg["text"], "2m")
        self.assertIn("failover", [e["kind"] for e in st["events"]])
        later = time.time() + 120
        with patch("time.time", return_value=later):
            st = backend.status()
        self.assertEqual(st["active"], "claude-gmail")
        self.assertIn("recovery", [e["kind"] for e in st["events"]])
        self.assertFalse(st["tray"][0]["dot"])
        self.assertEqual(self.req("/api/signin", {"name": "claude-uni"})[1]["demo"], True)
        self.assertFalse((self.home / "rungrelay").exists())


if __name__ == "__main__":
    unittest.main()
