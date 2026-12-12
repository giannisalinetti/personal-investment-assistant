# PIA - Personal Investment Assistant

PIA is an agent-based tool implemented with LangGraph to help make decisions on **stocks**, **ETFs**, and **ETCs**.

## Requirements (home / laptop)

To **run** PIA as an always-on stack you need all of the following:

| Requirement | Notes |
|-------------|--------|
| **Podman** *or* **Docker** | Container runtime |
| **Compose provider** | `podman-compose` / `podman compose`, **or** `docker compose` / `docker-compose` |
| **Ollama on the host** | Default LLM — install from [ollama.com](https://ollama.com); keep it running on port `11434`. **Pull models yourself** (`ollama pull …`); PIA/Compose never auto-pull from `.env` |
| Repo checkout | Includes `watchlists/` and `.agents/skills/` |

Optional: Telegram bot token (`TELEGRAM_*` in `.env`) for Advisor chat. Cluster deploy uses Kubernetes or OpenShift instead — see docs below.

## Quick start — Run (Compose)

PIA talks to **Ollama on the host**. Compose does **not** start Ollama and does **not** download models — you install Ollama once, pull a model, then start PIA.

### 1. Install and start Ollama

Install from [ollama.com](https://ollama.com), then make sure the daemon is running on port `11434`.

**macOS**

```bash
# After installing the Ollama app from ollama.com:
open -a Ollama
```

**Linux**

```bash
# Install (official script — see https://ollama.com/download/linux for details)
curl -fsSL https://ollama.com/install.sh | sh

# Start / enable the service (typical systemd install)
sudo systemctl enable --now ollama
# Check it is up:
systemctl status ollama
curl -sf http://127.0.0.1:11434/api/tags >/dev/null && echo "Ollama is listening"
```

If `systemctl` is not used on your distro, run `ollama serve` in a terminal (or follow your package’s docs) so something is listening on `11434`.

### 2. Pull a model (required)

Set the same name in `.env` as `OLLAMA_MODEL`. PIA only **uses** that name; it never runs `ollama pull` for you.

```bash
# Recommended default (matches .env.example) — fits a typical ~8 GB VRAM laptop GPU
ollama pull qwen3:8b
ollama list   # confirm the model is present
```

**Model ideas for a local machine**

| Hardware | Example `OLLAMA_MODEL` | Notes |
|----------|------------------------|--------|
| Average GPU (~8 GB VRAM) | `qwen3:8b` (default) | Good balance for Monitor + Advisor |
| Average GPU (lighter) | `qwen2.5:7b` or `llama3.1:8b` | Solid fallbacks if Qwen3 misbehaves |
| Stronger GPU (~12–16 GB) | `qwen3:14b` | Better Advisor quality, slower |
| CPU only (no GPU) | `llama3.2:3b` or `qwen2.5:3b` | Usable; expect slower replies — avoid 7B+ on CPU if you can |

Then point `.env` at it, for example:

```bash
PIA_LLM_PROVIDER=ollama
OLLAMA_MODEL=qwen3:8b
# CPU-only example instead:
# OLLAMA_MODEL=llama3.2:3b
```

### 3. Start PIA

```bash
cd /path/to/personal-investment-assistant
cp .env.example .env
# Edit .env: set OLLAMA_MODEL (see above). Prefer ./docker/up.sh so networking is set for you:
#   Linux Podman — pasta → host 127.0.0.1 (no OLLAMA_HOST change)
#   Docker Desktop Mac — host.docker.internal (Metal)
#   Docker Engine Linux — host.docker.internal + OLLAMA_HOST=0.0.0.0:11434 on the host

./docker/up.sh
# same as: make up
```

Dashboard: http://127.0.0.1:8765

If Advisor fails with a connection error, see [docs/compose.md](docs/compose.md) troubleshooting (runtime-specific Ollama listen / URL rules). Never use `http://localhost:11434` *inside* a container.

Default Monitor schedule is in-process APScheduler inside `pia-web` (08:00 / 13:00 / 17:30). Set `PIA_MONITOR_SCHEDULER=false` if you use K8s CronJobs or Compose Ofelia instead.

Full Compose guide (profiles, volumes, troubleshooting): [docs/compose.md](docs/compose.md).

## Develop (uv)

For contributors and CLI tools without containers:

```bash
uv sync
cp .env.example .env   # OLLAMA_BASE_URL=http://localhost:11434 is fine on the host
open -a Ollama
ollama pull qwen3:8b   # same model as OLLAMA_MODEL — PIA does not pull it
uv run pia-web         # http://127.0.0.1:8765
# optional: uv run pia-bot | pia-run | pia-graph | pia-console | pia-advisor
make check             # ruff + mypy + pytest (dev group installed by uv sync)
```

## Documentation

| Guide | Description |
|-------|-------------|
| [docs/compose.md](docs/compose.md) | Docker / Podman Compose (home packaging) |
| [docs/kubernetes.md](docs/kubernetes.md) | Kubernetes deploy |
| [docs/openshift.md](docs/openshift.md) | OpenShift + OpenShift AI (vLLM serving) |
| [docs/agent_architecture.md](docs/agent_architecture.md) | LangGraph Monitor + Advisor design |
| [docs/README.md](docs/README.md) | Index + **keep docs updated** rule |

Short pointers: [docker/README.md](docker/README.md), [deploy/k8s/README.md](deploy/k8s/README.md). Product spec: [SPEC.md](SPEC.md).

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
- **Manual runs** (dashboard **Refresh Monitor**, `pia-run`, `pia-graph`): always send the full digest. `--quiet` refreshes without sending; `--print` writes the digest to stdout.

### Price chart and notable moves

Click a dashboard row to see its price chart. **1D** and **1W** show 5-minute bars, and 1D adds a previous-close line. **1M–1Y** show the daily close with EMA 50 and EMA 200. Every range shows the analyst target and the stop.

- **Markers:** ▲/▼ markers show the range's largest daily moves, at most 8 of them. A day counts when its move is at least 3% and at least 2.5× the stock's recent daily volatility.
- **Move details:** clicking a marker, or a chip under the chart, shows:
  - the benchmark's move that day (S&P 500, DAX, AEX, FTSE 100 or CAC 40, by listing), with the move labelled *stock-specific* or *mostly market-wide*;
  - an *Earnings news* tag when the headlines are about results;
  - the most relevant Google News headlines from that session and the one before;
  - a one-line **likely driver** written by the LLM from those headlines only, or "No clear catalyst".
- **Caveat:** the explanation shows that the news and the move happened together, not that the news caused it.
- **Cache:** explanations are cached in `data/pia.db`.

A ticker that Yahoo Finance has no data for shows as **NO DATA**. One added in Settings after the last run shows as **PENDING**.

## Watchlists

Edit separate files under `watchlists/`:

- `watchlists/stock.yaml`
- `watchlists/etf.yaml`
- `watchlists/etc.yaml`

## LLM providers

Default is **Ollama on the host** (see Quick start). For cloud / SOTA APIs, change `.env` and restart `pia-web` / `pia-bot`. Watchlist tickers, signals, and headlines are sent to the provider you choose.

### Anthropic (example)

Use a cloud Claude model for everything:

```bash
PIA_LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=sk-ant-...          # from console.anthropic.com
ANTHROPIC_MODEL=claude-sonnet-5-5
```

Or keep Monitor cheap/local and use Anthropic only for Advisor:

```bash
PIA_LLM_PROVIDER=ollama               # default fallback
PIA_LLM_MONITOR_PROVIDER=ollama
PIA_LLM_ADVISOR_PROVIDER=anthropic
OLLAMA_MODEL=qwen3:8b                 # still needed for Monitor
ANTHROPIC_API_KEY=sk-ant-...
ANTHROPIC_MODEL=claude-sonnet-5-5
```

Compose still needs a reachable `OLLAMA_BASE_URL` if Monitor (or either side) uses Ollama. With `PIA_LLM_PROVIDER=anthropic` alone, host Ollama is optional.

### OpenAI

```bash
PIA_LLM_PROVIDER=openai
OPENAI_API_KEY=sk-...
OPENAI_MODEL=gpt-6.2-sol
# OPENAI_BASE_URL=   # leave empty for api.openai.com
```

### vLLM / OpenAI-compatible (Compose `gpu`, Kubernetes, or OpenShift AI)

```bash
PIA_LLM_PROVIDER=vllm
OPENAI_BASE_URL=http://vllm:8000/v1   # or LLM_BASE_URL= / RHOAI route
OPENAI_MODEL=Qwen/Qwen3-8B            # or VLLM_MODEL=
OPENAI_API_KEY=not-needed
```

Inside Compose containers pointing at **host** Ollama, prefer `./docker/up.sh` (it applies `compose.podman.yml` or `compose.docker.yml`). Manual examples:

```bash
# Linux Podman + compose.podman.yml
OLLAMA_BASE_URL=http://127.0.0.1:11434
# Docker (Desktop or Engine)
OLLAMA_BASE_URL=http://host.docker.internal:11434
# Podman Desktop Mac (no pasta override)
OLLAMA_BASE_URL=http://host.containers.internal:11434
```

## Agent skills

Runtime skills live in `.agents/skills/` ([agentskills.io](https://agentskills.io/specification)). They auto-activate by asset class and intent for Advisor, and as a lean subset for Monitor LLM polish/scoring.

## Telemetry

See [deploy/otel/README.md](deploy/otel/README.md) for Aspire Dashboard on Podman and OTLP GenAI traces.

## More

See [SPEC.md](SPEC.md) for Telegram, scheduled runs, and the full specification. Prefer [docs/](docs/) for day-to-day operator and architecture reading.
