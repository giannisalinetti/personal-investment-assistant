# Personal Investment Assistant — Product Requirements

What PIA must do and must not do. How it does it is in [docs/agent_architecture.md](docs/agent_architecture.md); how to run and deploy it is in the [README](README.md) and [docs/](docs/README.md).

## Purpose

PIA is an **advisory-only** assistant for one investor. It watches a watchlist of stocks, ETFs and ETCs, gives each instrument an explicit call, alerts when a call changes, and answers questions so the investor can decide. The investor always decides and acts; PIA never does.

## Users and scope

- **One operator per deployment.** The person who installs PIA is the only user. There are no accounts, roles or tenants.
- **Watchlist, not portfolio.** PIA knows the instruments on the watchlist, optional investor preferences and public market data. It does not import holdings, balances or cost basis. Capital questions use an amount the user states ("how would I split €50k?").

## Non-goals

- Executing trades or connecting to a broker.
- Tracking a real portfolio or its performance.
- Backtesting.
- A hosted, multi-user service.
- Real-time (tick-level) trading signals: calls use daily candles.

## Instruments

- Three asset classes, each with its own file: `watchlists/stock.yaml`, `watchlists/etf.yaml`, `watchlists/etc.yaml`. Each entry has a Yahoo Finance ticker and a name.
- The user can add and remove tickers in the dashboard **Settings**. Changes are stored in `data/watchlists_override.json` and replace that class's YAML list until reset.
- Exchange suffixes follow Yahoo Finance (`VWCE.DE`, `ASML.AS`). Prices keep the listing's currency.

## Monitor

### Calls

- Every watchlist instrument gets exactly one call: **BUY**, **HOLD**, **TRIM** or **SELL**. TRIM and SELL mean "if you hold it".
- Each call has a confidence (**High / Med / Low**), the last price, the analyst target and upside when there is one, a stop for BUYs (2× ATR below the price), up to 3 short reasons, and an optional news risk.
- **The call is deterministic.** A rules engine scores the evidence; the LLM never picks the action or produces a price level. The same evidence always gives the same call.
- Evidence per asset class:

  | Class | Components (weight) |
  |---|---|
  | Stock | analyst consensus and target (40%), technicals (30%), trend (15%), news (15%) |
  | ETF, ETC | technicals (35%), trend (45%), news (20%) |

  Technicals are RSI, MACD and EMA 50/200 on about one year of daily candles. Components without data are left out and the weights renormalized.
- The LLM's only job in the Monitor is to score the recent headlines per ticker: a sentiment and at most one concrete risk.
- A ticker Yahoo Finance has no data for is reported as **NO DATA**, never guessed.

### Schedule and notifications

- Runs at **08:00, 13:00 and 17:30** in the configured timezone, plus on demand (dashboard **Refresh Monitor**, `pia monitor`).
- Scheduled runs are skipped when every exchange on the watchlist is closed (weekends, exchange holidays). Manual runs always run.
- Notifications go to Telegram and/or email:

  | Run | Sends |
  |---|---|
  | 08:00, 13:00 | Only tickers whose action changed, marked "(was X)"; nothing if none changed |
  | 17:30 | The full digest |
  | Manual | The full digest, unless run quietly |

- The digest groups tickers by action (BUY, TRIM, SELL, HOLD), with ticker, price, target, confidence and a comments line each.

## Advisor

- Available in the web chat, in Telegram (`/ask`) and in the terminal (`pia ask`).
- **Verdicts are consistent with the Monitor.** "Should I buy X?" returns the same call, confidence, target and stop the Monitor's rules give for X, for any ticker on the watchlist or not. The LLM may only word the reasons and the risk.
- **Price moves:** "Why did X move on <day>?" returns the move, the benchmark's move that day, and a likely driver drawn only from that session's headlines, or "no clear catalyst".
- **Open questions** (performance rankings, risk, allocation of stated capital, indicator scans, news): answered by an agent that calls tools and quotes only their numbers. It must never invent a price, return, indicator value, target, headline or amount.
- **Allocation** uses the investor preferences and returns amounts computed by a tool, never by the LLM.
- **Scope:** a question about one asset class ("my ETFs") is answered from that class only.
- **Brief** (`/brief`, **Brief** button, `pia ask --brief`) returns the latest digest without an LLM call. If the last Monitor run is older than the stale threshold, the Monitor runs first.
- **Memory:** each surface keeps its own conversation (web, each Telegram chat, terminal) across restarts. **Clear** (`/clear`) starts over.
- If the model is unavailable, the Advisor answers with a short message saying so instead of failing.
- Answers carry no boilerplate disclaimers.

## Dashboard

- A table of all calls with action, confidence, price and reasons, the last run time and the next scheduled runs.
- A price chart per ticker (1D, 1W with 5-minute bars; 1M to 1Y daily with EMA 50/200), the analyst target and the stop.
- Markers for notable daily moves (at least 3% and at least 2.5× recent daily volatility), each with the move explanation from the Advisor's price-move feature.
- Settings for the watchlists and the investor preferences.
- The web UI binds to localhost by default. When exposed, `PIA_WEB_TOKEN` must protect the API.

## Telegram

- The bot answers only the configured chat (`TELEGRAM_CHAT_ID`) and ignores every other.
- Commands: `/brief`, `/ask <question>`, `/clear`, `/status` (last run, scheduler, next runs), `/stop`.
- `/stop` stops the bot. When the bot runs inside `pia web`, the dashboard keeps running.
- Only one process may poll a bot token at a time.

## LLM providers

- The user chooses the model: a cloud API (Anthropic, OpenAI), a local Ollama, or a self-hosted OpenAI-compatible server (vLLM). Neither cloud nor local is required.
- The Monitor and the Advisor can use different providers.
- A fresh checkout defaults to Ollama, so it runs without an account or key.
- With a cloud provider, the provider receives watchlist tickers, headlines and the user's questions. With a local model, prompts stay on the machine. In every mode, tickers reach Yahoo Finance and the news feeds.

## Deployment and operations

- Runs from a source checkout (`uv run pia …`), with Docker or Podman Compose at home, or on Kubernetes / OpenShift.
- One long-running process (`pia web`) serves the dashboard, runs the schedule and the Telegram bot. On clusters, CronJobs may own the schedule instead.
- State lives in `data/` (`state.json`, `pia.db`, overrides, preferences) and survives restarts and upgrades.
- Optional OpenTelemetry traces for graph steps and every LLM call.

## Data sources

- Prices, analyst ratings and targets: Yahoo Finance.
- News: Google News search per ticker and configured RSS feeds.
- A data source failing for one ticker must not stop the run; the ticker is reported as unavailable.
