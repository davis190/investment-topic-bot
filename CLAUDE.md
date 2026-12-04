# invbot — Developer Guide

Company + topic news watcher. Runs in AWS (account `184286897306`, us-east-1); the only UI is Slack (`/inv`).
Plan, phases, and decisions log: `spec/plan.md` — update its decisions log when something is decided.
Sibling project and source of most patterns: `~/Personal/fantasy-dynasty-agent` (ffagent).

## Layout
- `src/invbot/` — Lambda code; `config/*.yaml` is packaged with it
  - `commands.py` — `/inv` command logic (pure; returns `Reply`, handlers do Slack I/O)
  - `watches/` — `Watch` model, registry (DynamoDB `pk=WATCH`), add-line parser, SEC resolution, cadence parser
  - `sources/` — `sec.py` (ticker → CIK), `health.py` (source probes), `http.py` (clients)
  - `handlers/` — `slack_ingress` (verify + enqueue, <3 s), `worker` (SQS), `dispatcher` (every 15 min), `ops_notifier`
  - `state.py` — DynamoDB single table; key layout in the module docstring
- `infra/` — SAM `template.yaml`, `pipeline.yaml`, `buildspec.yml`, deps layer build
- `slack/manifest.yaml` — Slack app manifest
- `tests/` — pytest, no AWS needed (`MemoryBackend` + fixed ticker map in `conftest.py`)

## Workflow
- Setup: `uv venv -p 3.13 .venv && uv pip install -p .venv -e '.[dev]'`
- Check: `.venv/bin/ruff check src tests && .venv/bin/pytest -q`
- Deploy: push to `main` on `davis190/investment-topic-bot` → CodePipeline `invbot` → stack `invbot-prod`.
  Never `sam deploy` by hand except to bootstrap.
- Git remote uses the `github.com-davis190` SSH alias (the default `github.com` key is a work account).
- AWS CLI: `AWS_PROFILE=184286897306_AWSAdministratorAccess AWS_REGION=us-east-1` (zsh: use env vars, not `$P` word-splitting)

## Rules
- Secrets/config in SSM: `/invbot/slack/*`, `/invbot/edgar_user_agent`, Finnhub key at `/finnhub/api-key`.
  Never in code, config, or chat.
- SEC: every request carries the declared User-Agent (`sec_client()`); stay under 10 req/s.
- Finnhub free tier: 60 calls/min. Free: quote, company-news, stock/recommendation, calendar/earnings,
  stock/insider-transactions, stock/metric, stock/profile2. Paid (403): stock/candle, upgrade-downgrade, price-target.
- Prices, P/L, and signals are computed by code; agents explain them and never invent numbers.
- No "buy now"/"sell now" language — "consider adding/trimming", "review thesis", always with reasons.
- Nothing is saved from intake until the user presses ✅ Save on the confirm card.
- Keep idle cost near zero: no always-on compute, no VPC/NAT.
