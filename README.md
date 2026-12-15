# PIA - Personal Investment Assistant

PIA watches your watchlist of **stocks**, **ETFs** and **ETCs** and helps you decide what to do with them. The **Monitor** runs three times a day and gives each instrument a **BUY / HOLD / TRIM / SELL** call from analyst targets, technicals, trend and news. The **Advisor** answers questions about it ("Should I buy ASML?", "How should I split €50k across my ETFs?", "Why did MU drop yesterday?"). You use it from a web dashboard, Telegram or the terminal. It's built with LangGraph and runs on a cloud model or entirely on your own machine.

> [!IMPORTANT]
> **Disclaimer:** Not financial advice, for personal and educational use.

![PIA dashboard: a summary of 1 BUY, 1 TRIM and 18 HOLD calls above cards for each stock, with price, analyst target and confidence](docs/images/dashboard-overview.png)

## Choose your model

PIA needs one LLM. Pick either column; both run the same features, and you can switch with one line in `.env`.

| | **Cloud model** (Anthropic Claude, OpenAI) | **Local model** (Ollama on your machine) |
|---|---|---|
| Setup | An API key in `.env` | Install Ollama, pull a model |
| Answer quality | Best: reliable tool use and routing, clear wording | Good with `qwen3:8b`; small models sometimes skip a tool or misroute a question |
| Speed | A few seconds per answer | Depends on your GPU; slow on CPU only |
| Cost | Pay per use: about 1 cent per Monitor run and a few cents per question with `claude-sonnet-5-5` | Free after the hardware |
| Privacy | Tickers, headlines and your questions go to the provider | Prompts stay on your machine |
| Hardware | Any machine | A GPU with ~8 GB VRAM for `qwen3:8b`; CPU-only works with a 3B model |

Either way, PIA fetches prices from Yahoo Finance and headlines from Google News and other RSS feeds, so your tickers reach those services. To run a model on a GPU server or cluster (vLLM, OpenShift AI), see [Deploying](#deploying).

## Requirements

- **Podman** or **Docker**, with Compose (`podman-compose`, `podman compose`, `docker compose` or `docker-compose`).
- **Either** an Anthropic or OpenAI API key, **or** Ollama on the host.
- Optional: a Telegram bot for alerts and chat, and SMTP credentials for email alerts.

## Quick start

```bash
git clone https://github.com/giannisalinetti/personal-investment-assistant.git
cd personal-investment-assistant
cp .env.example .env
```

### 1A. Cloud model

Get an API key and put it in `.env`:

```bash
# Anthropic: key from https://console.anthropic.com
PIA_LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=sk-ant-...
ANTHROPIC_MODEL=claude-sonnet-5-5

# or OpenAI: key from https://platform.openai.com
PIA_LLM_PROVIDER=openai
OPENAI_API_KEY=sk-...
OPENAI_MODEL=gpt-6.2-sol
```

API usage is billed separately from a Claude or ChatGPT subscription: the account needs API credits.

### 1B. Local model

Install [Ollama](https://ollama.com), make sure it's running on port `11434`, and pull a model. PIA never pulls models itself.

```bash
# macOS: install the app from ollama.com, then
open -a Ollama
# Linux
curl -fsSL https://ollama.com/install.sh | sh
sudo systemctl enable --now ollama

ollama pull qwen3:8b
```

`.env` already defaults to it (`PIA_LLM_PROVIDER=ollama`, `OLLAMA_MODEL=qwen3:8b`). Other sizes:

| Hardware | `OLLAMA_MODEL` |
|---|---|
| GPU, ~8 GB VRAM | `qwen3:8b` (default); `llama3.1:8b` as a fallback |
| GPU, 12–16 GB VRAM | `qwen3:14b`: better Advisor answers, slower |
| CPU only | `llama3.2:3b` or `qwen2.5:3b`: expect slow replies |

### 2. Start PIA

The same command for both paths:

```bash
./docker/up.sh        # or: make up
```

Open the dashboard at http://127.0.0.1:8765 and press **Refresh Monitor** for the first run. `up.sh` picks the networking that lets the containers reach Ollama on the host (Linux Podman, Docker Desktop and Docker Engine differ); with a cloud model it changes nothing. On Docker Engine for Linux, a local model also needs `OLLAMA_HOST=0.0.0.0:11434` on the host: see [docs/compose.md](docs/compose.md).

### 3. Optional: Telegram

1. In Telegram, send `/newbot` to **@BotFather** and copy the token.
2. Send your new bot any message, then open `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy the number in `"chat":{"id":…}`.
3. Set both in `.env` and restart:

```bash
TELEGRAM_BOT_TOKEN=123456789:AA...
TELEGRAM_CHAT_ID=123456789
```

PIA then sends the Monitor digests to that chat and answers `/brief`, `/ask <question>`, `/clear` and `/status` there. It ignores every other chat.

## Mixed setups

The Monitor and the Advisor can use different providers. A common split keeps the Monitor's frequent, simple calls local and sends only your questions to a cloud model:

```bash
PIA_LLM_MONITOR_PROVIDER=ollama
PIA_LLM_ADVISOR_PROVIDER=anthropic
OLLAMA_MODEL=qwen3:8b
ANTHROPIC_API_KEY=sk-ant-...
```

Unset values fall back to `PIA_LLM_PROVIDER`.

## What the Monitor sends

Each instrument gets one explicit call, **BUY / HOLD / TRIM / SELL**. TRIM and SELL mean "if you hold it". The call comes from deterministic rules over analyst consensus and targets, technicals, trend and news sentiment. The LLM only scores headlines.

```
PIA · Fri 11 Dec · 17:30 · 2 actions

🟢 BUY
**MSFT** $440 → $637 (+45%) · conf Med
  Comments: target +45% · 55/58 analysts Buy
**VWCE.DE** €165 · conf Med
  Comments: pullback in uptrend (-5%)

⚪ HOLD
**AAPL** $278 · conf Med
  Comments: mixed signals · trend ↑
**NVDA** $181 · conf Low
  Comments: news risk: export curbs
```

- **08:00 / 13:00:** sends only when a ticker's action changes, for example "TSLA TRIM (was HOLD)".
- **17:30:** always sends the full digest.
- **Manual runs** (dashboard **Refresh Monitor**, `pia monitor`): always send the full digest. `--quiet` refreshes without sending; `--print` writes the digest to stdout.

Digests go to Telegram and, with `EMAIL_ENABLED=true`, to email.

### Price chart and notable moves

Click a dashboard row to see its price chart. **1D** and **1W** show 5-minute bars, and 1D adds a previous-close line. **1M–1Y** show the daily close with EMA 50 and EMA 200. Every range shows the analyst target and the stop.

![Microsoft's card opened on its one-year price chart, with EMA 50 and EMA 200 lines, the stop level and markers on notable moves](docs/images/dashboard-chart.png)

- **Markers:** ▲/▼ mark the range's largest daily moves, at most 8. A day counts when its move is at least 3% and at least 2.5× the stock's recent daily volatility.
- **Move details:** clicking a marker shows the benchmark's move that day (labelled *stock-specific* or *mostly market-wide*), an *Earnings news* tag when relevant, the session's headlines, and a one-line **likely driver** written by the LLM from those headlines only. It shows that the news and the move happened together, not that one caused the other.

A ticker that Yahoo Finance has no data for shows as **NO DATA**. One added in Settings after the last run shows as **PENDING**.

## The Advisor

![The Advisor answering "Should I buy ASML?" with a HOLD call, price, target, reasons and main risk](docs/images/advisor.png)

Ask in the web chat, with `/ask` on Telegram, or with `pia ask` in a terminal. The Advisor routes each question:

- **"Should I buy ASML?"**: a card with the same BUY/HOLD/TRIM/SELL call, target and stop as the Monitor, for any ticker, on the watchlist or not.
- **"Why did MSFT jump on 30 July?"**: the move with the market context and the likely driver.
- **Anything else** ("best ETF last month", "split €50k across my ETFs", "lowest RSI in tech"): an agent that uses tools for quotes, performance, risk, analysts, news, indicator scans and allocation, and quotes only their numbers.

**Brief** (`/brief`) repeats the latest Monitor digest without an LLM call. Conversations are kept per surface in `data/pia.db`; **Clear** (`/clear`) starts over.

## Watchlists

Edit `watchlists/stock.yaml`, `watchlists/etf.yaml` and `watchlists/etc.yaml`, or use **Settings** in the dashboard (saved to `data/watchlists_override.json`).

## Develop (uv)

To run without containers you need [uv](https://docs.astral.sh/uv/) and Python 3.12 (`uv python install 3.12` if uv doesn't fetch it on its own):

```bash
uv sync
uv run pia web                 # dashboard, scheduler and Telegram bot: http://127.0.0.1:8765
uv run pia ask "Should I buy ASML?"
uv run pia monitor --print     # one Monitor run, digest to stdout
uv run pia --help              # also: pia bot, pia console
make check                     # ruff, mypy, pytest
```

On the host, a local model uses `OLLAMA_BASE_URL=http://localhost:11434` (the `.env.example` default).

## Deploying

| Guide | What it covers |
|---|---|
| [docs/compose.md](docs/compose.md) | Docker / Podman Compose at home: profiles, Ollama networking per runtime, vLLM on a local NVIDIA GPU, scheduling with Ofelia, troubleshooting |
| [docs/kubernetes.md](docs/kubernetes.md) | Kubernetes: CronJobs, cloud-only, stub and GPU (vLLM) overlays |
| [docs/openshift.md](docs/openshift.md) | OpenShift and OpenShift AI model serving |
| [deploy/otel/README.md](deploy/otel/README.md) | OpenTelemetry traces (GenAI spans) to the Aspire Dashboard |

## How it works

[docs/agent_architecture.md](docs/agent_architecture.md) describes the Monitor, moves and Advisor graphs, the decision rules, tools and memory. Runtime skills that tune prompts per asset class live in `.agents/skills/` ([agentskills.io](https://agentskills.io/specification)). The product requirements are in [SPEC.md](SPEC.md), and [docs/README.md](docs/README.md) indexes all documentation.
