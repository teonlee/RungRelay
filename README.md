# RungRelay

Exhaust paid subscriptions first, fall back to pay-as-you-go APIs, finish on local Ollama — and auto-return on quota reset.

RungRelay tries your configured providers in order for each prompt. A quota error puts just that rung on cooldown. The next run starts from the top again, skipping any unexpired cooldowns. No background process is needed.

```text
    Claude account A  <--------+
           |                   |
    Claude account B           |
           |                   |
    Codex account A            | next run after reset
           |                   |
    Codex account B            |
           |                   |
    Compatible API             |
           |                   |
    Local Ollama  -------------+
```

## Why RungRelay?

Run one prompt at a time and use the subscriptions you already pay for first. The comparison describes typical workflows. Individual tools may also offer other modes.

| Feature | RungRelay v0.1 | Proxy gateways (9router, CLIProxyAPI) | GUI config switchers (cc-switch) |
| --- | --- | --- | --- |
| Startup | Lightweight Python CLI, standard library only. No proxy daemon required. Optional `serve` and `ui` are planned for v0.5 and v1.0 respectively. | Clients send requests through a running gateway. | Choose a profile in a desktop app. |
| Account isolation | Each call sets `CLAUDE_CONFIG_DIR` or `CODEX_HOME` to a separate account directory, leaving your global CLI login alone. | The gateway manages provider credentials. | Switching profiles typically updates the active client configuration. |
| Cost priority | Strictly follows the configured order. The starter ladder tries monthly Claude accounts → monthly Codex accounts → metered API (e.g. DeepSeek) → local Ollama. | Routing rules determine provider priority. | The selected profile usually determines which provider runs. |
| Quota reset | Parses supported reset times from rate-limit errors and skips exhausted rungs during cooldown. The first prompt after rung #1 resets tries it again automatically. | Retry and cooldown policies vary by gateway. | In manual mode, you switch back when quota returns. |

## Install and try it

Use Python 3.10+ and Git. The runtime uses only the standard library.

```sh
pipx install git+https://github.com/teonlee/RungRelay.git@v0.1.0
# Or, inside a virtual environment
pip install git+https://github.com/teonlee/RungRelay.git@v0.1.0
```

```sh
rungrelay init
# Edit ~/.config/rungrelay/config.json before sending a prompt.
rungrelay doctor
rungrelay status
rungrelay run --dry-run
rungrelay run --prompt "Suggest three names for a garden club."
echo "What is a rain garden?" | rungrelay run --json
```

**Choose trusted providers.** Failover can send the same prompt to multiple providers, incur charges or repeat work after a timeout. CLI tools run in your current directory with their own permissions and may read project files. Use text-only tasks where retries are safe. Avoid sensitive input and remove or disable any destination you do not want to use.

## Configuration

Start with the [six-rung example](config.example.json) or this shorter ladder. Names must be unique. Set `"enabled": false` to disable a rung.

```json
{
  "rungs": [
    {"name":"claude-primary","type":"claude-cli","dir":"~/.claude-accounts/primary"},
    {"name":"codex-primary","type":"codex-cli","dir":"~/.codex-accounts/primary"},
    {"name":"api-fallback","type":"openai-compat","base_url":"https://api.example.com/v1","model":"your-model","api_key_env":"RUNGRELAY_API_KEY"},
    {"name":"local-ollama","type":"ollama","base_url":"http://127.0.0.1:11434","model":"llama3.2"}
  ]
}
```

- Install and sign in to each CLI separately using its own directory. For Claude set `CLAUDE_CONFIG_DIR` to the expanded path during setup. For Codex set `CODEX_HOME`. RungRelay sets the corresponding variable for each invocation of `claude -p` or `codex exec`. Use distinct directories and verify the active account with the provider.
- For DeepSeek, OpenRouter or another compatible API, replace the example base URL and model. Include the provider's version prefix when required. RungRelay appends `/chat/completions`. Set the named environment variable outside the config. Any `api_key` field is rejected. Use HTTPS except on loopback.
- For Ollama, start the local service and pull the configured model. Requests use `/api/chat`. Doctor checks `/api/tags`.
- Config defaults to `$XDG_CONFIG_HOME/rungrelay/config.json` or `~/.config/rungrelay/config.json`. Pass `--config PATH` before or after the command to override it.
- Atomic state writes go to `$XDG_STATE_HOME/rungrelay/state.json` or `~/.local/state/rungrelay/state.json`. Only rung names and Unix cooldown deadlines are saved. Names share state across configs. Run one process at a time to avoid competing writes.

## Commands

| Command | Behaviour |
| --- | --- |
| `init [--force]` | Write the starter config. Force replaces an existing file. |
| `status [--json]` | Show the first eligible rung and each rung's readiness or local reset time. Readiness checks prerequisites only. |
| `run [--prompt TEXT] [--json] [--dry-run]` | Read stdin if omitted. Dry run shows eligibility without contacting providers. Success writes the answer or a JSON object with `rung` and `answer` to stdout. Diagnostics go to stderr. |
| `doctor` | Check CLI installation, directories, environment variable presence and Ollama reachability. |
| `clear [NAME\|all]` | Clear one cooldown or all by default. |

Exit codes are 0 for success, 1 for an exhausted ladder and 2 for input or configuration errors.

English limit detection is heuristic. HTTP 429, Retry-After, Unix timestamps, ISO dates, English calendar dates, relative durations and reset clocks are supported. Use local time, UTC or IANA zones such as Asia/Singapore (requires system zone data). Unknown limits default to 30 minutes or six hours for weekly limits. Other failures, including invalid responses and timeouts, trigger a one-minute cooldown. Missing executables or directories mark a rung unconfigured.

## Roadmap

- **v0.1** — `rungrelay` CLI for individual prompts.
- **v0.5** — `rungrelay serve`, a local OpenAI-compatible gateway.
- **v1.0** — `rungrelay ui`, a lightweight web or menu bar interface.

## 中文简介

RungRelay 按配置顺序使用 Claude 和 Codex 订阅，额度用完后切换到按量付费的 API，最后使用本地 Ollama。额度恢复后，下次请求会自动优先使用靠前的账户。运行 `rungrelay init` 生成配置，再用 `rungrelay doctor` 检查环境。请只配置可信的服务，注意费用和各平台的使用条款。

### 为什么选择 RungRelay？

每次只需运行一条命令，就能优先用足已付费的订阅额度。下表比较常见用法，各工具也可能支持其他模式。

| 特性 | RungRelay v0.1 | 代理网关（如 9router、CLIProxyAPI） | 图形化配置切换工具（如 cc-switch） |
| --- | --- | --- | --- |
| 启动方式 | 轻量级 Python 命令行工具，仅依赖标准库，无需常驻代理。可选的 `serve` 和 `ui` 分别计划在 v0.5 和 v1.0 推出。 | 客户端通过运行中的网关发送请求。 | 在桌面应用中选择配置。 |
| 账户隔离 | 每次调用都通过 `CLAUDE_CONFIG_DIR` 或 `CODEX_HOME` 指定独立的账户目录，保留全局 CLI 登录状态。 | 由网关管理各服务的凭据。 | 切换时通常会更新客户端当前使用的配置。 |
| 费用优先级 | 严格按配置顺序尝试。初始配置依次使用 Claude 月订阅账户 → Codex 月订阅账户 → 按量付费 API（如 DeepSeek）→ 本地 Ollama。 | 路由规则决定服务优先级。 | 通常由当前选中的配置决定使用哪项服务。 |
| 额度恢复 | 从限流错误中解析支持的重置时间，冷却期间跳过额度耗尽的账户。首选账户额度重置后，下次请求自动优先重试该账户。 | 重试和冷却策略因网关而异。 | 手动模式下，额度恢复后需自行切回。 |

## Development and license

Run `python3 -m unittest` from the repository root. Provider tests use fakes.

For personal legitimate quota management and local failover; users must comply with each AI provider's Terms of Service.

Copyright 2026 Teon Lee · [Teon Lee](https://teonlee.com) · [Apache-2.0](LICENSE)
