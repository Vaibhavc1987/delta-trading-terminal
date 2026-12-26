# Delta Trading Terminal — Workspace Rules

## GitHub Auto-Sync
- **Repository:** `https://github.com/Vaibhavc1987/delta-trading-terminal` (private, default branch: `main`).
- **Auto-Sync Rule:** Whenever code, UI, test, or documentation changes are made in this project and verified (`python3 -m py_compile`, `jsc` syntax check on `static/app.js`, and `python3 test_engine.py`), stage the changed source files, create a clear concise commit message describing the change, and push to `origin main`.
- **Secret & Live-State Guard:** NEVER stage or commit `.env`, `.env.*`, API keys/secrets, `options_strategy_state.json`, `terminal_guards.json`, `*.tmp`, or `*.log`. Always verify `git status --short` before committing.
- **Git / GH CLI Hygiene:** Never chain `gh` and `git` in the same shell command and never run `gh auth setup-git`. Run `git push origin main` as its own command (outside the sandbox if needed for network/keychain), or if local git credentials are unavailable, sync via `/Users/vaibhav/.gemini/config/plugins/github/skills/github/scripts/gh`.
