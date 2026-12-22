# Frappe Devcontainerize Template

A `copier`-based template for creating devcontainerized Frappe app projects with Docker build automation.

## Table of Contents

- [Quick Launch: from an idea to a deployed instance](QUICK-LAUNCH.md)
- [Installation](#installation)
- [Features](#features)
- [Architecture](#architecture)
- [Image Cleaner Scripts](#image-cleaner-scripts)
- [Project Structure](#project-structure)
- [Configuration Options](#configuration-options)
- [CLI Commands](#cli-commands)
- [Devcontainer](#devcontainer)
- [Compose Architecture](#compose-architecture)
- [Environment Files](#environment-files)
- [Optional Services (Compose Profiles)](#optional-services-compose-profiles)
- [Keeping Updated](#keeping-updated)
- [Troubleshooting](#troubleshooting)

---

## Installation

> For the whole path as shurtcut: New Project, Build, Deploy to a Node > GoLive
> see **[QUICK-LAUNCH.md](QUICK-LAUNCH.md)**.

### 1. Install copier

```bash
pipx install copier
# or
pip install copier
```

### 2a. Existing App

```bash
# Navigate to your existing app directory
cd ~/apps/my_app_name

# Run copier — it detects the existing app and only adds ops infrastructure
copier copy gh:iq-company/devcontainerize . --trust
```

### 2b. New App from Scratch

```bash
# Create an empty directory and run copier
mkdir my_new_app && cd my_new_app
copier copy gh:iq-company/devcontainerize . --trust
```

A minimal Frappe app scaffold (`__init__.py`, `hooks.py`, `pyproject.toml`, etc.)
is created automatically when no existing app is detected.
On subsequent `copier update` runs, the scaffold step is skipped.

### 3. Build and run

The `ops` CLI can be used standalone (without bench/frappe) or via `bench ops`.

**Standalone (lightweight, no frappe needed):**
```bash
python3 -m venv .venv                     # copier creates it for new apps
source .venv/bin/activate
bash ops/scripts/install_ops.sh --build   # Installs ops CLI + baker-cli (pinned)
ops dockerfile create                     # Generate Dockerfiles from templates
ops build -t dev                          # Build dev image
```

With `feature_devcontainer`, the last three steps are optional: the devcontainer
preflight (`initializeCommand`) installs the ops CLI into `.venv`, renders missing
Dockerfiles and runs `ops build -t dev` on every start. The dev tag is a content
checksum, so this is a no-op unless an image input changed. See [Devcontainer](#devcontainer).

> **Migrating from `env/`:** the host venv is now `.venv/` (the bench venv inside
> the container is still `bench/env`). Recreate it with `python3 -m venv .venv`.

> **Tip:** With [direnv](https://direnv.net) installed, the venv activates
> automatically on `cd`. The install script runs `direnv allow` for you.

**Via bench (when bench is installed):**
```bash
bench ops build                 # Show build plan
bench ops build -t dev          # Build dev image
bench ops build -a -p           # Build and push all to registry
```

When `feature_image_creation` is enabled (default), copier also adds `baker-cli`
to your `pyproject.toml` dev dependencies. If the automatic installation fails:
```bash
pip install -e ".[dev]"
```

---

## Features

| Feature | Description | Default |
|---------|-------------|---------|
| `feature_devcontainer` | VSCode Dev Containers support | `true` |
| `feature_image_creation` | Dockerfile generation | `true` |
| `feature_mkdocs` | MkDocs documentation generation | `true` |
| `feature_desk_scope` | Desk shows only the app's module (v16, via a generated `Module Profile`) | `false` |

### Core Features

- **Reproducible Dev Environment**: Consistent environment for all developers using VSCode Dev Containers
- **Multi-Stage Docker Builds**: Optimized for speed and size with 4 stages (base, builder, dev, release)
- **Database Flexibility**: Support for PostgreSQL, MariaDB, and SQLite (SQLite requires Frappe `version-16`)
- **Build Automation**: `baker-cli` for Docker builds with checksummed tags and smart caching
- **CLI Management**: `bench ops` for template updates, version management, and releases
- **MkDocs Integration**: scaffolded `<app>/mkdocs/` project; `bench mkdocs-serve` (hot reload on http://localhost:8020, forwarded by the devcontainer) and `bench mkdocs-build` (static site in `<app>/mkdocs/dist/`). `mkdocs-material` is installed into the bench env on first use
- **Desk Rail (v16)**: new apps ship a `Dock` (`<app>/dock/<app>/<app>.json`) whose entry opens the module's sidebar; without one the app is listed under "All apps" but has no rail in the desk
- **Desk Scope** (`feature_desk_scope`): `<app>/setup/desk_scope.py` blocks every module outside the `desk_module_whitelist` hook for users without an exempt role (System Manager, plus the `desk_scope_exempt_roles` hook). Navigation reach only, permissions stay with DocPerms. Removing the whitelist undoes it on the next migrate. The hooks are written into `hooks.py` for new apps only; for existing apps the copier run prints the lines to add

---

## Architecture

```
Docker Build Pipeline
=====================

┌─────────────┐
│ Dockerfile. │
│    base     │──────┐
└─────────────┘      │
      │              │
      ▼              │
┌─────────────┐      │
│ Dockerfile. │      │
│   builder   │      │
└─────────────┘      │
      │              │
      ▼              │
┌─────────────┐      │
│ Dockerfile. │◄─────┘
│     dev     │
└─────────────┘
      │
      ▼
┌─────────────┐
│ Dockerfile. │
│   release   │
└─────────────┘
```

### Stage Description

| Stage | Purpose | Base Image | Size |
|-------|---------|------------|------|
| **base** | Runtime dependencies (Python, Node, wkhtmltopdf, configs) | `python:3.12-slim-bookworm` | ~500MB |
| **builder** | Compilation tools (gcc, make, cmake, psql) for building pg client with less deps | `base` | ~1.5GB |
| **dev** | Full development environment with Frappe bench | `base` + `builder` | ~2GB |
| **release** | Production-ready, cleaned image | `base` | ~800MB |
| **release-alpine** | TODO: Minimal worker image (experimental) | `python:3.12-alpine` | ~300MB |

---

## Image Cleaner Scripts

Each build target (dev, release) has a **main cleaner** and an optional **custom cleaner**:

```
ops/build/resources/
├── dev-cleaner.sh              # Template-managed (updated by copier)
├── dev-cleaner-custom.sh       # Project-specific (NOT updated by copier)
├── release-cleaner.sh          # Template-managed (updated by copier)
└── release-cleaner-custom.sh   # Project-specific (NOT updated by copier)
```

### Modes

Both cleaners support the same modes, called at different points during the Docker build:

| Mode | When | Runs as | Purpose |
|------|------|---------|---------|
| `app` | Same layer as installation | App user (dev) / root (release) | Remove node_modules, venv packages, caches |
| `system` | Same layer as installation | root | Remove system-level Python packages |

### dev-cleaner.sh

Called in `Dockerfile.dev` within the same `RUN` layer as `setup_bench_apps.py`:

```dockerfile
# As app user:
bash /home/${IMAGE_USER}/dev-cleaner.sh app
# As root:
bash /home/${IMAGE_USER}/dev-cleaner.sh system
```

- **`app` mode**: Removes build caches (yarn, uv, pip, huggingface, /tmp)
- **`system` mode**: Removes system-level Python packages that were only needed for `bench init` (frappe-bench, GitPython, honcho, etc.)

### release-cleaner.sh

Called in two stages of `Dockerfile.release`:

1. **Cleaner stage** (FROM dev): Via `ops_release_cleanup` hook → `release-cleaner.sh` (default mode = `app`)
2. **Final stage** (FROM base): Explicitly via `release-cleaner.sh system`

- **`app` mode**: Removes .pyc files, frappe build tools (esbuild, cypress), build-only node_modules (@babel, typescript, sass, less), runs `yarn autoclean`, removes .git directories, removes build-only scripts from home
- **`system` mode**: Patches `import git` in bench modules, removes GitPython/setuptools/pip from venv, cleans system Python

### Custom Cleaners

The custom cleaners are scaffolded on initial project creation and **never overwritten** by `copier update`. Add your project-specific cleanups here:

```bash
# dev-cleaner-custom.sh — example:
cleanup_app_custom() {
    "${BENCH_PATH}/env/bin/pip" uninstall -y jedi parso 2>/dev/null || true
    rm -rf "${BENCH_PATH}/apps/frappe/cypress"
}

# release-cleaner-custom.sh — example:
cleanup_app_custom() {
    rm -rf "${BENCH_PATH}/apps/myapp/.devcontainer"
    rm -rf "${BENCH_PATH}/apps/frappe/node_modules/@sentry"
    $VENV_PIP uninstall -y jedi parso IPython 2>/dev/null || true
}
```

The main cleaner automatically calls the custom cleaner if it exists:

```
dev-cleaner.sh app → cleanup_app() → run_custom() → dev-cleaner-custom.sh app
```

> **Note**: For build hook details (frappe-patches.sh, app-patches.sh, etc.), see [BUILD_HOOKS.md](ops/build/BUILD_HOOKS.md).

---

## Project Structure

```
app/
├── .devcontainer/                 # VSCode devcontainer config
│   ├── devcontainer.json
│   ├── compose.dev.override.yml
│   └── honcho/
│       ├── Procfile
│       ├── Procfile_skip_web
│       └── Procfile_skip_worker
├── ops/
│   ├── build/                     # Image creation
│   │   ├── docker/                # Dockerfiles
│   │   │   ├── Dockerfile.base
│   │   │   ├── Dockerfile.builder
│   │   │   ├── Dockerfile.dev
│   │   │   └── Dockerfile.release
│   │   ├── resources/             # Files copied into images
│   │   │   ├── release-cleaner.sh         # Release image cleaner (app/system modes)
│   │   │   ├── release-cleaner-custom.sh  # Project-specific release cleanups
│   │   │   ├── dev-cleaner.sh             # Dev image cleaner (app/system modes)
│   │   │   ├── dev-cleaner-custom.sh      # Project-specific dev cleanups
│   │   │   ├── setup_bench_apps.py
│   │   │   └── gunicorn/
│   │   ├── build-settings.yml     # baker-cli config
│   │   ├── stages.yml             # Stage configuration (dev, staging, prod)
│   │   ├── .copier-answers.yml    # Copier answers
│   │   └── VERSION                # Semantic version
│   ├── compose/                   # Docker Compose files
│   │   ├── compose.base.yml
│   │   ├── compose.postgres.yml
│   │   ├── compose.mariadb.yml
│   │   └── compose.release.yml
│   ├── env/                       # Generated .env files (gitignored)
│   │   ├── .env                   # ⚠️ Shared defaults
│   │   ├── .env.dev               # ⚠️ Dev stage (for vscode devcontainer setup)
│   │   ├── .env.staging           # ⚠️ Staging stage
│   │   └── .env.prod              # ⚠️ Prod stage
│   ├── env-templates/             # Environment templates
│   │   ├── env.shared.template    # → .env (shared defaults)
│   │   ├── env.template           # → .env.STAGE (stage-specific)
│   │   ├── env.dev.addon.template # → appended to .env.dev only
│   │   └── env.*.addon.template   # DBMS-specific additions
│   ├── scripts/
│   │   ├── common/                # Shared utilities
│   │   │   └── load_env.sh        # Load .env + .env.STAGE cascade
│   │   ├── devcontainer/          # Host-side devcontainer scripts
│   │   │   ├── init_env_files
│   │   │   ├── init_env_files.ps1
│   │   │   └── create_app.sh
│   │   ├── runtime/               # Container runtime scripts
│   │   │   ├── init_site.sh
│   │   │   ├── check_and_setup_pth_files.sh
│   │   │   ├── check_iq_keybindings.py
│   │   │   ├── install_iq_keybindings.py
│   │   │   └── info_bench_start.sh
│   │   └── release/               # Host-side release scripts
│   │       ├── run_release_helper.sh
│   │       ├── stop_release_helper.sh
│   │       └── clean_release_helper.sh
│   ├── ops.py                     # Standalone ops CLI (no frappe needed)
│   ├── ops_update.py              # Update orchestrator (standalone)
│   └── install_ops.sh             # Install ops CLI into venv
│   └── copier/                    # Copier tasks (not copied to target)
│       ├── patch_commands_init_py.py
│       ├── patch_pyproject_toml.py
│       └── update_feature_skips.py
└── {{ app_name }}/
    └── commands/
        ├── __init__.py
        ├── dist_commands.py       # Distribution commands
        └── ops_commands.py        # bench ops wrapper + frappe commands
```

---

## Configuration Options

### copier.yaml Variables

| Variable | Type | Default | Description |
|----------|------|---------|-------------|
| `app_name` | string | (from directory) | Your Frappe app name |
| `project_name` | string | "My Awesome App" | Human-readable project name |
| `project_slug` | string | `app_name` | URL/docker-safe name |
| `image_prefix` | string | `project_slug` | Docker image prefix |
| `default_dbms` | choice | `postgres` | Database: postgres, mariadb, sqlite |
| `frappe_branch` | string | `version-15` | Frappe branch name (version pinning via pyproject.toml). `version-16` builds with Python 3.14 / Node 24 |
| `image_user` | string | `frappe` | Docker container user |
| `image_group` | string | `frappe` | Docker container group |
| `site_name` | string | `app_name.local` | Development site domain |
| `dev_web_port` | int | `8000` | Devcontainer port of `bench serve` (forwarded, Procfile, debug config) |
| `dev_socketio_port` | int | `dev_web_port + 1000` | Devcontainer SocketIO port (`SOCKETIO_PORT` in `.env.dev`, `socketio_port` in common_site_config) |
| `dev_docs_port` | int | `8020` | Devcontainer port of `bench mkdocs-serve` |

The dev ports only matter for the devcontainer, so several projects can run side by side
(e.g. `8005`/`9005`). Production stages keep the container-internal ports 8000/9000
behind Caddy and are published via `FRONTEND_PORT`.

### Frappe version-16

- Images use Python 3.14 and Node 24; the alpine variant therefore needs
  `alpine_version` >= 3.23 (validated by copier).
- SQLite (`default_dbms: sqlite`) is only available from `version-16` on (validated).
  The database file lives in the site directory (`sites/<site>/db/`).
- Some Frappe dependencies cannot be built in every image. copier pre-fills
  `[tool.ops.overrides.frappe-pip-removals]` in `pyproject.toml` accordingly
  (all imported lazily by Frappe, so only the named feature is missing):

| Package | Removed when | Missing feature |
|---------|--------------|-----------------|
| `mysqlclient` | DBMS is not mariadb | none (MariaDB driver; the env files set `FRAPPE_PRELOAD_DATABASE_DRIVERS` to the DBMS, otherwise frappe preloads it on startup) |
| `onnxruntime`, `rapidocr`, `sqlite-vec` | alpine | Flow Knowledge (vector store, image OCR) |
| `plutoprint` | alpine | PlutoPrint PDF renderer (WeasyPrint is used instead) |
| `duckdb` | alpine | DuckDB Sync doctype |

Use the debian variant if you need these features.

---

## CLI Commands

### ops / bench ops

The `ops` CLI provides commands for template updates, builds, stages, and maintenance.
It works standalone (without bench/frappe) or via `bench ops` (which adds frappe-dependent commands).

**Standalone commands** (work without bench/frappe, via `ops` or `bench ops`):
```bash
# Setup
bash ops/scripts/install_ops.sh          # Install ops CLI into venv
bash ops/scripts/install_ops.sh --build  # ...including baker-cli for builds

# Template Update
ops update                      # Update from template
ops update -d/--dry             # Preview changes (dry run)

# Version Management
ops version                     # Show current version
ops version -b/--bump           # Bump bugfix version (default)

# Build (wrapper for baker-cli)
ops build                       # Show build plan (default)
ops build -t dev                # Build specific target
ops build -a                    # Build all targets
ops build -a -p                 # Build and push to registry

# Stage Management
ops stage ls                    # List all defined stages
ops stage show <name>           # Show stage configuration
ops stage run <name>            # Start environment for stage
ops stage run <name> --update   # Controlled update with rollback
ops stage run <name> --update --sites all  # Update every site in the sites volume
ops stage stop <name>           # Stop environment for stage
ops stage clean <name>          # Clean up stage containers
ops stage build <name>          # Build images for stage
ops stage env <name>            # Generate .env file for stage
ops stage add <name>            # Add a new stage
ops stage rm <name>             # Remove a stage

# Dockerfile Management
ops dockerfile                  # Show Dockerfile status
ops dockerfile create           # Create from templates
ops dockerfile update           # Regenerate existing

# Security
ops trivy <name>                # Scan stage image for CVEs
```

**Bench-only commands** (require frappe, via `bench ops`):
```bash
bench ops run-tests             # Run all whitelisted tests (in ops_hooks.py)
bench ops run-tests -s Auth     # Run tests for specific section
```

<details>
<summary>Internal commands (for build scripts)</summary>

```bash
# Called by Dockerfile during release build - not for manual use
bench ops release-dist          # Run cleanup tasks (ops_release_cleanup hooks)
bench ops release-dist -s prod  # Filter by stage
```
</details>

### Build Hooks & Cleanup

For customizing the Docker build process (removing optional packages, cleaning up files), see **[`ops/build/BUILD_HOOKS.md`](ops/build/BUILD_HOOKS.md)**.

Key concepts:
- **`{app_name}-patches.sh`**: Remove optional packages from `pyproject.toml` BEFORE pip install
- **`ops_release_cleanup` hooks**: Clean up files in release images
- **`context: only_during_build`**: Run hooks only during Docker build, not manually

### Stage Configuration

Stages define runtime environments and their relationship to Docker build targets.

#### Build Targets vs Runtime Stages

```
┌─────────────────────────────────────────────────────────────────────────────────────┐
│ BUILD TARGETS (baker-cli)           │ RUNTIME STAGES                                │
├─────────────────────────────────────┼──────────────────────────────────-────────────┤
│ base       → Image base for all     │                                               │
│ builder    → Compilation tools      │                                               │
│ dev        → Development image      │ dev      → Local development in devcontainers │
│ release    → Production image       │ staging  → Staging environment                │
│ release-alpine → Minimal image      │ prod     → Production                         │
└─────────────────────────────────────┴───────────────────────────────────────────────┘
```

- **Build targets** define *how* images are built (Dockerfiles, layers)
- **Runtime stages** define *what* goes into images (apps, refs) and *where* they run

#### Stage Definition

Stages are defined in `ops/build/stages.yml`:

```yaml
# Base apps - built into standard dev image (order matters)
apps:
  - name: frappe
    source: https://github.com/frappe/frappe
    ref: version-15           # branch, tag, or commit

  - name: my_app
    source: local
    ref: HEAD

stages:
  # Development stage - uses dev target
  dev:
    target: dev               # baker-cli target to use
    env_file: .env.dev        # Stage-specific env (loads after shared .env)
    profiles: [db, redis]
    # image: ghcr.io/org/repo/my_app-dev:latest  # Optional: pull from registry

  # Staging uses same apps as dev → can use standard release image
  staging:
    target: release
    env_file: .env.staging
    profiles: []              # External DB/Redis
    # image: ghcr.io/org/repo/my_app-release:latest  # Pull pre-built image

  # Prod pins specific versions → needs separate image build
  prod:
    extends: staging
    env_file: .env.prod
    image_suffix: -prod       # REQUIRED because of app override: creates my_app-release-prod
    apps:                     # Override app refs
      - name: frappe
        ref: v15.47.0
      - name: my_app
        ref: v1.0.0
```

#### When `image_suffix` is Required

If a stage customizes `apps` (different refs or ignored apps), it needs a **separate image**:

| Scenario | `image_suffix` |
|----------|----------------|
| Same apps as base, same target | Not needed |
| Same apps, different target | Not needed (target determines image) |
| Custom app refs | **Required** |
| Ignored apps | **Required** |

The CLI validates this and shows warnings:
```bash
bench ops stage ls -v    # Shows validation warnings
bench ops stage show prod  # Shows image name and validation
```

#### How Apps Get Into Images

When you run `bench ops stage build <stage>`, the CLI:

1. **Reads the stage's app definitions** from `stages.yml`
2. **Sets environment variables** that the Dockerfile picks up:
   - `FRAPPE_REF` - Git reference for Frappe (branch, tag, or commit)
   - `CUSTOM_APPS` - Comma-separated list of additional apps
   - `PRODUCTION_BUILD` - `true` for release targets (yarn and pips will only install production requirements), `false` otherwise
3. **Calls baker-cli** which runs `docker buildx bake`
4. **Dockerfile.dev** calls `setup_bench_apps.py` with these values

```
┌──────────────────────────────────────────────────────────────────────────────┐
│ stages.yml                                                                   │
│   apps:                                                                      │
│     - name: frappe, ref: v15.47.0                                            │
│     - name: my_app, source: local            # Main app (copied via COPY)    │
│     - name: erpnext, source: https://..., ref: v15                           │
│     - name: other_local, source: local       # Additional local app          │
└──────────────────────────────────────────────────────────────────────────────┘
                                       │
                                       ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│ bench ops stage build prod                                                   │
│   → FRAPPE_REF=v15.47.0                                                      │
│   → CUSTOM_APPS=https://github.com/frappe/erpnext#v15,/opt/apps/other_local  │
│   → PRODUCTION_BUILD=true                                                    │
└──────────────────────────────────────────────────────────────────────────────┘
                                       │
                                       ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│ Dockerfile.dev                                                               │
│   ARG FRAPPE_REF, CUSTOM_APPS, PRODUCTION_BUILD                              │
│   COPY . /opt/apps/my_app                    # Main app copied here          │
│   RUN setup_bench_apps.py --frappe-ref ... --custom-apps ... [--production]  │
└──────────────────────────────────────────────────────────────────────────────┘
```

**Note:** The main app (`my_app`) is copied into the image via `COPY` in the Dockerfile.
Additional apps are passed via `CUSTOM_APPS`:
- Remote: `https://github.com/org/app#ref`
- Local: `/opt/apps/app_name` (must be available in build context)

The `setup_bench_apps.py` script:
- Clones Frappe at the specified ref
- Installs the main app from `/opt/apps/{{ app_name }}`
- Clones/installs all custom apps (remote or local paths)
- Builds frontend assets (with `--production` for release targets)

### baker-cli (Direct)

The `ops build` command wraps `baker-cli` for convenience. For direct access:

```bash
baker plan                      # Show full build plan
baker build --targets dev       # Build specific targets
baker build --force             # Force rebuild
baker rm --targets dev          # Remove local images
```

---

## Devcontainer

### Prerequisites

- Docker with docker-compose
- VSCode with Dev Containers extension

### Getting Started

1. Create the host venv once: `python3 -m venv .venv` (copier does this for new apps)
2. Open the project folder in VSCode
3. Press `Ctrl+Shift+P` and select "Dev Containers: Reopen in Container"
4. Wait for the image build (first start only) and the container start

### Preflight (initializeCommand)

`ops/scripts/devcontainer/preflight.sh` runs on the host before Compose starts.
On failure it writes `DEVCONTAINER_ERROR.md` and opens it, instead of letting
Compose fail with cryptic errors. It checks or does, in order:

1. Docker installed and daemon reachable
2. `.venv` exists; installs/updates the ops CLI with the pinned baker-cli
3. Renders `ops/build/docker/Dockerfile.*` if missing
4. `ops build -t dev` — builds only if the checksum tag is missing
5. The image named by `IQ_IMAGE:IQ_IMAGE_TAG` exists and matches the host architecture
6. Publishes the image build stamp to `ops/env/.image-build-current`

The start banner compares that stamp with the container's own
`/etc/image-build-stamp` and warns when the attached container still runs an
outdated image (a plain *Reopen* does not recreate it — use *Rebuild Container*).

On Apple Silicon, `ops` builds native `linux/arm64` images
(`IQ_IMAGE_PLATFORM`, default `linux/amd64`).

### App Checkout Bind

The project checkout is bind-mounted to `bench/apps/<app_name>` in the `app` and
`init` containers, so edits on the host are live. `bin/devc` runs a command in the
running `app` container, translating the current directory:

```bash
bin/devc bench migrate
bin/devc bench ops run-tests
```

### Procfile Variants

| File | Description |
|------|-------------|
| `Procfile` | Full stack (web, worker, watch, schedule) |
| `Procfile_skip_web` | Without web server (for debugging) |
| `Procfile_skip_worker` | Without background workers |

---

## Compose Architecture

### Entry Point: compose.base.yml

All compose configurations use `compose.base.yml` as the universal entry point:

```yaml
include:
  - compose.${DBMS}.yml           # DB service (profile: db) + its admin UI (profile: webdb)
  - compose.init.${INIT_MODE}.yml # Init service (migrate | wait)
  - compose.stack.yml             # Production services (profile: stack)
  - compose.with-*.yml            # Optional stacks (see ops stack)
```

### Profile-Based Service Control

Services are controlled via **profiles**, not by selecting different compose files:

| Profile | Services | Description |
|---------|----------|-------------|
| `db` | Database (postgres/mariadb; no-op for sqlite) | When DB runs in container |
| `redis` | Redis cache and queue | When Redis runs in container |
| `stack` | init, backend, frontend, workers, scheduler | Full production stack |
| `webdb` | Database admin UI: pgAdmin / Adminer / sqlite-web (read-only) | Optional stack, `ops stack start <stage> webdb` |

### DevContainer vs Release Stages

```
┌─────────────────────────────────────────────────────────────────────────────┐
│ DevContainer                    │ Release Stages (local, staging, prod)    │
├─────────────────────────────────┼───────────────────────────────────────────┤
│ profiles: [db, redis]           │ profiles: [db, redis, stack]              │
│ compose.base.yml                │ compose.base.yml                          │
│   + compose.dev.override.yml    │   (stack profile activates init + stack)  │
│                                 │                                           │
│ • init from override (bind      │ • init from compose.init.{dbms}.yml       │
│   mounts for live editing)      │   (apps baked into image)                 │
│ • app service: sleep infinity   │ • backend, frontend, workers, scheduler   │
│ • Procfile handles services     │   all from compose.stack.yml              │
└─────────────────────────────────┴───────────────────────────────────────────┘
```

**Why DevContainer needs a separate init:**
- Apps mounted as **bind mounts** (for live code editing)
- `VSCODE_SETTINGS_PATH` mount for keybindings
- `DEV_CONTAINER=1` environment variable

**Why Release stages use compose.init.{dbms}.yml:**
- Apps **baked into the image** (no bind mounts)
- Same init script, different volumes

### Stage Profile Configuration

Stages define which profiles to activate:

```yaml
# ops/build/stages.yml
stages:
  dev:
    target: dev
    profiles: [db, redis]         # No stack - DevContainer uses Procfile

  local:
    target: release
    profiles: [db, redis, stack]  # Full stack in containers

  staging:
    target: release
    profiles: [stack]             # Only stack, external DB/Redis
```

### Compose File Overview

```
ops/compose/
├── compose.base.yml              # Entry point (includes all below)
├── compose.postgres.yml          # PostgreSQL (profile: db) + pgAdmin (profile: webdb)
├── compose.mariadb.yml           # MariaDB (profile: db) + Adminer (profile: webdb)
├── compose.sqlite.yml            # no-op db + sqlite-web (profile: webdb)
├── compose.init.migrate.yml      # Init: wait for services, create site or migrate
├── compose.init.wait.yml         # Init: wait for services only
├── compose.stack.yml             # Production services (profile: stack)
└── compose.with-*.yml            # Optional services (custom profiles)

.devcontainer/
└── compose.dev.override.yml      # DevContainer-specific (init + app)
```

---

## Environment Files

Environment configuration uses a **shared + stage** pattern:

```
Load Order: .env (shared) → .env.STAGE (overrides)
```

### File Structure

```
ops/env/
├── .env          # Shared defaults (all stages)
├── .env.dev      # Dev stage overrides
├── .env.staging  # Staging stage overrides
└── .env.prod     # Prod stage overrides
```

### Shared vs Stage-Specific

| In `.env` (shared) | In `.env.STAGE` (stage-specific) |
|--------------------|----------------------------------|
| `IQ_SITE_NAME`, `IQ_BRAND_NAME` | `COMPOSE_PROJECT_NAME` (unique per stage) |
| `REDIS_*`, `SOCKETIO_PORT` | `DBMS`, `DB_HOST`, `DB_PORT` |
| `FRONTEND_PORT`, `WEBDB_PORT` (defaults) | `DB_*` credentials |
| `COMPOSE_PROFILES` (defaults) | `IQ_ADMIN_PW` |
| | `OPENID_*` settings |
| | `HOST_UID`, `HOST_GID` (dev only) |
| | `IQ_IMAGE`, `IQ_IMAGE_TAG` (optional override) |

Stage-specific files can **override** any shared value:
```bash
# .env (shared)
COMPOSE_PROFILES=

# .env.dev (override for dev stage)
COMPOSE_PROFILES=ocr,monitoring
```

### Docker Image Resolution

The Docker image used for `bench ops stage run` follows this priority:

```
1. .env.{stage}     ← IQ_IMAGE=... (highest priority)
2. .env             ← IQ_IMAGE=... (shared)
3. stages.yml       ← target: or image: (fallback)
4. Docker Compose   ← ${IQ_IMAGE:-iq-release} (last fallback)
```

**How it works:**

| Scenario | Image Source |
|----------|--------------|
| `IQ_IMAGE=my-test` in `.env.local` | `my-test` (from .env) |
| No `IQ_IMAGE` in .env, `target: release` in stages.yml | `iq-release` (from stages.yml) |
| No `IQ_IMAGE` in .env, `image: ghcr.io/org/app:v1` in stages.yml | `ghcr.io/org/app:v1` (from stages.yml) |
| `IQ_IMAGE=local-build` in .env, `image: ghcr.io/...` in stages.yml | `local-build` (.env wins) |

**Note:** The `.env.dev` file sets `IQ_IMAGE=iq-dev` for the DevContainer. Other stages typically don't need to set it explicitly - the fallback to `stages.yml` handles it.

The tag follows the same priority. If `IQ_IMAGE_TAG` is not set, the content of `ops/build/VERSION` is used as tag tag.
This is applied to the image along with `latest`.
Naming the version keeps a deploy reproducible and makes the running version visible on the node.

### Templates (committed to Git)

| File | Generates | Purpose |
|------|-----------|---------|
| `ops/env-templates/env.shared.template` | `.env` | Shared defaults |
| `ops/env-templates/env.template` | `.env.STAGE` | Stage-specific config |
| `ops/env-templates/env.dev.addon.template` | (appended to `.env.dev`) | Dev-only vars |
| `ops/env-templates/env.*.addon.template` | (appended) | DBMS-specific additions |

### Initialization

```bash
# Create env files for a stage
bench ops stage env staging    # Creates .env + .env.staging
```

### Loading Environment in Scripts

Use the helper script to load both files:

```bash
# In shell scripts
source ./ops/scripts/common/load_env.sh           # Loads .env + .env.dev
source ./ops/scripts/common/load_env.sh staging   # Loads .env + .env.staging

# Variables are then directly available
echo $COMPOSE_PROJECT_NAME
echo $DBMS
```

### Key Variables

| Variable | Location | Description |
|----------|----------|-------------|
| `IQ_IMAGE` | stage (optional) | Docker image name. Falls back to `stages.yml` |
| `IQ_IMAGE_TAG` | stage (optional) | Docker image tag. Falls back to `ops/build/VERSION` |
| `IQ_SITE_NAME` | shared | Frappe site name; empty in a stage file: the init service creates no site |
| `IQ_UPDATE_SITES` | stage (optional) | Sites an update migrates, backs up etc.: empty = `IQ_SITE_NAME`, `all`, or `a,b`. Override: `--sites` |
| `DBMS` | stage | Database type (postgres, mariadb, sqlite) |
| `DB_HOST` | stage | Database host |
| `DB_PORT` | stage | Database port |
| `DB_ROOT_PASSWORD` | stage | Database root password |
| `DB_SUPER_USER` | stage | Super user for DDL operations |
| `COMPOSE_PROJECT_NAME` | stage | Unique per stage |
| `FRONTEND_PORT` | shared (override in stage) | Port for web access |
| `COMPOSE_PROFILES` | shared (override in stage) | Active profiles |

---

## Optional Services (Compose Profiles)

Docker Compose profiles allow services to be conditionally started.

### How It Works

1. **Define a service with a profile** in a compose file:
   ```yaml
   # ops/compose/compose.with-ocr-ext.yml
   services:
     ocr-rt:
       profiles: [ocr]  # Only starts when 'ocr' profile is active
       build: ../build/resources/ocr-extensions
   ```

2. **Include the file** in `compose.base.yml`:
   ```yaml
   include:
     - ./compose.with-ocr-ext.yml
     - ./compose.${DBMS:-postgres}.yml
   ```

3. **Activate the profile** via environment:
   ```bash
   # In .env or .env.STAGE
   COMPOSE_PROFILES=ocr

   # Multiple profiles
   COMPOSE_PROFILES=ocr,monitoring,debug
   ```

### Per-Stage Profiles

Different stages can have different profiles:

```bash
# .env (shared) - no profiles by default
COMPOSE_PROFILES=

# .env.dev - dev gets OCR and monitoring
COMPOSE_PROFILES=ocr,monitoring

# .env.prod - prod only gets monitoring
COMPOSE_PROFILES=monitoring
```

### Creating Optional Services

See `ops/compose/compose.with-optional-service.example.yml` for a template:

```yaml
services:
  my-service:
    profiles: [myprofile]
    image: alpine:latest
    # build: ../build/resources/my_service/
```

### Starting with Profiles

```bash
# Via bench ops (reads COMPOSE_PROFILES from .env)
bench ops stage run dev

# Via docker compose directly
docker compose --profile ocr up
```

### Optional Stacks (`ops stack`)

A profile switched on in `COMPOSE_PROFILES` starts with every stage start. For
services you only want now and then, register them as an **optional stack** in
`ops/build/optional-stacks.yml` and manage them per stage — the core stage is
never touched:

```bash
ops stack list                          # registered stacks
ops stack show webdb                    # one definition
ops stack start dev webdb [--build]     # up -d the entry service (+ depends_on)
ops stack stop dev webdb                # stop, keep containers and data
ops stack clean dev webdb --volumes -y  # remove containers and the stack's volumes
bench ops stack configure dev <stack>   # inside the container: app integration hook
```

A registry entry names the profile, the entry service, all services (the only
ones `stop`/`clean` touch), the named volumes `clean --volumes` may delete (never
shared ones like `sites`), secret files, and optional `prepare` (host, before
start) and `configure` (bench) hooks. Hook arguments may use `{site}`, `{stage}`
and any variable of the stage's env files, e.g. `{WEBDB_PORT}`. The template ships
the `webdb` stack plus a commented `sample` entry matching
`compose.with-optional-service.example.yml`. The file is not overwritten by
`copier update`.

---

## Keeping Updated

### Template Source Storage

After running `copier copy`, the template source is automatically moved to `ops/build/.copier-answers.yml`:

```yaml
# Auto-generated - DO NOT EDIT MANUALLY
_src_path: gh:iq-company/devcontainerize  # or local path or own fork
_commit: abc123...
app_name: my_app
feature_image_creation: true
# ... all other settings
```

This keeps the root directory clean. The `bench ops template update` command automatically uses this location.

### Update Commands

```bash
# Preview changes (dry-run)
bench ops update --dry

# Apply updates
bench ops update

# Force update (overwrite local changes)
bench ops update --force
```

**Note**: Always use `bench ops update` instead of calling `copier update` directly. The CLI handles:
- Locating the answers file in `ops/build/`
- Automatically adding `--trust`
- Moving the updated answers file back to `ops/build/`

### Automatic Post-Update Tasks

When `feature_image_creation` is enabled, copier automatically:
1. **Patches `pyproject.toml`**: Adds `baker-cli` to dev dependencies
2. **Installs dependencies**: Runs `pip install -e ".[dev]"`

### Files That Won't Be Overwritten

- `{{ app_name }}/commands/__init__.py` - Your custom commands
- `ops/env/.env.template` - Your environment configuration
- `pyproject.toml` - Your project configuration (only patched, never replaced)

---

## Troubleshooting

### Docker Build Issues

**Problem**: Build fails with permission errors
```bash
# Fix: Ensure Docker socket permissions
sudo usermod -aG docker $USER
newgrp docker
```


### Common Commands

```bash
# Inside devcontainer
bench --site SITE migrate      # Run migrations

# Outside container
bench ops build plan           # Show build plan
bench ops build images         # Build images
```

---

## License

MIT License - See LICENSE file for details.
