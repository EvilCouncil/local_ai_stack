# 🐳 local_ai_stack

Unified Portainer GitOps Docker Compose stack (`cortana.evilcouncil.org`) running **OpenCode**, **OpenChamber**, and **Hermes Agent** over a shared `ai-stack-net` bridge network.

## 🏗️ Architecture

```
Laptop (`opencode attach`) ──────┐
                                 ▼
OpenChamber UI (:3000) ─────► opencode (:4096, `opencode serve`) ◄──── /srv/opencode (/workspace)
  └─ shares /srv/opencode        ▲
                                 │ (`opencode-remote` / `opencode run --attach`)
Hermes Agent (:5100/:5101) ──────┘
  └─ isolated /srv/hermes (/opt/data)
```

| Service | Image Repo | Image | Host Port(s) | Host Volumes (`:z` SELinux) |
|---------|------------|-------|--------------|-----------------------------|
| `opencode` | [`EvilCouncil/opencode-docker`](https://github.com/EvilCouncil/opencode-docker) | `ghcr.io/evilcouncil/opencode-docker:v2.3.0` | `4096 → 4096` | `/srv/opencode:/workspace:z`<br>`/srv/opencode-homedir:/home/opencode:z` |
| `openchamber` | [`EvilCouncil/openchamber-docker`](https://github.com/EvilCouncil/openchamber-docker) | `ghcr.io/evilcouncil/openchamber-docker:v2.7.2` | `3000 → 3000` | `/srv/opencode:/workspace:z`<br>`/srv/opencode-homedir:/mnt/opencode-home:z`<br>`/srv/openchamber:/home/openchamber/.config/openchamber:z` |
| `hermes-agent` | [`EvilCouncil/hermes-docker`](https://github.com/EvilCouncil/hermes-docker) | `ghcr.io/evilcouncil/hermes-docker:v0.23.1` | `5100 → 8642` (API)<br>`5101 → 9119` (Dashboard) | `/srv/hermes:/opt/data:z` |

## 🚀 Host Preparation (`cortana`)

Create the host bind-mount directories before deploying via Portainer:

```bash
sudo mkdir -p /srv/opencode /srv/opencode-homedir /srv/openchamber /srv/hermes
sudo chown -R 1000:1000 /srv/opencode /srv/opencode-homedir /srv/openchamber
```

*(Hermes manages `/srv/hermes` ownership automatically via its `s6-overlay` startup hook.)*

## 🔐 Portainer Stack Environment Variables

Set secrets in Portainer stack environment variables (never commit `.env`):

| Variable | Required | Description |
|----------|----------|-------------|
| `OPENCODE_SERVER_PASSWORD` | ✅ | Shared HTTP Basic Auth password for `opencode serve` |
| `OPENCHAMBER_UI_PASSWORD` | ✅ | Password for the OpenChamber web UI on `:3000` |
| `API_SERVER_KEY` | ✅ | Bearer token for Hermes API (`:5100/v1/...`, `openssl rand -hex 32`) |
| `HERMES_DASHBOARD_BASIC_AUTH_PASSWORD` | ✅ | Basic Auth password for Hermes Dashboard (`:5101`, min 8 chars) |
| `OPENCODE_SERVER_USERNAME` | ❌ | Defaults to `opencode` |
| `HERMES_DASHBOARD_BASIC_AUTH_USERNAME` | ❌ | Defaults to `hermes` |
| `OPENCHAMBER_LAN_URL` | ❌ | Optional LAN URL (e.g. `http://cortana.evilcouncil.org:3000`) |
| `HF_TOKEN` | ❌ | Optional HuggingFace Hub token for gated/private models |

## 🔄 Deploying / Updating via Portainer API

[`update_portainer.py`](update_portainer.py) creates the GitOps stack on `cortana` (if absent) or triggers an immediate Git pull + GHCR image redeploy (if already created), preserving existing Portainer stack secrets automatically:

```bash
# Check endpoint & stack status on cortana
PORTAINER_TOKEN=ptr_... ./update_portainer.py status

# Preview payload (secrets redacted)
PORTAINER_TOKEN=ptr_... ./update_portainer.py deploy --dry-run

# First-time cutover (stops legacy opencode stack 34 + creates local-ai-stack from .env)
PORTAINER_TOKEN=ptr_... ./update_portainer.py deploy --stop-legacy

# Subsequent updates (triggers immediate git pull + image pull redeploy)
PORTAINER_TOKEN=ptr_... ./update_portainer.py
```

## 💻 Usage

- **Laptop Coding (`opencode attach`):**
  ```bash
  opencode attach http://cortana.evilcouncil.org:4096 \
    --username opencode \
    --password "$OPENCODE_SERVER_PASSWORD"
  ```
- **Agentic Web UI (OpenChamber):** `http://cortana.evilcouncil.org:3000`
- **Hermes Dashboard & Orchestration:** `http://cortana.evilcouncil.org:5101` (delegates coding tasks to `opencode` via the bundled `opencode-orchestrator` skill and `opencode-remote`).
