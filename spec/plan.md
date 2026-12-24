# Investment Bot — Cloud Architecture & Build Plan

_Drafted 2026-12-04. Phase 0 code written 2026-12-04 (see §8)._

_Modeled on `fantasy-dynasty-agent` (ffagent), especially its Phase 2 news pipeline:
collect → cheap-model triage → importance score → one daily digest + immediate alerts._

Working name **invbot**, Slack command **`/inv`**. This is a fun-money portfolio, not retirement money, so
the bot gives information and flags things to review. It never trades and never says "buy now."

## 1. Goals (from requirements)

| # | Requirement | How this plan meets it |
|---|---|---|
| 1 | Track companies for four reasons: interest, holding, watching to buy, private investment | One **watch** record per company with a `relationship` that sets relevance, lens, and alert rules |
| 2 | Holdings: buy-more / sell signals + news | Deterministic signals module (price triggers, moves vs trend, earnings, analyst and insider events) + thesis check by the agent |
| 3 | Watching to buy: entry signals | Same signals, buy-side triggers ("below $X", pullback from high) |
| 4 | Private investments: news that helps or hurts | Name + domain + aliases + **competitors**; company newsroom feeds, Google News, web search |
| 5 | Curated topics that get refined over time | Topic watches with versioned definitions (description + include/exclude examples); refine and split from Slack |
| 6 | Per-topic schedules (daily, weekly, M/W/F, …) | Cadence stored per watch; the dispatcher decides what's due |
| 7 | Everything in Slack | New Slack app in the same workspace: `/inv`, @mentions, DMs, threads, screenshots, reactions |
| 8 | Upload companies and positions as text or screenshots | Intake agent parses text or images into watch records; you confirm before anything is saved |
| + | Low cost, safe model swaps | Same pattern as ffagent: serverless, nothing always on, tiered models, evals, spend guard |

## 2. Verified facts (checked 2026-12-04 from a home connection, then **all 9 OK from Lambda** in invbot-prod the same day)

| Source | Result | Notes |
|---|---|---|
| SEC EDGAR `data.sec.gov/submissions/CIK##########.json` | 200 | Free and official. **Requires a User-Agent with contact info** (open item §10). Max 10 req/s. |
| SEC `company_tickers.json` | 200 | Ticker → CIK map for entity resolution |
| EDGAR per-company Atom feed (8-K etc.) | 200 | |
| Google News RSS search (`news.google.com/rss/search?q=…+when:1d`) | 200, 10 items | Works for companies, private names, and topic queries. Unofficial, so use it gently. |
| Yahoo Finance headline RSS per ticker | 200, 17 items | Unofficial |
| Yahoo chart API (`query1.finance.yahoo.com/v8/finance/chart`) | 200 | Unofficial; **cloud IPs are often blocked**. Finnhub is the fallback. |
| Finnhub (free key, re-checked 2026-12-04) | quote, company-news, stock/recommendation, calendar/earnings, stock/insider-transactions, stock/metric, stock/profile2 → **200** | stock/candle, upgrade-downgrade, price-target → **403** (paid). 60 calls/min. Daily bars come from Yahoo chart; analyst *changes* are derived from week-over-week recommendation trends. |
| HN Algolia search API | 200 | Good for tech topics ("agent harnesses") |
| arXiv API | 200 | Good for AI-model topics |

ffagent lessons carried forward: Reddit and Bluesky return 403 to unauthenticated cloud requests (skip them).
RSS feeds are rolling windows, so collect every 2 h and dedupe instead of collecting once a day.

## 3. Architecture

Same shape as ffagent, in a **new AWS account** (us-east-1).

```mermaid
flowchart LR
  subgraph Slack
    U[You: /inv, DM, @mention, threads,<br/>screenshots, reactions]
    CH[Channels]
  end
  U --> APIGW[API Gateway HTTP API] --> ING[slack_ingress λ<br/>verify sig, ack under 3s]
  ING --> Q[(SQS agent-requests)]
  SCHED[EventBridge Scheduler<br/>every 15 min] --> DISP[dispatcher λ<br/>cadences, market calendar]
  DISP --> COL[collect λ<br/>EDGAR, RSS, Google News,<br/>HN, arXiv, Finnhub]
  DISP --> PX[prices λ<br/>quotes + daily bars]
  COL --> TRI[triage λ<br/>cheap model: match watches,<br/>event, materiality, dedupe]
  PX --> SIG[signals<br/>deterministic]
  TRI -->|alert-grade| Q
  SIG -->|trigger hit| Q
  DISP -->|digest due| Q
  Q --> WRK[agent_worker λ] <--> ACR[AgentCore Runtime<br/>Strands agents]
  ACR <--> BR[Bedrock models]
  ACR <--> MEM[(AgentCore Memory)]
  WRK --> CH
  TRI --> S3[(S3: raw items, triaged items,<br/>prices, snapshots)]
  WRK <--> DDB[(DynamoDB: watches, topic versions,<br/>positions, alerts-seen, budget)]
```

### Components

**Reused from ffagent (copied, not shared):** Slack ingress and signature check, SQS worker bridge,
storage abstraction (S3 / local), budget guard, pricing + model watch, eval runner skeleton, fingerprint
dedupe, news store, SAM + CodePipeline layout. If the two repos keep making the same fixes, pull these into
a shared library later.

**Watch registry (DynamoDB).** One table, two kinds of watch:

```yaml
# company watch
id: nvda
kind: company
relationship: holding        # interest | holding | buy_watch | private
name: NVIDIA
ticker: NVDA                 # public only
cik: "0001045810"            # filled in from SEC ticker map
domain: nvidia.com
aliases: [Nvidia, NVIDIA Corp]
exclude_terms: []            # for private names that collide ("Notion" the word vs Notion the company)
competitors: [amd, avgo]     # optional; especially useful for private
thesis: "AI datacenter capex keeps growing; sell if hyperscaler capex guidance turns down"
position: {shares: 12, cost_basis: 118.40, lots: [...]}   # holding only
triggers: {buy_below: null, trim_above: 220, stop_below: 95, move_pct: 7}
cadence: daily               # holdings / buy_watch / private default: daily; interest default: weekly
channel: inv-portfolio

# topic watch
id: ai-models-cn
kind: topic
version: 3
parent: ai-models            # set when a topic was split
definition: "New Chinese AI model releases and benchmarks (DeepSeek, Qwen, Kimi, GLM, MiniMax...)"
include_examples: [<item ids you marked 👍>]
exclude_examples: [<item ids you marked 👎>]
queries: {google_news: [...], hn: [...], arxiv: [...], rss: [...]}   # generated from definition, editable
cadence: {days: [mon, wed, fri], time: "09:00", tz: America/Chicago}
channel: inv-topics
```

Topic versions are stored as history, so you can roll back, and evals can check each version.

**Collect (every 2 h; every 6 h overnight and on weekends).**
- Public companies: EDGAR filings (8-K, 10-Q/K, Form 4, SC 13D/G), Yahoo ticker RSS, Google News (name OR ticker),
  Finnhub company news if the free tier allows it.
- Private companies: Google News (`"Name" OR site:domain`, minus `exclude_terms`), the company's own blog/newsroom
  RSS when it has one, competitor names. AgentCore Web Search fills gaps in the weekly deep check.
- Topics: Google News + HN + arXiv + any RSS feeds you add, using the queries generated from the topic definition.

**Triage (one cheap-model call per new story).** Stories covered by several outlets are clustered first
(title fingerprint + URL canonicalization), so one event = one item. The model returns:
`{watch_ids, event_type, materiality 0–3, direction: helps|hurts|neutral (vs thesis), novelty, in_scope (topics), one_line, cite_url}`.

**Importance = materiality × relationship weight**, with thresholds in `config/alerts.yaml`:

| Relationship | Weight | Immediate alert for |
|---|---|---|
| holding | 1.0 | 8-K items (guidance, M&A, exec departure, restatement), earnings, ≥ trigger move, analyst downgrade, thesis-breaking news |
| buy_watch | 0.8 | buy trigger hit, earnings, major news |
| private | 0.8 | funding round, acquisition, layoffs, lawsuit, competitor raise or exit |
| interest | 0.4 | nothing; digest only |
| topic | — | nothing; delivered on the topic's schedule |

Alerts go out from 7 AM to 9 PM CT. Anything that comes in overnight waits until 7 AM.

**Prices and signals (deterministic, `analysis/signals.py`).** Daily bars after the close, plus a quote check
every 30 min during market hours for holdings and buy_watch. The code computes, the agent explains (ffagent rule):
- your triggers: buy_below / trim_above / stop_below / move_pct
- day/week move, price vs 50-day and 200-day averages, distance from 52-week high and low
- earnings date in the next 7 days (checked from the earnings calendar if the free tier includes it, else from EDGAR filing patterns)
- analyst consensus change (if the free tier includes it), insider **open-market buys** (Form 4 code P), clusters of insider sells
- position P/L and weight in the fun fund

Signals feed a short review label per holding (**add?**, **trim?**, **thesis check**, **hold, nothing new**),
always with the reasons attached. Technical indicators like RSI stay out unless you ask for them.

**Intake (text or screenshot).** `/inv add NVDA holding 12 @ 118.40` or a pasted list, or a brokerage
screenshot. A vision-capable model extracts the rows, the bot posts a confirmation card (table + ✅ Save /
✏️ Edit), and only after you approve does anything reach DynamoDB. Tickers are checked against the SEC map;
private companies are saved with the name + website you give.

### Schedule

| When (CT) | Job |
|---|---|
| Every 2 h (6 h nights/weekends) | Collect + triage |
| Every 30 min, market hours | Quotes + trigger check (holdings, buy_watch) |
| After close (~3:30 PM) | Daily bars, signals recompute |
| **9:00 AM weekdays** | Portfolio digest (holdings + buy_watch), private digest |
| Per topic cadence (default 9:00 AM) | Topic digests |
| Saturday 9:00 AM | Weekly: interest-only companies, week in review for holdings, private deep check (web search) |

Note: 9:00 CT is 30 min after the market opens. Anything material that happens before the open is already
sent as an alert, so the digest is the summary. The time is one setting and easy to move.

### Slack layout (new app, same workspace)

| Channel | Purpose | Notify |
|---|---|---|
| `#inv-alerts` | Immediate: triggers, material filings, thesis-breaking news | Push on |
| `#inv-portfolio` | Daily holdings + buy_watch digest; threads per company | Mentions |
| `#inv-private-investments` | Daily private digest, competitor moves | Mentions |
| `#inv-topics` | Topic digests (any topic can get its own channel with `/inv topic channel`) | Muted |
| `#inv-ask` | Q&A ("what's going on with NVDA?") | — |
| `#inv-ops` | Errors, spend, eval results, source health | Muted |

**Commands** (plain language in a thread or DM works too):
`/inv add …`, `/inv list [relationship]`, `/inv show <name>`, `/inv set <name> relationship|thesis|trigger|cadence …`,
`/inv position <name> …` (or drop a screenshot), `/inv remove <name>`,
`/inv topic new <description>`, `/inv topic refine <topic> <instruction>`, `/inv topic split <topic>`,
`/inv topic cadence <topic> "M/W/F 9am"`, `/inv topic pause|resume|history|rollback`,
`/inv digest now [portfolio|private|<topic>]`, `/inv status`, `/inv help [topic]`, `/inv evals …`.

**Digest format.** One message per digest with one line per company or story: what happened, a helps/hurts
marker, and a source link. Holdings show today's move and their signal label. Long sections go into the
thread. Every item has 👍 / 👎 / 🔕 (mute this story) reactions.

### Topic refinement loop

1. You react 👎 to items, or reply in the thread ("only models and agent harnesses", "too much funding news").
2. `topic_curator` proposes a new definition, showing old vs new text and updated queries. It **re-triages the last
   14 days of items against the proposal** and shows "would keep 12 of 40: [kept] / [dropped]".
3. Buttons: ✅ Apply (new version) · ✂️ Split instead · ✏️ Edit · ✖️ Cancel.
4. **Split** proposes two or more child topics with their own definitions and cadences. Each child gets
   the parent's 👍/👎 history that fits it. The parent is archived.
5. If you rate many items in a row from a topic, the bot offers to refine it on its own.

### Cadence parsing

Plain text ("daily", "weekdays", "M/W/F", "Mondays 7am", "every other Friday") → cheap model →
`{days, time, tz, every_n_weeks}` → the bot repeats it back ("Mon/Wed/Fri at 9:00 AM CT") before saving.
Default timezone America/Chicago.

## 3a. Agents (AgentCore Runtime, Strands, agents as tools)

| Agent | Job |
|---|---|
| `orchestrator` | Works out the intent and which watches are involved; routes; never answers from its own knowledge |
| `intake` | Text/screenshot → watch and position records (vision model); returns rows for you to confirm |
| `company_analyst` | Per-company digest lines, Q&A, "what changed since I last asked" |
| `position_coach` | Signal labels for holdings and buy_watch; thesis check (does the news strengthen or weaken the thesis) |
| `private_watch` | Private company + competitor read; weekly deep check with web search |
| `topic_curator` | Topic digests, refinement proposals, splits, query generation |

**Tools** (deterministic): `get_watch`, `list_watches`, `get_items(watch, since)`, `get_filings`, `get_prices`,
`get_signals`, `get_position`, `search_items`, `web_search` (budgeted), `retriage_preview(topic, proposal)`.

**Guardrails** (code, as in ffagent):
- Every price, %, P/L, date, or share count in an answer must match tool output, or the answer is sent back once and then posted with ⚠️.
- Every news claim needs a source URL that came from the item store or web search.
- No "buy now" or "sell now." Use "consider adding," "consider trimming," "review your thesis," always with the reasons.
- If data is missing, say what is missing and which job produces it.

**Memory:** threads = sessions (as in ffagent); long-term memory holds your preferences ("I don't care about
analyst price targets", "I add on 15% pullbacks").

## 4. Models

Model IDs only in `config/models.yaml`. Start with the ffagent eval winners as **candidates**, then re-run evals
in the new account:

| Role | Starting candidate | Notes |
|---|---|---|
| `triage` | DeepSeek v3.2 | Won ffagent triage (100% vs Nova Micro 60%) |
| `intake` (vision) | TBD in Phase 0 | Must read brokerage screenshots; small eval set of real screenshots |
| specialists | GLM 5 | ffagent specialists winner |
| `orchestrator`, `topic_curator` | Sonnet-class | Refinement proposals need judgment |
| `judge` (evals) | pinned top model | |

The new account needs Bedrock model access requested in Phase 0. ffagent found Claude 5.x / GPT-5.x gated at first.

## 5. Evals

1. **Triage set:** real items labeled `{watch_ids, event_type, materiality, direction}`. Graded by code.
2. **Topic-scope set:** your 👍/👎 per topic version are free labels. Graded on in/out precision and recall per version,
   which also shows whether a refinement actually helped.
3. **Intake set:** 10–20 real screenshots + text pastes → expected rows. Exact-match on ticker/shares/cost.
4. **Digest/Q&A golden cases** on frozen snapshots: code checks (no invented numbers, links present, the right
   watches covered) + judge rubric (materiality judgment, thesis link, concise).
5. **Signal backtest (information only):** log each signal label, then measure the 5- and 20-day returns afterward.
   The goal is to find labels that are noise, not to predict prices.

Manual runs via `/inv evals` (CodeBuild), as in ffagent. Model watch + `/inv evals new` carried over.

## 6. Repo & delivery

```
src/invbot/
  watches/        registry, topic versions, cadence parsing
  sources/        edgar, google_news, yahoo_rss, finnhub, hn, arxiv, rss, prices
  news/           collect, cluster/dedupe, triage, importance, store
  analysis/       signals.py, positions.py (deterministic)
  agent/          AgentCore app: orchestrator, specialists, tools, guardrails
  slack/          ingress, Block Kit (digests, confirm cards, refinement cards), commands
  handlers/       slack_ingress, agent_worker, dispatcher, collect, prices, ops_notifier
  config/         models.yaml, model_prices.yaml, alerts.yaml, schedule.yaml, sources.yaml, budget.yaml
evals/  infra/  slack/manifest.yaml  tests/
```

**Pipeline:** new GitHub repo → CodeConnection → CodeBuild (ruff, pytest, sam build/deploy) → stack `invbot-prod`.
Secrets in SSM under `/invbot/` (Slack tokens, Finnhub key, EDGAR contact string).

## 7. Cost estimate (monthly)

| Item | Estimate |
|---|---|
| Lambda, API GW, SQS, DynamoDB, Scheduler, S3, logs | ~$1–4 |
| Data APIs | $0 at first (EDGAR, RSS, Finnhub free tier). Pay for one only if evals show we're missing material news. |
| Bedrock: triage (~20–50 watches × 12 runs/day, mostly duplicates) + digests + Q&A | target ≤ $25 |
| Web search ($7/1k, budgeted per job) | ≤ $5 |
| **Budget guard** | **$50/mo cap**; posts to `#inv-ops` and drops to cheaper model tiers as the cap gets close |

## 8. Phased build

**Phase 0 — Foundation** (code written 2026-12-04)

Built: repo + pipeline + SAM stack (no AgentCore yet — arrives with Phase 1 agents); `/inv add|list|show|remove|set|position|status|sources|help`;
deterministic add-line parser + SEC ticker resolution + ✅ Save confirm card (no model needed); deterministic cadence parser
(`daily`, `weekdays`, `M/W/F 7am`, `weekly fri`); daily source health post to `#inv-ops` (and once right after the first deploy).
Bedrock opened the same day (see §10) — Phase 1 candidates are callable.

Original checklist:
- New AWS account + SSO profile; Budgets alarm; Bedrock model access requests
- New GitHub repo; copy ffagent scaffolding; SAM skeleton + pipeline; Slack app manifest; SSM secrets
- Re-run the §2 source checks **from Lambda** (Yahoo/Google from cloud IPs); Finnhub free-tier endpoint check
- Watch registry; `/inv add|list|show|remove|set` with text intake + confirm card; `#inv-ops` health post
- Load your first ~20 companies (private ones from the names + websites you send)

**Phase 1 — Company news (the daily core)** — 1a shipped 2026-12-04

1a built: per-company collect (EDGAR rule-triaged filings, Finnhub + Yahoo ticker news, Google News, company feed
autodiscovery, competitor searches) → title clustering → one DeepSeek v3.2 triage call per company (about /
event / materiality / direction / summary / same_as) → importance → `#inv-alerts` (07–21 CT, else queued) and
weekday 09:00 CT digests (overview + per-company thread). Finnhub quotes every 30 min in market hours with
trigger alerts; Yahoo daily stats after the close. Free-text and screenshot intake via Sonnet 4.6. Reactions on
digest/alert messages logged as feedback. Spend guard ($2 warn / $4 stop per day).
Measured: triage ≈ $0.0026 per company per run (15 new items).
1b shipped 2026-12-04: Q&A analyst (Sonnet 4.6) in `#inv-ask` (any top-level message), in any thread the bot is in,
DMs, @mentions, and `/inv ask`. Plain Converse tool loop in the worker Lambda — tools: list_watches, get_company
(price/stats/position), get_news (stored), get_filings (EDGAR), get_fundamentals (Finnhub metrics, analyst trends, next
earnings), search_news (Google News), web_search (AgentCore, 4/question), remember (preferences). Code checks every
$/% figure against tool output (one retry, then ⚠️). Long URLs are aliased (L1, L2…) inside the prompt.
Measured: ≈ $0.03 per news question, ≈ $0.016 for a fundamentals lookup.
Next: triage eval set from `news/triage/` logs + 👍/👎 feedback; then Phase 2 topics.

Original checklist:
- Collect (EDGAR, Google News, Yahoo RSS, newsroom RSS), cluster/dedupe, triage, importance routing
- 9 AM CT portfolio + private digests; `#inv-alerts` for material events
- Quotes + daily bars; user triggers (buy_below / trim_above / stop_below / move_pct)
- Positions + thesis; screenshot intake
- Q&A in `#inv-ask` and threads; reaction feedback logged
- Triage + intake eval sets started from real items

**Phase 2 — Topics**
- Topic watches, cadence parsing, per-topic schedule, HN/arXiv/custom RSS
- Refinement loop with re-triage preview, split, history/rollback
- Topic-scope eval set from reactions

**Phase 3 — Signals & depth**
- Full signals module (trend, 52-week range, earnings calendar, analyst and insider events) + signal labels
- Saturday weekly review; private deep check with web search + competitor tracking
- Signal backtest; first model bake-off in the new account

## 9. Decisions log

- 2026-12-04: New repo, **new AWS account**, new Slack app in the existing workspace.
- 2026-12-04: Positions entered as plain text or brokerage screenshots (fun fund; no brokerage API link).
- 2026-12-04: Scale: ~20 watches to start, design limit 50. 12–15 private companies (names + websites).
- 2026-12-04: Data budget: free sources first, total cap ~$50/mo. Q&A in scope. Digest at 9:00 AM CT.
- 2026-12-04: Companies and topics share one "watch" model; signals are computed by code and explained by the agent.
- 2026-12-04: Account `184286897306` (profile `184286897306_AWSAdministratorAccess`); repo `davis190/investment-topic-bot`;
  existing CodeConnection `davis190-gh`. SSM: `/invbot/slack/*`, `/invbot/edgar_user_agent`, Finnhub key at `/finnhub/api-key`.
- 2026-12-04: Phase 0 intake is deterministic (`/inv add NVDA holding 12 @ 118.40`); free text and screenshots go through
  the intake agent in Phase 1. Test fixtures use NVIDIA and Anthropic; the user adds real watches in Slack.
- 2026-12-04: First topic for Phase 2: **"AI model releases and benchmarks."**
- 2026-12-04: Company digests default to **weekdays** 09:00 CT; interest-only companies weekly (Saturday 09:00).
- 2026-12-04: Triage is batched per company (one call per run) so the model sees the thesis + all new items and
  can mark same-story duplicates (`same_as`); title clustering catches exact rewrites first.
- 2026-12-04: Anthropic is SEC-listed as `ANT` (Anthropic, PBC) in this timeline; adding a "private" company whose
  name matches a listed one shows a note suggesting the ticker.
- 2026-12-04: Q&A runs as a plain Bedrock tool loop in the worker Lambda, not AgentCore Runtime/Strands: one
  agent, deterministic tools, thread history from Slack (`conversations.replies`) and preferences in DynamoDB
  instead of AgentCore Memory. Revisit if we need multi-agent, long sessions, or AgentCore Evaluations.
- 2026-12-04: Finnhub free tier has no candles/upgrades/price targets → Yahoo chart for bars (Finnhub quote fallback),
  analyst changes from recommendation-trend deltas.
- 2026-12-04: **No slash commands needed.** @mention/DM/#inv-ask text goes: well-formed exact command (no model) →
  `intake.route` (Sonnet 4.6, ~1 s, one call: change / read / question, with the watch list and thread history)
  → analyst. Every change (add, remove, set, position, bought/sold more) comes back as a confirm card; the model
  only translates, code validates and does the math (weighted-average cost). Registry `save()` no longer merges
  old fields except when re-adding, so clearing a field sticks.
- 2026-12-05: **Backfill + quiet names.** A watch's first collect reads the last 30 days (Google/Finnhub/EDGAR, newest
  15 new items) into the digest and never alerts. Private watches read 7 days every run (sparse, late-indexed
  coverage); seen-sets keep 10 days. Digests select items by *collected* time, so late or backfilled stories show
  up (with their publish date). A digest with no news and no priced holdings isn't posted — private names are
  expected to be quiet for weeks.
- 2026-12-10: **Story-level dedupe.** Each watch keeps its stories (14 days after last mention) in its seen-set;
  triage sees them plus the last 4 days of alerts for any company (cross-company echoes) as KNOWN STORIES and
  returns `story` + `new_development`. Repeats (rewordings, other outlets, recaps, analysis) are logged but never
  alerted or digested; a materially new fact on a known story is kept. Alerts also claim once per story.
- 2026-12-15: Story dedupe leaked (NFLX World Cup rights alerted 5× over 4 days; overnight queue released 3 at
  once). Added a **pre-send gate**: right before an alert posts, one focused triage-model question compares it
  with this company's alerts from the last 10 days (fails open). **One alert per story, ever** — developments of
  an alerted story go to the digest. Prompt: more detail/figures on the same deal is not a development;
  scheduling announcements (earnings date) are materiality ≤ 1.
- 2026-12-24: Lost Slack Pro (no sidebar sections), so **every channel is prefixed `inv-`** to stay grouped:
  `#inv-alerts`, `#inv-ask`, `#inv-ops` already were; `#portfolio` → `#inv-portfolio`, `#private-investments` →
  `#inv-private-investments`. Names live in `settings.py`; lookup falls back to the unprefixed name until renamed
  (Slack keeps channel ids across renames, so threads and the ask-channel id survive).

## 10. Open items

1. Bedrock: verified later on 2026-12-04 — DeepSeek v3.2, GLM 5, Sonnet 4.6, Nova 2 Lite callable; Claude 5.x and GLM 5.3
   gated (AccessDenied). Request access to Claude 5.x if evals want it.
2. Weekends: weekday digests skip Sat/Sun (only the Saturday weekly) — assumed yes.
