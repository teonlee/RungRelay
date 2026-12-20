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

## Development and license

Run `python3 -m unittest` from the repository root. Provider tests use fakes.

For personal legitimate quota management and local failover; users must comply with each AI provider's Terms of Service.

Copyright 2026 Teon Lee · [Teon Lee](https://teonlee.com) · [Apache-2.0](LICENSE)
