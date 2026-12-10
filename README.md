# NAO Agent

An AI-powered voice assistant agent for the **SoftBank NAO v6 humanoid robot**. It listens for speech via the robot's microphone, transcribes it with Whisper, processes the request through a local LLM (OpenAI-compatible API), and executes actions on the robot.

## Prerequisites

- SoftBank NAO v6 robot on the same network (or a NAOqi simulator)
- Docker with NVIDIA Container Toolkit (for GPU-accelerated inference)

## Quick Start (Production)

```bash
# Edit infra/.env with your ROBOT_IP
docker compose up -d
```

Run from the repository root — the compose file is `docker-compose.yml` at the root.
The former `infra/compose.yml` no longer exists; `infra/` only holds `.env`, the
`data/` and model-cache directories that are bind-mounted into the services.

This starts three services:
- `llama-server` (port 8080) — LLM inference with Qwen2.5-14B
- `whisper-server` (port 8081) — speech recognition with large-v3-turbo
- `nao-agent` — the agent itself

The 8.4 GB Qwen model is cached in `infra/hf_cache` and the 548 MB whisper model in
`infra/whisper_models`, so the first startup downloads them once and every later start
reuses them. These directories must stay writable by the containers (they run as root),
otherwise `infra/hf_cache` maps as empty and llama.cpp re-downloads the whole model on each start.

## Development

### VS Code Dev Container

Open the project in VS Code and reopen it in the container (`.devcontainer/devcontainer.json`).
The image is built from the `dev` stage of the root `Dockerfile`, so the container has the same
Python 3.13 + qi + dependencies as production, plus git, sudo and the `opencode` CLI.

- opencode state (`~/.opencode`: sessions, db, logs, config) lives in the `opencode-data` named
  volume, so it survives container rebuilds.
- `runServices` in `.devcontainer/devcontainer.json` must list every service that has to come up
  with the container. It currently lists `dev`, `llama-server` and `whisper-server` — a service
  that is defined in `docker-compose.yml` but missing from `runServices` is never started by
  "Reopen in Container" / `devcontainer up`.
- To change the opencode version, rebuild with `--build-arg OPENCODE_VERSION=x.y.z`.
- Port 4096 (OpenCode Web) is auto-forwarded, but nothing starts it for you — run `opencode` (TUI)
  or `opencode serve` in a terminal inside the container.
- The workspace container reads `ROBOT_IP` from `infra/.env` and defaults `WHISPER_URL`,
  `OPENAI_BASE_URL` and `MODEL` to the sibling services, so `python main.py` runs directly
  inside the dev container against the same llama/whisper backends as production.

## Configuration

All configuration is via environment variables (see `.env.example`):

| Variable | Default | Description |
|---|---|---|
| `ROBOT_IP` | — | NAO robot IP address |
| `ROBOT_PORT` | `9559` | NAOqi port |
| `ROBOT_USERNAME` | `nao` | SSH username |
| `ROBOT_PASSWORD` | `nao` | SSH password |
| `WHISPER_URL` | — | whisper.cpp server URL |
| `OPENAI_BASE_URL` | — | LLM API base URL |
| `OPENAI_API_KEY` | `sk-no-key-required` | LLM API key |
| `MODEL` | `Qwen2.5-14B-Instruct-GGUF` | LLM model name; must match `LLAMA_ARG_ALIAS` in `docker-compose.yml` |
| `SSH_PORT` | `22` | SSH port for SFTP |
| `LOCAL_WAV_PATH` | `./capture.wav` | Downloaded audio path |
| `STRUCTURED_OUTPUT` | `true` | Send the step schema as `json_schema` for constrained decoding (GBNF). `false` = free-form generation |
| `VAD_SENSITIVITY` | unset | Voice activity detector sensitivity `0.0`–`1.0`; higher detects quieter speech. Empty keeps the robot's default |
| `ASR_LANGUAGE` | `auto` | whisper language hint. `auto` detects the language per utterance |
| `DEFAULT_LANGUAGE` | `polish` | Language kept when detection is not confident, and at startup. Must have a voice pack on the robot |
| `MODEL` | `Qwen2.5-14B-Instruct-GGUF` | LLM model name; must match `LLAMA_ARG_ALIAS` in `docker-compose.yml` |

**Languages:** the robot follows the language ASR detects for each utterance —
the prompt, the validator and the TTS voice all use the same one, and the
prompt forbids mixing languages within a single answer. Only languages with a
voice pack installed on the robot are used; the rest fall back to
`DEFAULT_LANGUAGE` with a warning. NAO V6 ships a set of default voices, and
Polish was uploaded separately through the cloud.

System prompt (`data/system_msg.txt`) — editable file that sets the LLM's language, role, and behavior

## Adding Actions

Decorate a method in `python/robot/actions.py` with `@action("description")`:

```python
@action("Wave the right hand")
def wave_right_hand(self, duration: int = 3) -> str:
    ...
```

The LLM receives action descriptions automatically and can invoke them via structured JSON steps.


## Tech Stack

| Technology | Role |
|---|---|
| Python 3.13 | Application language |
| NAOqi (libqi-python) | SoftBank NAO robot SDK |
| OpenAI Python SDK | LLM API client |
| whisper.cpp | On-device speech recognition |
| llama.cpp | On-device LLM inference |
| paramiko | SSH/SFTP audio transfer |
| httpx | HTTP client |
| ddgs | DuckDuckGo web search |
| Docker Compose | Service orchestration |

**Language support:** Currently only Polish is fully supported (system prompt, ASR language model, speech recognition vocabulary).
**Tested with:** Qwen2.5-14B-Instruct (Q4_K_M) + whisper-large-v3-turbo (Q5_0) on NVIDIA Quadro RTX 6000 (24 GB VRAM).

---

> **Disclaimer**: This project is **experimental** and intended **for educational and research purposes only**. It was developed under a very tight deadline, which significantly impacted the overall quality, structure, and completeness of the codebase. Use at your own risk. It may contain bugs, incomplete features, security limitations, or unexpected behavior. The author assume no responsibility for any damage or injury caused by operating a physical robot with this software. Always supervise the robot and have a hard stop mechanism available. This is not a production-ready system.
