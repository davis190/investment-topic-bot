# invbot — Developer Guide

Company + topic news watcher. Runs in AWS (account `184286897306`, us-east-1); the only UI is Slack (`/inv`).
Plan, phases, and decisions log: `spec/plan.md` — update its decisions log when something is decided.
Sibling project and source of most patterns: `~/Personal/fantasy-dynasty-agent` (ffagent).

## Layout
- `src/invbot/` — Lambda code; `config/*.yaml` is packaged with it
  - `commands.py` — `/inv` command logic (pure; returns `Reply`, handlers do Slack I/O)
  - `watches/` — `Watch` model, registry (DynamoDB `pk=WATCH`), add-line parser, SEC resolution, cadence parser
  - `sources/` — `sec.py` (ticker → CIK), `prices.py` (Yahoo bars/stats, Finnhub quote), `health.py`, `http.py`
  - `news/` — `fetch.py` (per-source fetchers), `collect.py` (one watch: fetch → dedupe → triage → score),
    `triage.py` (prompt + importance), `store.py` (DynamoDB items, S3 seen-sets, triage logs), `items.py`
  - `jobs.py` — scheduled jobs (collect fan-out, alerts, quotes, close snapshot, digests, feedback)
  - `agent.py` — Q&A analyst: Converse tool loop, tools, figure grounding, link aliasing; `slackfmt.py`
  - `digest.py` (formatting), `signals.py` (triggers, P/L), `intake.py` (plain language/screenshots → change/read/question route),
    `models.py` (roles, Converse, cost), `budget.py` (spend guard)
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
- Nothing changes from plain language (adds or edits) until the user presses ✅ Save on the confirm card.
  Exact commands (`remove amd`, `set nvda move_pct 5`) apply directly.
- Model IDs only in `config/models.yaml`; prices in `config/model_prices.yaml` (never guessed — missing = unpriced).
- Every triaged item (materiality 0 too) is logged to S3 `news/triage/{date}/` — the source for triage eval labels.
- Keep idle cost near zero: no always-on compute, no VPC/NAT.

## Bugs & ideas (App Hub feedback)
When asked "any bugs to fix?", "what's on the list?" or similar: read this app's open items from DynamoDB
`apphub-feedback` in this app's own AWS account (us-east-1). Items: `pk` = `invbot`, `sk` = id (`FB-XXXXXX`), `text`,
`status` (open | done | wontfix), `source`, `context` (Slack thread messages, page), `files` (keys in
`s3://apphub-feedback-<account>/invbot/<id>/`). They come from "@inv log this bug …" (or "… log a feature …") in Slack — the whole thread when in one, else the message, with files — and App Hub. Bugs and ideas aren't split: decide when fixing.
- List open: `aws dynamodb query --table-name apphub-feedback --key-condition-expression "pk = :a" --filter-expression "#s = :o" --expression-attribute-names '{"#s":"status"}' --expression-attribute-values '{":a":{"S":"invbot"},":o":{"S":"open"}}' --profile 184286897306_AWSAdministratorAccess`
- Files: `aws s3 cp s3://apphub-feedback-<account>/invbot/<id>/ . --recursive --profile 184286897306_AWSAdministratorAccess`
- After the fix is pushed: `aws dynamodb update-item --table-name apphub-feedback --key '{"pk":{"S":"invbot"},"sk":{"S":"FB-XXXXXX"}}' --update-expression "SET #s = :d, note = :n, updated_at = :t" --expression-attribute-names '{"#s":"status"}' --expression-attribute-values '{":d":{"S":"done"},":n":{"S":"<commit sha>: <what changed>"},":t":{"S":"<ISO time>"}}' --profile 184286897306_AWSAdministratorAccess`
  (`wontfix` + a note for ones you decide against). Everyone's list, across apps: https://hub.claytondavis.dev/feedback
