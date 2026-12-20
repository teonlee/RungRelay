# RungRelay

**Hit a quota limit? Keep working.** RungRelay relays every prompt across the AI subscriptions you already pay for (Claude, Codex, then a pay-as-you-go API, then local Ollama). It jumps back to #1 the moment #1's quota resets.

**额度用完？继续干活。** RungRelay 按你设定的顺序在已付费的 AI 订阅之间接力：Claude → Codex → 按量 API → 本地 Ollama。首选账户额度一重置，立刻自动切回。

`100% Local` · `Zero Cloud Proxy` · `Zero Dependencies` · `Apache-2.0`

![RungRelay console, demo mode](docs/ui-preview.png)

```sh
pipx install git+https://github.com/teonlee/RungRelay.git@v0.2.0
rungrelay ui --demo        # 10-second try: fake rungs, nothing real is touched
```

## What's new in v0.2

### Three routing modes · 三种路由模式

| Mode | What it does |
| --- | --- |
| **Priority 1→N** (default) | Strict #1 → #2 → … → #N. A rung that hits its quota records its reset time and the relay fails over to the next healthy rung. Once a higher rung's reset time passes, the next request **automatically returns to it**. |
| **Round-Robin** | Each request rotates to the next healthy rung. Rungs in cooldown are skipped until they reset. |
| **Balanced** | Picks the healthy rung with the **most 5h / 7d quota left** when usage is known. Otherwise it picks the rung with the fewest recent local calls. |

Switch modes with the top 3-segment control in the console, from the menu bar dropdown, with `rungrelay mode balanced` (saved as `"mode"` in the config), or for one call with `rungrelay run --mode round-robin`.

- **优先级 1→N**（默认）：严格按顺序。某账户触发限额后记录重置时间并切到下一个；更靠前的账户一过重置时间，下一次请求自动回到它。
- **轮询**：每次请求轮换到下一个可用账户，跳过冷却中的账户。
- **均衡**：已知 5h/7d 用量时选剩余额度最多的账户，否则选最近本地调用次数最少的账户。

### A brand-colour menu bar that changes with your quota · 动态菜单栏

`rungrelay tray` (macOS) puts your whole ladder in the menu bar. Each rung appears as a number in its brand colour with a small lowercase subscript badge in the same colour. There are no pills, progress bars or dots.

![Menu bar](docs/social-preview.png)

```text
42g  91u  33g  100u  99  5.27        ← normal: remaining % (or balance), one per rung
42g  ● 45m  33g  100u  99  5.27      ← rung #2 exhausted: red dot + countdown
```

- A red **●** appears **only** while a rung is exhausted or cooling down, followed by the countdown: `● 45m` under an hour, `● 1:20` between 1 and 24 hours, and `● 2d4h` for weekly limits. When the reset passes, the dot disappears and the plain number returns.
- The menu bar grows as you add rungs and uses each rung's configured **colour** and **badge**.
- Clicking it opens a dropdown with the #1…#N order, account emails, 5h/7d status, a quick **Priority / Round-Robin / Balanced** switcher and **Open Console**.
- It is a tiny AppKit status item written from scratch in Swift. It is compiled once with the system `swiftc` into `~/Library/Caches/rungrelay` and hosts the same local API as the console. One-line setup if `swiftc` is missing: `xcode-select --install`. On Windows and Linux, `rungrelay tray` prints a friendly note and you use `rungrelay ui` instead.

菜单栏平时只显示品牌色数字和同色小写角标（如 `42g 91u 33g 100u 99 5.27`），没有胶囊、进度条或圆点。只有额度耗尽或冷却时，才会在倒计时前显示红点：`● 45m`（不足 1 小时）、`● 1:20`（1 到 24 小时）、`● 2d4h`（周限额）。冷却结束后自动恢复为普通数字。点击可查看 #1…#N 顺序、账户邮箱、5h/7d 状态，快速切换三种模式，或打开控制台。

### Web console · 本地控制台

`rungrelay ui` opens an Apple-style light/dark console on `http://127.0.0.1:8787` (`--port`, `--no-open`, `--demo`). It is a single self-contained HTML file served by Python's `http.server`, with no build step and no CDN.

- **Relay Ladder.** Drag cards (or use ↑/↓) to reorder #1…#N.
- **One-click isolated Sign In.** This opens the official `claude /login` or `codex login` in a new terminal, with `CLAUDE_CONFIG_DIR` / `CODEX_HOME` pointing at that rung's own directory. Your default profile is never touched and passwords are never stored.
- **Account email on each card.** For Claude it is detected from the rung's own `.claude.json` (`oauthAccount.emailAddress`). Otherwise it is an editable label. Display only.
- **Twin 5h / 7d bars with reset countdowns.** These use **real** data only, from Codex's local session logs (`rate_limits`). Where a CLI doesn't record usage locally (currently Claude), the card honestly says *usage unavailable* and shows cooldown countdowns and local call counts instead. Percentages are never invented.
- **Custom colours and badges.** Click a rung's colour dot to pick a preset brand swatch (Claude `#F97316`, Codex `#22C55E`, Grok `#38BDF8`, DeepSeek/OpenAI-compatible `#A78BFA`, Ollama `#14B8A6`) or any hex colour. You can also set a 1–2 character lowercase badge (`g`, `u`, `cg`, …). Both are saved to the config as `"color"` and `"badge"`.
- **Quick Test Run.** Shows which rung answered and its latency. In `--demo`, **Simulate Quota Limit on Active Rung** lets you watch the instant failover and then the automatic return to #1.
- **Health & Failover Log.** Shows Doctor checks plus timestamped failover and recovery events.

控制台功能：可拖拽排序的账户阶梯；一键打开官方 CLI 登录，每个账户使用独立的 `CLAUDE_CONFIG_DIR` / `CODEX_HOME`，不影响默认账户，也不保存密码；显示账户邮箱；5h/7d 双进度条和重置倒计时只使用真实数据，无法获取时如实显示"用量不可用"；可自定义品牌色和角标；提供测试运行和故障切换日志。`--demo` 模式只使用虚构账户和占位邮箱，不会读写真实配置，也不会运行真实 CLI。

## Why RungRelay? / 为什么选择 RungRelay？

| Feature | RungRelay v0.2 | Proxy gateways (9router, CLIProxyAPI) | GUI config switchers (cc-switch) | Desktop multi-agent apps ([Orca](https://github.com/stablyai/orca)) |
| --- | --- | --- | --- | --- |
| Runtime | Python standard library only. The CLI needs no daemon. The console and menu bar are optional and bind to `127.0.0.1` only. | Clients send requests through a running gateway. | Choose a profile in a desktop app. | A full desktop app (plus mobile and remote runtimes) for orchestrating many coding agents in parallel, such as Claude Code and Codex. RungRelay stays a lightweight, zero-dependency CLI with an optional local console and minimal menu bar, focused only on cross-provider quota relay. |
| Account isolation | Each call sets `CLAUDE_CONFIG_DIR` or `CODEX_HOME` to a separate directory. Sign In uses the same isolation. | The gateway manages provider credentials. | Switching usually rewrites the active client config. | View usage and switch accounts inside the app. |
| Routing | Priority 1→N with auto-return, Round-Robin or Balanced (most quota left). | Routing rules vary by gateway. | The selected profile decides. | Built to orchestrate parallel agents and worktrees, not to relay prompts across quota-limited subscriptions. |
| Quota reset | Parses reset times from limit errors and real Codex usage logs, skips exhausted rungs, and returns to #1 automatically. | Retry and cooldown policies vary. | You switch back manually. | Shows how much of your agent limits you have used and when they reset. |
| At-a-glance status | A brand-colour menu bar with remaining % and red-dot countdowns, plus a web console. | Usually a dashboard or logs. | Tray profile menu. | Desktop app interface. |
| Credentials | Never reads, copies or stores tokens. API keys come only from env vars; any `api_key` field is rejected. | Stored by the gateway. | Stored in switcher config. | Accounts are managed inside the app. |

The comparison describes typical workflows. Individual tools may offer other modes.

### 为什么选择 RungRelay？

| 对比项 | RungRelay v0.2 | 代理网关（9router、CLIProxyAPI） | 图形化配置切换器（cc-switch） | 桌面多代理编排应用（[Orca](https://github.com/stablyai/orca)） |
| --- | --- | --- | --- | --- |
| 定位 | 零依赖的轻量命令行工具，外加可选的本地网页控制台和极简菜单栏，只专注跨服务商的额度接力。 | 客户端请求经过一个常驻运行的网关转发。 | 在桌面应用里选择要切换的配置。 | 功能完整的桌面应用（另有手机端和远程运行端），用来同时管理和编排大量并行的编程代理，例如 Claude Code、Codex。 |
| 运行方式 | 只用 Python 标准库，命令行不需要常驻进程；控制台和菜单栏可选，且只绑定 `127.0.0.1`。 | 需要网关一直运行。 | 桌面应用。 | 安装完整的桌面应用。 |
| 账户隔离 | 每次调用把 `CLAUDE_CONFIG_DIR` 或 `CODEX_HOME` 指向独立目录，登录也用同样的隔离。 | 由网关管理各服务商的凭据。 | 切换时通常会改写当前客户端配置。 | 在应用内查看用量并切换账户。 |
| 路由 | 优先级 1→N 并自动回切、轮询或均衡（剩余额度最多者优先）。 | 路由规则因网关而异。 | 由所选配置决定。 | 面向并行代理的编排和工作树，不是额度接力工具。 |
| 额度重置 | 从限额错误和真实的 Codex 用量日志解析重置时间，跳过已耗尽的账户，到点自动切回 #1。 | 重试和冷却策略各不相同。 | 需要手动切回。 | 可查看代理限额用量和重置时间。 |
| 一览状态 | 品牌色菜单栏显示剩余百分比和红点倒计时，另有网页控制台。 | 通常是仪表盘或日志。 | 托盘配置菜单。 | 桌面应用界面。 |
| 凭据 | 从不读取、复制或保存令牌；API 密钥只从环境变量读取，配置里出现 `api_key` 字段会被拒绝。 | 由网关保存。 | 保存在切换器配置里。 | 在应用内管理账户。 |

## Install

Requires Python 3.10+ and Git. The core is pure standard library and runs on macOS, Windows and Linux. The menu bar companion is macOS-only and also needs `swiftc` (Xcode Command Line Tools).

```sh
pipx install git+https://github.com/teonlee/RungRelay.git@v0.2.0
# or, inside a virtual environment
pip install git+https://github.com/teonlee/RungRelay.git@v0.2.0
```

```sh
rungrelay init                 # writes ~/.config/rungrelay/config.json
rungrelay ui                   # console; add rungs and Sign In from there
rungrelay tray                 # macOS menu bar companion (+ console)
rungrelay doctor
rungrelay status
rungrelay run --prompt "Suggest three names for a garden club."
echo "What is a rain garden?" | rungrelay run --json
```

**Choose trusted providers.** Failover can send the same prompt to several providers, incur charges, or repeat work after a timeout. CLI tools run in your current directory with their own permissions and may read project files. Use text-only tasks where retries are safe, and avoid sensitive input.

## Configuration

```json
{
  "mode": "priority",
  "rungs": [
    {"name":"claude-gmail","type":"claude-cli","dir":"~/.claude-accounts/gmail","badge":"g","color":"#F97316"},
    {"name":"codex-uni","type":"codex-cli","dir":"~/.codex-accounts/uni","badge":"u","label":"alex@uni.edu"},
    {"name":"api-fallback","type":"openai-compat","base_url":"https://api.example.com/v1","model":"your-model","api_key_env":"RUNGRELAY_API_KEY"},
    {"name":"local-ollama","type":"ollama","base_url":"http://127.0.0.1:11434","model":"llama3.2"}
  ]
}
```

- `mode` is `priority` (default), `round-robin` or `balanced`.
- Optional per rung: `badge` (0–2 lowercase letters or digits), `color` (`#RRGGBB`), `label` (account email or label shown where it can't be detected), and `enabled`.
- Claude and Codex rungs each use their own profile directory. The console's **Sign In** runs the official login inside it. Manually, run `CLAUDE_CONFIG_DIR=~/.claude-accounts/gmail claude /login` or `CODEX_HOME=~/.codex-accounts/uni codex login`.
- For DeepSeek, Grok, OpenRouter or any other OpenAI-compatible API, set `base_url` (include a version prefix if required; `/chat/completions` is appended), set `model`, and name the environment variable holding the key in `api_key_env`. Use HTTPS except on loopback.
- The config lives at `$XDG_CONFIG_HOME/rungrelay/config.json` or `~/.config/rungrelay/config.json`. Override it with `--config PATH`.
- State is written atomically to `$XDG_STATE_HOME/rungrelay/state.json` (or `~/.local/state/…`). It holds only rung names, cooldown deadlines and recent call timestamps. Failover and recovery events go to `events.json` next to it.

## Commands

| Command | Behaviour |
| --- | --- |
| `init [--force]` | Write the starter config. |
| `status [--json] [--mode M]` | Show each rung's readiness and the rung the next request would use. |
| `run [--prompt TEXT] [--json] [--dry-run] [--mode M]` | Relay one prompt (reads stdin if `--prompt` is omitted). The answer goes to stdout and diagnostics to stderr. |
| `mode [priority\|round-robin\|balanced]` | Show or set the saved routing mode. |
| `doctor` | Check CLIs, directories, env-var presence and Ollama reachability. |
| `clear [NAME\|all]` | Clear one cooldown, or reset all state. |
| `ui [--demo] [--port 8787] [--no-open]` | Start the local web console. |
| `tray [--demo] [--port 8787] [--check]` | Start the macOS menu bar companion. `--check` only compiles it. |

Exit codes are 0 for success, 1 for an exhausted ladder (or tray unsupported) and 2 for input or configuration errors. All v0.1 commands and flags work unchanged.

Limit detection is heuristic for English messages. It supports HTTP 429, Retry-After, Unix timestamps, ISO dates, calendar dates, relative durations and reset clocks with IANA zones. Unknown limits default to 30 minutes (six hours for weekly limits). Other failures cool a rung down for one minute.

## Security and privacy

- Everything runs on your machine. The console binds to `127.0.0.1` only and rejects foreign `Host` headers (DNS rebinding). State-changing requests require same-origin JSON plus a per-process random token. A strict CSP and no CORS apply.
- RungRelay never reads, copies or stores OAuth tokens, passwords or API keys. For Claude, only `oauthAccount.emailAddress` is read. For Codex, `auth.json` is checked for existence only and never opened; usage comes from session logs.
- `--demo` uses built-in fake rungs and placeholder emails. It never touches real config, state or CLIs.

## Roadmap

- **v0.1**: `rungrelay` CLI with ordered failover.
- **v0.2**: routing modes, local web console, macOS menu bar companion.
- **Next**: `rungrelay serve`, a local OpenAI-compatible gateway, and more local usage sources.

## Development and license

Run `python3 -m unittest` from the repository root. Provider and HTTP tests use fakes and ephemeral ports.

For personal, legitimate quota management and local failover. Users must comply with each AI provider's Terms of Service.

Copyright 2026 Teon Lee · [Teon Lee](https://teonlee.com) · [Apache-2.0](LICENSE)
