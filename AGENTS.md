# Agent Instructions — `local_ai_stack`

`local_ai_stack` (`github.com/EvilCouncil/local_ai_stack`) is the unified Portainer GitOps Docker Compose repository for EvilCouncil's self-hosted AI coding and orchestration stack on `cortana.evilcouncil.org` (`10.1.0.37`), and locally serves as the parent workspace directory containing the independent `*-docker` image repositories (which are `.gitignore`d by this root repo).

> **Important:** Each nested subdirectory (`opencode-docker/`, `openchamber-docker/`, `hermes-docker/`) is its own standalone Git repository with its own git history, CI workflows, and local `AGENTS.md`. Run `git -C <subdir>` when working on an image repo, and run `git` at the root when updating the unified `docker-compose.yml` stack.

---

## Target Architecture

```
Laptop CLI / IDE (`opencode attach http://cortana:4096`)
        │
        ▼
┌───────────────────────────────────────┐
│ opencode (`opencode serve` :4096)     │◄─── /srv/opencode:/workspace:z
│ ghcr.io/evilcouncil/opencode-docker   │◄─── /srv/opencode-homedir:/home/opencode:z
└───────▲───────────────────────▲───────┘
        │                       │
        │ HTTP + SSE            │ `opencode-remote` (`opencode run --attach`)
        │ (`OPENCODE_HOST`)     │ (`opencode-orchestrator` skill)
┌───────┴───────────────────┐ ┌─┴─────────────────────────────────────┐
│ openchamber (:3000)       │ │ hermes-agent (:5100 API, :5101 UI)    │
│ openchamber-docker        │ │ hermes-docker                         │
│ shares /srv/opencode      │ │ shares /srv/opencode                   │
└───────────────────────────┘ └───────────────────────────────────────┘
```

1. **Laptop Coding (`opencode`)**: `opencode` runs `opencode serve --hostname 0.0.0.0 --port 4096` protected by HTTP Basic Auth (`OPENCODE_SERVER_PASSWORD`), allowing direct `opencode attach` / `opencode run --attach` connections over the LAN.
2. **Agentic Coding UI (`openchamber`)**: Runs `openchamber serve --foreground` on `:3000` with `OPENCODE_SKIP_START=true`, `OPENCODE_HOST=http://opencode:4096`, and `HOME=/home/opencode`, sharing both `/srv/opencode:/workspace:z` and `/srv/opencode-homedir` (`/home/opencode` and `/home/openchamber`) with `opencode` so all OpenChamber + OpenCode settings, chats, and SSH keys live in one shared home directory.
3. **Orchestrator (`hermes-agent`)**: Extends `nousresearch/hermes-agent` with the OpenCode v2 CLI, `/usr/local/bin/opencode-remote`, and the bundled `opencode-orchestrator` skill so Hermes orchestrates coding sessions on `http://opencode:4096` while sharing the `/srv/opencode:/workspace:z` volume.

---

## Workspace Repository Map

### Active Repositories

| Directory | GitHub Repo | Primary File | Artifact / Runtime | Host → Container Ports | Delivery |
|-----------|-------------|--------------|--------------------|------------------------|----------|
| `./` (root) | `EvilCouncil/local_ai_stack` | `docker-compose.yml` | Unified 3-service stack (`ai-stack-net`) | `4096`, `3000`, `5100`, `5101` | Push `main` → Portainer GitOps (`cortana`, endpoint `7`) |
| `opencode-docker/` | `EvilCouncil/opencode-docker` | `Dockerfile` | `ghcr.io/evilcouncil/opencode-docker` | `4096 → 4096` | `v*` tag → GitHub Actions → GHCR |
| `openchamber-docker/` | `EvilCouncil/openchamber-docker` | `Dockerfile` | `ghcr.io/evilcouncil/openchamber-docker` | `3000 → 3000` | `v*` tag → GitHub Actions → GHCR |
| `hermes-docker/` | `EvilCouncil/hermes-docker` | `Dockerfile` | `ghcr.io/evilcouncil/hermes-docker` | `5100 → 8642`<br>`5101 → 9119` | `v*` tag → GitHub Actions → GHCR |

### Legacy Single-Service Repos (Gitignored Locally, Retained Until Portainer Cutover)

| Directory | GitHub Repo | Notes |
|-----------|-------------|-------|
| `opencode-deploy/` | `EvilCouncil/opencode-deploy` | Legacy single-service OpenCode compose stack (Portainer stack `34`); superseded by `EvilCouncil/local_ai_stack` |
| `hermes-deploy/` | `EvilCouncil/hermes-deploy` | Legacy standalone Hermes compose stack; superseded by `hermes-docker/` + `EvilCouncil/local_ai_stack` |

---

## Common Commands & Release Workflow

### Validate All Tests & Compose File
```bash
# Run version-updater unit tests across all 3 image repos (when cloned locally)
make -C opencode-docker test
make -C openchamber-docker test
make -C hermes-docker test

# Validate unified GitOps compose file at root
OPENCODE_SERVER_PASSWORD=dummy \
OPENCHAMBER_UI_PASSWORD=dummy \
API_SERVER_KEY=dummy1234 \
HERMES_DASHBOARD_BASIC_AUTH_PASSWORD=dummy1234 \
AGENTMEMORY_SECRET=dummy \
OPENCODE_MATRIX_PASSWORD=dummy \
A2A_OPENCODE_PEER_TOKENS="hermes:dummy-token" \
OPEN_WEBUI_SECRET_KEY=dummy \
  docker compose -f docker-compose.yml config --quiet
```

### End-to-End Image Release → Portainer GitOps Rollout
1. **Update & test** in the changed image repo (`opencode-docker/`, `openchamber-docker/`, or `hermes-docker/`):
   ```bash
   make -C <repo> update-versions && make -C <repo> test
   ```
2. **Tag & push** (`v<VERSION>` or `v<VERSION>.<N>` for rebuilds) — **only when `Dockerfile` or baked files changed**:
   ```bash
   git -C <repo> tag vX.Y.Z && git -C <repo> push origin vX.Y.Z
   ```
3. **Verify GHCR publication** before updating root `docker-compose.yml`:
   ```bash
   make -C <repo> check-build TAG=vX.Y.Z
   ```
4. **Roll out via GitOps** in root `local_ai_stack`:
   - Update the `image:` tag in `docker-compose.yml`, validate with `docker compose config --quiet`, commit, and push `main`.
   - Either trigger an immediate Portainer pull/redeploy with `./update_portainer.py` (`PORTAINER_TOKEN=... ./update_portainer.py`, or `./update_portainer.py status` / `--dry-run` / `--stop-legacy`), or wait for Portainer GitOps polling and verify the running container versions on `cortana`.

---

## Cross-Cutting Invariants & Gotchas

- **Respect git boundaries**: Root `local_ai_stack` `.gitignore`s the nested `*-docker/` and `*-deploy/` folders so Portainer only clones the lightweight Compose repo. Manage commits, remotes, and tags per directory.
- **Secrets stay out of git**: `OPENCODE_SERVER_PASSWORD`, `OPENCHAMBER_UI_PASSWORD`, `API_SERVER_KEY`, `HERMES_DASHBOARD_BASIC_AUTH_PASSWORD`, and `HF_TOKEN` (optional) are injected via Portainer stack environment variables.
- **`OPENCODE_SERVER_PASSWORD` is canonical**: OpenCode v2 `opencode serve` reads `OPENCODE_SERVER_PASSWORD` (and `OPENCODE_SERVER_USERNAME`, default `opencode`) for HTTP Basic Auth—including on `/global/health`. `opencode-docker` also accepts `OPENCODE_PASSWORD` and `UI_PASSWORD` as fallbacks, and both `openchamber` and `hermes-agent` consume the same `OPENCODE_SERVER_PASSWORD`.
- **Workspace boundaries & SELinux `:z` labels**:
  - Preserve `:z` on all `/srv/*` bind mounts on `cortana`.
  - `opencode` and `openchamber` run as UID `1000:1000` and share `/srv/opencode:/workspace:z` (plus `/srv/opencode-homedir` for OpenCode config).
  - `hermes-agent` shares `/srv/opencode:/workspace:z` with opencode/openchamber, and keeps its own isolated `/srv/hermes:/opt/data:z` volume.
- **Image-specific invariants**:
  - `opencode-docker`: Keep `node:22-slim` (`pi-coding-agent` requires Node `>= 22.19.0`) and `ARG OPENCODE_VERSION=` (grepped by CI).
  - `openchamber-docker`: Keep `node:24-slim` (`@openchamber/web` requires Node `>= 24.14.0`), `bun`, the `opencode` binary on `PATH` (required by `checkOpenCodeCLI()` even with `OPENCODE_SKIP_START=true`), and `serve --foreground`.
  - `hermes-docker`: Keep `USER root` at the end of `Dockerfile` (required by `s6-overlay` `/init` before `s6-setuidgid hermes`) and keep `/opt/hermes/bin` first on `PATH`.
