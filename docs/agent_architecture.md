# Agent architecture

PIA is an **advisory-only** assistant. It never executes trades and has no access to the user’s portfolio. It reasons over a configured watchlist and public market data.

This document explains the LangGraph graphs: the **Monitor** pipeline with its per-ticker **assess** subgraph, the **moves** graph that explains price moves, and the **Advisor**. For the full product spec, see [`SPEC.md`](../SPEC.md).

## Two modes, one shared state

| Mode | Trigger | LLM role | Purpose |
|------|---------|----------|---------|
| **Monitor** | Schedule / Refresh / `pia monitor` | Fast structured calls (`get_llm()`, reasoning off on Ollama); **no** `@tool` | Detect changes, score news, emit alerts |
| **Advisor** | Web / Telegram / CLI on demand | Routing, wording and a tool-calling agent (`get_advisor_llm()`); verdicts come from the same `decide()` as the Monitor | Verdicts, briefs, move explanations, open questions |

```mermaid
flowchart TB
  subgraph monitorMode [Monitor]
    sched[Scheduler_or_pia_monitor]
    graph[LangGraph_pipeline]
    sched --> graph
    graph --> stateFile[data_state.json]
  end
  subgraph advisorMode [Advisor]
    ui[Web_Telegram_CLI]
    advisor[Advisor_LangGraph]
    tools[advisor_tools]
    memory[data_pia.db_checkpoints]
    ui --> advisor
    stateFile --> advisor
    advisor -->|"bind_tools"| tools
    advisor <--> memory
  end
  skills[.agents_skills]
  skills --> graph
  skills --> advisor
```

Both modes share:

- Watchlists: [`watchlists/stock.yaml`](../watchlists/stock.yaml), [`etf.yaml`](../watchlists/etf.yaml), [`etc.yaml`](../watchlists/etc.yaml) (defaults; Compose mounts read-only)
- Optional UI overrides: `data/watchlists_override.json` on the data volume — merged in [`src/pia/config.py`](../src/pia/config.py) `load_watchlists()` via [`src/pia/watchlist_overlay.py`](../src/pia/watchlist_overlay.py); edited from Web **Settings**
- Persisted Monitor output: `data/state.json` v2 ([`src/pia/state_persistence.py`](../src/pia/state_persistence.py)). It holds `calls` (one ActionCall per ticker), per-ticker `details` (technicals, headlines) and the `digest`. The last action per ticker, the run log, move explanations and the Advisor's conversation checkpoints are in `data/pia.db` ([`src/pia/store.py`](../src/pia/store.py)).
- LLM factory: [`src/pia/llm.py`](../src/pia/llm.py) (`ollama` | `anthropic` | `openai` / `vllm`)

## Monitor LangGraph

Defined in [`src/pia/graphs/monitor.py`](../src/pia/graphs/monitor.py). Every watchlist instrument gets one explicit call, **BUY / HOLD / TRIM / SELL**, from a deterministic engine. The LLM only scores news.

```mermaid
flowchart LR
  startNode[START] --> load
  load -->|markets closed| persist
  load -->|Send per ticker| assess
  load -->|Send| news
  assess --> decide
  news --> decide
  decide --> diff
  diff --> notify
  notify --> persist
  persist --> endNode[END]
```

| Node | Code | Responsibility |
|------|------|----------------|
| `load` | `graphs/monitor.py` | Load the watchlist. Scheduled runs skip when every exchange is closed. Manual runs bypass the market calendar. |
| `assess` | [`graphs/assess.py`](../src/pia/graphs/assess.py) subgraph | One per ticker: `prices` (1y OHLCV → `TechnicalView`) and `analysts` (Yahoo consensus, targets, up/downgrades) run in parallel, then `build` produces `Evidence`. |
| `news` | [`graphs/news.py`](../src/pia/graphs/news.py) | One Google News search per ticker (symbol or company name) plus the RSS feeds, fetched in parallel. Headlines must name the symbol or company as a whole word; the headline budget is shared round-robin across tickers. One batched structured LLM call returns sentiment and an optional risk phrase per ticker. The headline age is computed from the feed, not by the LLM. |
| `decide` | [`decide.py`](../src/pia/decide.py) | Pure scoring of analysts, technicals, trend and news into an `ActionCall` with confidence, target, ATR stop and up to 3 reasons. |
| `diff` | `graphs/monitor.py` | Compares with the last actions in SQLite (`data/pia.db`) and renders the digest ([`render.py`](../src/pia/render.py)). |
| `notify` | `graphs/monitor.py` | Sends the digest to Telegram (tickers in bold) and/or email (plain text). |
| `persist` | [`state_persistence.py`](../src/pia/state_persistence.py), [`store.py`](../src/pia/store.py) | Writes `state.json` v2 (calls, details, digest) and records the run and its actions in SQLite. |

Each `assess` branch is its own small graph ([`graphs/assess.py`](../src/pia/graphs/assess.py)); the Advisor reuses it for verdicts, so both reach the same call:

```mermaid
flowchart LR
  startNode[START] --> prices
  startNode --> analysts
  prices --> build
  analysts --> build
  build --> endNode[END]
```

### When a notification is sent

| Run | Sends |
|-----|-------|
| `manual` (dashboard Refresh Monitor, `pia monitor`, Compose startup) | Always the full digest; changed tickers are marked "(was X)". `--quiet` sends nothing. |
| `end_of_day` (17:30) | Always the full digest |
| `pre_market` (08:00), `midday` (13:00) | Only tickers whose action changed since the last run; silent otherwise |

A skipped scheduled run (all exchanges closed) keeps the previous analysis in `state.json`. Graph nodes get OpenTelemetry spans named `pia.monitor.<name>` when telemetry is enabled.

## Rules vs LLM (Monitor)

The action, confidence, target and stop always come from code ([`decide.py`](../src/pia/decide.py)). The LLM only turns headlines into a sentiment score and a short risk phrase, and Lean Agent Skills keep its wording aligned with the Advisor.

- Monitor uses `get_llm()`, with Ollama options `reasoning=False` and smaller `num_ctx` / `num_predict`.
- When news scoring fails (for example, no LLM reachable), news is left out of the score and the run still completes.
- Skill selection: `select_monitor_skills()` in [`src/pia/skills/`](../src/pia/skills/) picks the class skills plus news-sentiment for the news step.

## Asset classes

- Entries carry `asset_class` from the file they were loaded from ([`src/pia/config.py`](../src/pia/config.py) `load_watchlists()`).
- Fundamentals / P/E-style metrics are stock-oriented; ETF/ETC paths soften or skip valuation where N/A.
- News queries are biased by class (company name vs ETF vs commodity wording).
- Dashboard, console, and notifications present **sections per class**.

## Moves LangGraph

Defined in [`src/pia/graphs/moves.py`](../src/pia/graphs/moves.py). It explains one notable price move: the dashboard chart calls it when you click a move marker, and the Advisor's `why_move` branch calls it for "Why did MSFT jump on 30 July?".

```mermaid
flowchart LR
  startNode[START] --> news
  startNode --> market
  news --> rank
  market --> rank
  rank --> explain
  explain --> endNode[END]
```

| Node | Responsibility |
|------|----------------|
| `news` | Google News search limited to the move's sessions (previous close to move day), by symbol and company name. |
| `market` | The listing's benchmark (S&P 500, DAX, AEX, FTSE 100 or CAC 40) that day and the beta-adjusted excess move, labelled *stock-specific* or *mostly market-wide*. |
| `rank` | Deterministic relevance ranking of the headlines; flags earnings news. |
| `explain` | One structured LLM call: a short "likely driver" citing the headlines, or null when none plausibly explains the move. |

`explain_move()` caches the result per ticker and day in `data/pia.db`. Explanations of moves less than 3 days old are refreshed after 6 hours, because news keeps arriving; older ones are kept. A failed LLM call is not cached, so the next click retries. The UI words the driver as *likely*: the news and the move happened together, which doesn't prove one caused the other.

## Advisor LangGraph

Defined in [`src/pia/graphs/advisor.py`](../src/pia/graphs/advisor.py). The LLM routes the question and words the answer; whenever PIA gives a BUY / HOLD / TRIM / SELL, it comes from the same deterministic engine as the Monitor.

```mermaid
flowchart LR
  startNode[START] --> route
  route -->|verdict| assess
  assess --> write_card
  write_card --> guard
  route -->|brief| brief
  brief --> guard
  route -->|why_move| why_move
  why_move --> guard
  route -->|agent| agent
  agent -->|tool calls| tools
  tools --> agent
  agent --> guard
  guard --> endNode[END]
```

| Node | Code | Responsibility |
|------|------|----------------|
| `route` | `graphs/advisor.py` | One structured LLM call returns the intent (`verdict`, `why_move`, `agent`), tickers, an optional asset-class scope, the move date and whether it is a capital-allocation question. Company names map to watchlist tickers; other symbols are looked up on Yahoo. `/brief` skips this call. Router failures and unresolvable tickers go to `agent`. |
| `assess` | [`graphs/advisor_tools.py`](../src/pia/graphs/advisor_tools.py) `verdict_for()` | Per ticker: the [`assess`](../src/pia/graphs/assess.py) subgraph, headline scoring ([`graphs/news.py`](../src/pia/graphs/news.py)) and `decide()`, exactly like one Monitor ticker. Works for tickers outside the watchlist. |
| `write_card` | `graphs/advisor.py` | The LLM rewrites up to 3 reasons and the main risk; [`render.card()`](../src/pia/render.py) prints action, confidence, price, target and stop from the `ActionCall`. If the LLM fails, the engine's reasons are used. |
| `brief` | `graphs/advisor.py` | `render.digest()` of the persisted calls. When `state.json` is older than `ADVISOR_STALE_STATE_HOURS`, the Monitor runs first (quietly). No LLM call. |
| `why_move` | [`graphs/moves.py`](../src/pia/graphs/moves.py) `explain_move()` | The requested day (or the last trading day before it), else the latest notable move: move %, market context and the likely driver from dated headlines. Shares the cache with the dashboard chart. |
| `agent` / `tools` | `graphs/advisor.py`, `ToolNode` | Tool-calling loop (up to 8 rounds) for everything else. The system prompt carries the rules, investor preferences, activated skills and one line per Monitor call, filtered to the asset-class scope. |
| `guard` | `graphs/advisor.py` | Drops lines naming watchlist tickers of another class when a scope is set, prepends the stale-state warning (agent), adds a LINKS footer, and caps the length. |

**Memory.** Conversation turns are checkpointed with `AsyncSqliteSaver` in `data/pia.db`, one thread per surface: `web`, `telegram:<chat_id>`, `cli`. Only the user question and the final answer are kept (the last `ADVISOR_HISTORY_MAX_TURNS` turns); tool traffic is per turn. `/clear` deletes the thread.

**Streaming.** `astream_answer()` yields `status` events from node updates ("Assessing ASML…", "Fetching a quote for AAPL…"), `token` events from the agent's wording, then `done`. The web chat streams tokens over SSE; Telegram sends the first status and then the final reply.

| Surface | Entry |
|---------|--------|
| Web | [`src/pia/web/advisor_service.py`](../src/pia/web/advisor_service.py) SSE (`/api/advisor/stream`) — logs on **`pia web`** |
| Telegram | [`src/pia/bot/app.py`](../src/pia/bot/app.py) + [`src/pia/bot/telegram_handlers.py`](../src/pia/bot/telegram_handlers.py) — runs inside **`pia web`** (or `pia bot` alone) |
| CLI | `pia ask` (REPL), `pia ask "…"`, `pia ask --brief` |

### Tools the Advisor agent can call

Bound with `llm.bind_tools(...)`; the same path works for tool-capable Ollama models, Anthropic and OpenAI-compatible backends.

| Tool | Definition | Use |
|------|------------|-----|
| `get_action_call` | [`graphs/advisor_tools.py`](../src/pia/graphs/advisor_tools.py) | PIA's BUY/HOLD/TRIM/SELL call for any ticker inside a broader question |
| `get_quote` | [`tools/quote_tool.py`](../src/pia/tools/quote_tool.py) | Live price, daily change %, volume, currency |
| `get_performance` | [`tools/performance_tool.py`](../src/pia/tools/performance_tool.py) | One ticker's return over `1wk` / `1mo` / `3mo` / `ytd` / `1y` |
| `rank_performance` | same module | Best/worst across the watchlist or an asset class |
| `get_risk` | [`tools/risk_tool.py`](../src/pia/tools/risk_tool.py) | Volatility, max drawdown, beta (`6mo` / `1y`) |
| `compute_allocation` | [`tools/allocation_tool.py`](../src/pia/tools/allocation_tool.py) | Exact currency amounts from weights for stated capital |
| `get_analysts` | `graphs/advisor_tools.py` | Sell-side consensus, targets, 30-day up/downgrades |
| `get_news` | `graphs/advisor_tools.py` | Fresh headlines for one ticker |
| `scan_indicators` | `graphs/advisor_tools.py` → [`advisor_scan.py`](../src/pia/advisor_scan.py) | Rank the watchlist, a sector or the reference universe (`data/advisor_scan_universe.yaml`) by RSI, MACD histogram or EMA spread |

Live data is never pre-fetched into the agent prompt; the model calls the tools, and the rules forbid numbers that are not in the calls or tool results. See [`plans/get_risk_tool.md`](plans/get_risk_tool.md) and [`plans/allocation_advisor.md`](plans/allocation_advisor.md).

### Skills

Runtime Agent Skills ([agentskills.io](https://agentskills.io/specification)) live under [`.agents/skills/`](../.agents/skills/). Loader: [`src/pia/skills/`](../src/pia/skills/).

| Path | Activation |
|------|------------|
| **Advisor** | `select_skills()` by asset class, question keywords and the router's `allocation` flag |
| **Monitor** | `select_monitor_skills()`: a lean subset for the batched news-scoring call |

Shared catalog: `stock-analysis`, `etf-analysis`, `etc-analysis`, `market-technicals`, `news-sentiment`.

## Scheduling surfaces

Who runs Monitor on the clock depends on the environment:

| Environment | Mechanism | `PIA_MONITOR_SCHEDULER` |
|-------------|-----------|-------------------------|
| Local `pia web` / default Compose | APScheduler in [`src/pia/monitor_scheduler.py`](../src/pia/monitor_scheduler.py) | `true` (default) |
| Compose Ofelia profile | External cron containers | `false` — see [compose.md](compose.md) |
| Kubernetes / OpenShift | CronJobs `pia-run-*` | `false` on Deployments — see [kubernetes.md](kubernetes.md), [openshift.md](openshift.md) |

Dashboard **Refresh Monitor** (`POST /api/monitor/run`) always triggers one manual run under a process-wide lock (does not replace the schedule).

## LLM providers (summary)

Cloud and local models are equal choices (see the README's [Choose your model](../README.md#choose-your-model)); `ollama` is the code default only so a fresh checkout runs without an account.

| Provider | Typical env |
|----------|-------------|
| Anthropic | `PIA_LLM_PROVIDER=anthropic`, `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL` (default `claude-sonnet-5-5`) |
| OpenAI | `PIA_LLM_PROVIDER=openai`, `OPENAI_API_KEY`, `OPENAI_MODEL` (default `gpt-6.2-sol`) |
| Ollama | `PIA_LLM_PROVIDER=ollama`, `OLLAMA_BASE_URL`, `OLLAMA_MODEL` |
| vLLM / OpenAI-compatible | `PIA_LLM_PROVIDER=vllm`, `OPENAI_BASE_URL`, `OPENAI_MODEL` |
| Split | `PIA_LLM_MONITOR_PROVIDER` / `PIA_LLM_ADVISOR_PROVIDER` |

Models are built with LangChain's `init_chat_model`; a `GenAITracer` callback adds one OpenTelemetry span per call. Claude models get no `temperature` and use native JSON-schema structured output; OpenAI's own API gets no `temperature` either (self-hosted servers do).

Factory details: [`src/pia/llm.py`](../src/pia/llm.py). Deploy-specific URLs: [compose.md](compose.md), [kubernetes.md](kubernetes.md), [openshift.md](openshift.md).

## Telemetry

Optional OTLP GenAI traces (`PIA_OTEL_ENABLED`). Spans include `pia.graph.*`, `gen_ai.chat.*`, `pia.advisor.route` (with `pia.advisor.intent`) and `pia.advisor.agent`. Local Aspire Dashboard: [`deploy/otel/README.md`](../deploy/otel/README.md).

## Related entry points

| Command | Role |
|---------|------|
| `pia web` | Web UI, in-process scheduler (`PIA_MONITOR_SCHEDULER`) and Telegram bot (`PIA_TELEGRAM_ENABLED`) |
| `pia bot` | Telegram bot on its own (only without `pia web`) |
| `pia monitor [--run-type …] [--quiet] [--print]` | One-shot Monitor (timers / CronJobs / Ofelia; `--print` shows the digest) |
| `pia ask ["…"] [--brief]` | Advisor in the terminal (no question: interactive) |
| `pia console` | Read-only terminal dashboard of `state.json` |
