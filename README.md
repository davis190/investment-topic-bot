# invbot — Investment Topic Bot

Watches companies (holdings, buy-watch, private investments, general interest) and curated topics, and
posts news digests, alerts, and position signals in Slack. Information only — it never trades.

- **Interface:** Slack app `/inv`, @mentions, DMs
- **Runtime:** AWS serverless, account `184286897306`, us-east-1 (Lambda, SQS, S3, DynamoDB, EventBridge Scheduler)
- **Deploy:** push to `main` → CodePipeline `invbot` → CloudFormation stack `invbot-prod`

Plan, architecture, and decisions: [`spec/plan.md`](spec/plan.md). Developer guide: [`CLAUDE.md`](CLAUDE.md).

## Slack

| Channel | Purpose |
|---|---|
| `#inv-alerts` | Immediate: triggers, material filings, thesis-breaking news (Phase 1) |
| `#inv-portfolio` | Daily holdings + buy-watch digest (Phase 1) |
| `#inv-private-investments` | Private company + competitor digest (Phase 1) |
| `#inv-topics` | Topic digests on each topic's schedule (Phase 2) |
| `#inv-ask` | Q&A (Phase 1) |
| `#inv-ops` | Source health, errors, budget |

Just @mention the bot (or DM it, or post in #inv-ask) in plain words — "I bought 15 NVDA at 118, watching AMD",
"stop following AMD", "alert me if NVDA drops below 100", a positions screenshot, or a question. Changes come back
as a confirm card. Exact commands also work: `/inv help` lists them. Examples: `/inv add NVDA holding 12 @ 118.40`, `/inv add "Scale AI" private scale.com`,
`/inv set nvda trim_above 220`, `/inv show nvda`, `/inv sources`.

## Development

```bash
uv venv -p 3.13 .venv && uv pip install -p .venv -e '.[dev]'
.venv/bin/ruff check src tests && .venv/bin/pytest -q
```

## Bootstrap (one time)

1. `aws cloudformation deploy --stack-name invbot-pipeline --template-file infra/pipeline.yaml --capabilities CAPABILITY_IAM --parameter-overrides ConnectionArn=<davis190-gh connection arn>`
2. Slack app from `slack/manifest.yaml` (REQUEST_URL = stack output `SlackRequestUrl`); secrets in SSM
   `/invbot/slack/signing_secret` and `/invbot/slack/bot_token` (SecureString).
3. Create the channels above and `/invite @invbot` to each.

## Data sources

SEC EDGAR (official, free), Google News RSS, Yahoo Finance RSS + chart (unofficial), Finnhub free tier
(key in SSM `/finnhub/api-key`), HN Algolia, arXiv. `/inv sources` checks them from AWS.
