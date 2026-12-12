# PIA containers (Docker Compose / Podman Compose)

**Home packaging** for PIA. Full guide: [docs/compose.md](../docs/compose.md).

Architecture: [docs/agent_architecture.md](../docs/agent_architecture.md). Kubernetes: [docs/kubernetes.md](../docs/kubernetes.md). OpenShift AI: [docs/openshift.md](../docs/openshift.md).

## Prerequisites

| Requirement | Install / check |
|-------------|-----------------|
| **Podman** *or* **Docker** | `podman --version` or `docker --version` |
| **Compose provider** | `podman-compose` / `podman compose`, **or** `docker compose` / `docker-compose` |
| **An LLM** | An Anthropic / OpenAI API key, **or** [Ollama](https://ollama.com) on host port `11434` with the model pulled |
| `.env` at repo root | `cp .env.example .env`, then set the provider (below) |

Stub / GPU profiles are optional overrides — see [docs/compose.md](../docs/compose.md).

## Quick start

```bash
cd /path/to/personal-investment-assistant
cp .env.example .env
# Cloud model: PIA_LLM_PROVIDER=anthropic + ANTHROPIC_API_KEY (or openai + OPENAI_API_KEY). Nothing else.
# Local model: PIA_LLM_PROVIDER=ollama + OLLAMA_MODEL (pulled). up.sh applies the networking override:
#   Linux Podman  — pasta → host 127.0.0.1:11434 (no OLLAMA_HOST change)
#   Docker Desktop Mac — host.docker.internal (Metal; no OLLAMA_HOST change)
#   Docker Engine Linux — host.docker.internal + export OLLAMA_HOST=0.0.0.0:11434

./docker/up.sh
# same as: make up
```

Dashboard: http://127.0.0.1:8765

`./docker/up.sh` (and the root `Makefile`) pick Podman or Docker, a Compose provider, and the right networking override (`compose.podman.yml` or `compose.docker.yml`).

| Command | Equivalent |
|---------|------------|
| `make up` / `./docker/up.sh` | Build + start default stack (LLM from `.env`) |
| `make build` | Build `localhost/pia:local` only |
| `make down` | Stop Compose stack |
| `make logs` | Follow `pia-web` logs (web UI, scheduler, Telegram bot) |
| `make stub` | Stub profile (no GPU / no Ollama) |
| `make gpu` | GPU vLLM profile |
| `make help` | List commands |

Equivalent manual commands:

```bash
podman build -t localhost/pia:local -f docker/Dockerfile .
podman-compose -f docker/compose.yml up -d
```

## Quick start — stub (no GPU, no Ollama)

```bash
make stub
# or: ./docker/up.sh stub
```

Manual equivalent:

```bash
podman build -t localhost/pia:local -f docker/Dockerfile .
podman build -t localhost/pia-llm-stub:local -f docker/llm-stub/Dockerfile docker/llm-stub

podman-compose -f docker/compose.yml -f docker/compose.stub.yml --profile stub up -d

curl -s http://127.0.0.1:8765/api/health
podman-compose -f docker/compose.yml -f docker/compose.stub.yml --profile stub run --rm pia-run pia monitor --run-type manual
```

## Profiles (summary)

| Profile / override | Purpose |
|--------------------|---------|
| (default) | `pia-web` (incl. Telegram bot) + one-shot `pia-run`; cloud model or host Ollama via `.env` |
| `--profile stub` + `compose.stub.yml` | OpenAI-compatible stub |
| `--profile gpu` + `compose.gpu.yml` | Real vLLM on NVIDIA |
| `--profile schedule` + `compose.schedule.yml` | Ofelia (set `PIA_MONITOR_SCHEDULER=false`) |

Default Monitor schedule is **in-process** APScheduler (`PIA_MONITOR_SCHEDULER=true`). See [docs/compose.md](../docs/compose.md) for env matrix, volumes, and troubleshooting.
