# Agent architecture

PIA is an **advisory-only** assistant. It never executes trades and has no access to the user’s portfolio. It reasons over a configured watchlist and public market data.

This document explains the LangGraph **Monitor** pipeline and the separate **Advisor** path. For the full product spec, see [`SPEC.md`](../SPEC.md).

## Two modes, one shared state

| Mode | Trigger | LLM role | Purpose |
|------|---------|----------|---------|
| **Monitor** | Schedule / Refresh / `pia-run` | Fast structured calls (`get_llm()`, reasoning off on Ollama); **no** `@tool` | Detect changes, score news, emit alerts |
| **Advisor** | Web / Telegram / CLI on demand | Deliberative (`get_advisor_llm()`) + optional **tool calls** (`get_quote`, `get_performance`, `rank_performance`, `get_risk`) | Interpret signals, answer questions, daily brief |

```mermaid
flowchart TB
  subgraph monitorMode [Monitor]
    sched[Scheduler_or_pia_run]
    graph[LangGraph_pipeline]
    sched --> graph
    graph --> stateFile[data_state.json]
  end
  subgraph advisorMode [Advisor]
    ui[Web_Telegram_CLI]
    advisor[advisor_respond]
    tools[advisor_tools]
    ui --> advisor
    stateFile --> advisor
    advisor -->|"bind_tools"| tools
  end
  skills[.agents_skills]
  skills --> graph
  skills --> advisor
```

Both modes share:

- Watchlists: [`watchlists/stock.yaml`](../watchlists/stock.yaml), [`etf.yaml`](../watchlists/etf.yaml), [`etc.yaml`](../watchlists/etc.yaml) (defaults; Compose mounts read-only)
- Optional UI overrides: `data/watchlists_override.json` on the data volume — merged in [`src/pia/config.py`](../src/pia/config.py) `load_watchlists()` via [`src/pia/watchlist_overlay.py`](../src/pia/watchlist_overlay.py); edited from Web **Settings**
- Persisted Monitor output: `data/state.json` ([`src/pia/state_persistence.py`](../src/pia/state_persistence.py)); market snapshots include 6mo `std_dev_ann_pct` / `max_drawdown_pct` (dashboard shows them for ETF/ETC expand panels; beta stays Advisor-only via `get_risk`)
- LLM factory: [`src/pia/llm.py`](../src/pia/llm.py) (`ollama` | `anthropic` | `openai` / `vllm`)

## Monitor LangGraph

Defined in [`src/pia/graph.py`](../src/pia/graph.py). One **class-aware** pipeline tags every signal with `asset_class` (`stock` | `etf` | `etc`). There are not three separate graphs.

### Flow (markets open)

```mermaid
flowchart LR
  startNode[START] --> supervisor
  supervisor -->|skip| endNode[END]
  supervisor -->|continue| dispatch
  dispatch --> market_data
  dispatch --> news_analyst
  dispatch --> discovery
  market_data --> analyst
  news_analyst --> analyst
  discovery --> analyst
  analyst --> notifier
  notifier --> endNode
```

### Flow (all watchlist exchanges closed)

```mermaid
flowchart LR
  startNode[START] --> supervisor
  supervisor -->|skipped| endNode[END]
```

The supervisor uses the market calendar ([`src/pia/tools/market_calendar.py`](../src/pia/tools/market_calendar.py)). When `skipped` is set, workers do not run. **Manual** runs (`run_type=manual`, including dashboard Refresh) bypass the calendar so operators can refresh last available data on weekends/holidays. Skipped *scheduled* runs preserve prior signals in `state.json` instead of wiping them.

### Parallel fan-out

After `dispatch`, LangGraph `Send` runs three workers in parallel, then joins at `analyst`:

| Node | Module | Responsibility |
|------|--------|----------------|
| `supervisor` | [`src/pia/nodes/supervisor.py`](../src/pia/nodes/supervisor.py) | Load watchlist, decide skip vs continue, seed state |
| `dispatch` | [`src/pia/graph.py`](../src/pia/graph.py) | Pass-through; fan-out edge |
| `market_data` | [`src/pia/nodes/market_data.py`](../src/pia/nodes/market_data.py) | OHLCV + indicators (RSI, MACD, EMA, Bollinger) per ticker |
| `news_analyst` | [`src/pia/nodes/news_analyst.py`](../src/pia/nodes/news_analyst.py) | RSS / Google News; batched LLM sentiment scoring (+ lean skills) |
| `discovery` | [`src/pia/nodes/discovery.py`](../src/pia/nodes/discovery.py) | Suggest related tickers in the same asset class when possible (+ class skill) |
| `analyst` | [`src/pia/nodes/analyst.py`](../src/pia/nodes/analyst.py) | Rule-based signals + optional LLM rationale polish (+ class/technical/news skills); `asset_class` on each signal |
| `notifier` | [`src/pia/nodes/notifier.py`](../src/pia/nodes/notifier.py) | Telegram/email; lines grouped by Stocks / ETFs / ETCs |

Graph nodes are wrapped with OpenTelemetry spans `pia.graph.<name>` when telemetry is enabled.

## Rules vs LLM (Monitor)

Keep deterministic logic in code. In Monitor mode the LLM handles **classification and language only** — not chain-of-thought trading decisions. Lean Agent Skills are injected so wording and class policy stay aligned with Advisor (signals still come from rules).

```mermaid
flowchart TB
  rules[Code_rules_indicators_thresholds]
  llm[LLM_get_llm]
  skills[.agents_skills]
  rules --> signals[BUY_SELL_HOLD_WATCH]
  skills --> llm
  llm --> polish[News_scores_discovery_JSON_rationale]
  signals --> stateFile[state.json]
  polish --> stateFile
```

- Monitor uses `get_llm()` — Ollama knobs `reasoning=False`, smaller `num_ctx` / `num_predict`.
- Never enable Advisor-style reasoning inside Monitor nodes.
- Skill selection: `select_monitor_skills()` in [`src/pia/skills/`](../src/pia/skills/) — class skills for the tickers in scope; technicals + news for analyst polish; news for sentiment scoring; class only for discovery.

## Asset classes

- Entries carry `asset_class` from the file they were loaded from ([`src/pia/config.py`](../src/pia/config.py) `load_watchlists()`).
- Fundamentals / P/E-style metrics are stock-oriented; ETF/ETC paths soften or skip valuation where N/A.
- News queries are biased by class (company name vs ETF vs commodity wording).
- Dashboard, console, and notifications present **sections per class**.

## Advisor path (not in the Monitor LangGraph)

Advisor does **not** run inside the Monitor graph. It reads the latest `state.json`, may fetch headlines / optional fundamentals / indicator scans in Python, then calls `get_advisor_llm()` in a **tool-calling loop** so the model can request live data.

Monitor still does **not** use LangChain `@tool` — its helpers under `src/pia/tools/` are plain Python functions invoked by graph nodes.

```mermaid
flowchart TB
  ask[User_ask_or_brief]
  resolve[resolve_targets_skills]
  fetch[News_optional_scan_fundamentals]
  loop[invoke_with_tools]
  ask --> resolve --> fetch --> loop
  stateFile[data_state.json] --> loop
  skills[.agents_skills] --> resolve
  tools[get_quote_get_performance_rank_performance_get_risk]
  loop -->|"model_tool_call"| tools
  tools -->|"ToolMessage_JSON"| loop
  loop --> answer[Final_text_answer]
```

| Surface | Entry |
|---------|--------|
| Core | [`src/pia/nodes/advisor.py`](../src/pia/nodes/advisor.py) `advisor_respond()` |
| Tool loop | [`src/pia/advisor_tool_loop.py`](../src/pia/advisor_tool_loop.py) `invoke_with_tools()` |
| Web | [`src/pia/web/advisor_service.py`](../src/pia/web/advisor_service.py) SSE — logs on **`pia-web`** |
| Telegram | [`src/pia/main.py`](../src/pia/main.py) + [`src/pia/bot/telegram_handlers.py`](../src/pia/bot/telegram_handlers.py) — logs on **`pia-bot`** |
| CLI | `uv run pia-advisor` |

### Tools the Advisor model can call

When `ADVISOR_FETCH_QUOTES=true` (default), Advisor binds LangChain tools via `llm.bind_tools(...)` and runs until the model returns a final text message (or max rounds). The same path works for **Ollama** (tool-capable models), **Anthropic**, and **OpenAI** / OpenAI-compatible (`vllm`) through [`src/pia/llm.py`](../src/pia/llm.py).

| Tool | Definition | When the model should call it | Returns |
|------|------------|-------------------------------|---------|
| `get_quote` | [`src/pia/tools/quote_tool.py`](../src/pia/tools/quote_tool.py) `@tool` | Needs live price, daily change %, volume, or currency for a ticker | JSON string (`ticker`, `price`, `change_pct`, `volume`, `currency`, `as_of`) |
| `get_performance` | [`src/pia/tools/performance_tool.py`](../src/pia/tools/performance_tool.py) `@tool` | Single-ticker period return (`1wk` / `1mo` / `3mo` / `ytd` / `1y`) | JSON (`return_pct`, start/end prices & dates, or `error`) |
| `rank_performance` | same module `@tool` | Best/worst across watchlist or an asset class | JSON (`ranked` by `return_pct` desc, `errors`) |
| `get_risk` | [`src/pia/tools/risk_tool.py`](../src/pia/tools/risk_tool.py) `@tool` | Volatility / beta / max drawdown (`6mo` / `1y`) | JSON (`std_dev_ann_pct`, `max_drawdown_pct`, `beta`, `benchmark`, …) |
| `compute_allocation` | [`src/pia/tools/allocation_tool.py`](../src/pia/tools/allocation_tool.py) `@tool` | Exact currency amounts from weights for stated capital | JSON (`legs[].amount`, `sum_amounts`, `ok`) |

Live quotes, period returns, risk stats, and allocation euros are **not** pre-fetched into the Advisor prompt when tools are enabled — the model must call them. Look for log lines `Advisor tool round N: get_quote` / `get_performance` / `rank_performance` / `get_risk` / `compute_allocation`. Investor preferences (`data/investor_preferences.json`, Settings) are injected into every Advisor prompt. See [`plans/get_risk_tool.md`](plans/get_risk_tool.md) and [`plans/allocation_advisor.md`](plans/allocation_advisor.md).

**Asset-class hard scope (Advisor `/ask`):** when the question clearly names ETFs, stocks, or ETCs, watchlist + Monitor signals in the prompt are filtered to that class only (so a stock like `MU` cannot be cited as an ETF). Skills activate for the scoped class. Conversation history that mentions out-of-scope tickers is stripped when a class scope is active.

**Period performance:** when `ADVISOR_FETCH_QUOTES=true` (tools enabled), period/ranking asks go through the LLM with instructions to call `rank_performance` / `get_performance`. When tools are disabled, Advisor returns a **deterministic refusal** instead of inventing returns. See [`plans/get_performance_tool.md`](plans/get_performance_tool.md).

```mermaid
sequenceDiagram
  participant User
  participant Advisor as advisor_respond
  participant LLM as get_advisor_llm
  participant Rank as rank_performance
  User->>Advisor: best_ETF_last_week
  Advisor->>LLM: scoped_ETFs_plus_tools
  LLM-->>Advisor: tool_calls_rank_performance
  Advisor->>Rank: asset_class_etf_period_1wk
  Rank-->>Advisor: ranked_JSON
  Advisor->>LLM: ToolMessage
  LLM-->>Advisor: final_plain_text
  Advisor-->>User: answer
```

Set `ADVISOR_FETCH_QUOTES=false` to disable Advisor tools (no live quotes or period returns). If `bind_tools` fails for a given backend, Advisor falls back to a plain invoke without tools.

### Skills

Runtime Agent Skills ([agentskills.io](https://agentskills.io/specification)) live under [`.agents/skills/`](../.agents/skills/). Loader: [`src/pia/skills/`](../src/pia/skills/).

| Path | Activation |
|------|------------|
| **Advisor** | `select_skills()` by asset class and question intent |
| **Monitor** | `select_monitor_skills()` — lean subset for news / discovery / analyst polish LLM calls |

Shared catalog: `stock-analysis`, `etf-analysis`, `etc-analysis`, `market-technicals`, `news-sentiment`.

### Daily brief structure

`/brief` prompts the model for compact plain-text labels (not markdown headings):

1. `STOCKS`
2. `ETFS`
3. `ETCS` (omit if watchlist empty)
4. `THEMES` (short cross-class bullets, or `None.`)

Context is grouped by `asset_class` before the LLM call so classes are not mixed into one soup.

## Scheduling surfaces

Who runs Monitor on the clock depends on the environment:

| Environment | Mechanism | `PIA_MONITOR_SCHEDULER` |
|-------------|-----------|-------------------------|
| Local `uv run pia-web` / default Compose | APScheduler in [`src/pia/monitor_scheduler.py`](../src/pia/monitor_scheduler.py) | `true` (default) |
| Compose Ofelia profile | External cron containers | `false` — see [compose.md](compose.md) |
| Kubernetes / OpenShift | CronJobs `pia-run-*` | `false` on Deployments — see [kubernetes.md](kubernetes.md), [openshift.md](openshift.md) |

Dashboard **Refresh Monitor** (`POST /api/monitor/run`) always triggers one manual run under a process-wide lock (does not replace the schedule).

## LLM providers (summary)

Default: **Ollama on the host** (`PIA_LLM_PROVIDER=ollama`).

| Provider | Typical env |
|----------|-------------|
| Ollama | `OLLAMA_BASE_URL`, `OLLAMA_MODEL` |
| vLLM / OpenAI-compatible | `PIA_LLM_PROVIDER=vllm`, `OPENAI_BASE_URL` or `LLM_BASE_URL`, `OPENAI_MODEL` or `VLLM_MODEL` |
| Anthropic | `PIA_LLM_PROVIDER=anthropic`, `ANTHROPIC_API_KEY` |
| Split | `PIA_LLM_MONITOR_PROVIDER` / `PIA_LLM_ADVISOR_PROVIDER` |

Factory details: [`src/pia/llm.py`](../src/pia/llm.py). Deploy-specific URLs: [compose.md](compose.md), [kubernetes.md](kubernetes.md), [openshift.md](openshift.md).

## Telemetry

Optional OTLP GenAI traces (`PIA_OTEL_ENABLED`). Spans include `pia.graph.*`, `gen_ai.chat.*`, `pia.advisor.*`, `pia.skills.activated`. Local Aspire Dashboard: [`deploy/otel/README.md`](../deploy/otel/README.md).

## Related entry points

| Command | Role |
|---------|------|
| `uv run pia-web` | Web UI + optional in-process scheduler |
| `uv run pia-bot` | Telegram + optional in-process scheduler |
| `uv run pia-run --run-type …` | One-shot Monitor (timers / CronJobs / Ofelia) |
| `uv run pia-graph` | Dev Monitor run with Rich console |
| `uv run pia-console` | Read-only terminal dashboard of `state.json` |
