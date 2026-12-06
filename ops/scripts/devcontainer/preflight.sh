#!/bin/bash
# =============================================================================
# DevContainer Pre-flight Check
# =============================================================================
# Called BEFORE init_env_files in devcontainer.json initializeCommand.
# Produces NO output on success. On failure, shows a clear error and exits
# before Docker Compose starts — preventing the wall of cryptic errors.
# =============================================================================

fail() {
	local heading="$1"; shift

	# Write a Markdown file into the workspace — VSCode renders it nicely
	SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
	ERR_FILE="$(cd "$SCRIPT_DIR/../.." && pwd)/DEVCONTAINER_ERROR.md"
	{
		echo "# DevContainer cannot start"
		echo ""
		echo "## $heading"
		echo ""
		for line in "$@"; do echo "- $line"; done
		echo ""
		echo "---"
		echo "*Fix the issue above, then run \`Dev Containers: Reopen in Container\` again.*"
		echo "*This file is deleted automatically on successful start.*"
	} > "$ERR_FILE"

	# Open the file as a tab in VSCode (visible, impossible to miss)
	code "$ERR_FILE" 2>/dev/null || true

	exit 1
}

# 1. Docker installed?
command -v docker &>/dev/null || fail \
	"Docker is not installed or not in PATH." \
	"Install Docker: https://docs.docker.com/get-docker/"

# 2. Docker daemon running?
docker info &>/dev/null || fail \
	"Docker daemon is not running or you lack permission." \
	"Start Docker Desktop / the Docker service, or:" \
	"  sudo usermod -aG docker \$USER"

SCRIPT_DIR="${SCRIPT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
OPS_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
COMPOSE_ENV="$OPS_DIR/compose/.env"
[ -f "$COMPOSE_ENV" ] && source "$COMPOSE_ENV"
IMG="${IQ_IMAGE:-iq-dev}:${IQ_IMAGE_TAG:-latest}"

# 3. Build venv? Without the ops CLI no checksum is computed and whatever
#    'latest' happens to name would start unchecked. Creating it is the one
#    manual host step.
VENV_DIR="$(cd "$OPS_DIR/.." && pwd)/.venv"
OPS_BIN="$VENV_DIR/bin/ops"
[ -x "$VENV_DIR/bin/pip" ] || fail \
	"Build venv '.venv' not found." \
	"Create it, then Reopen in Container — preflight installs the ops CLI and builds the image:" \
	"  python3 -m venv .venv"

# 4. ops CLI: install_ops.sh is idempotent, pip a fast no-op when the pins match.
VIRTUAL_ENV="$VENV_DIR" PATH="$VENV_DIR/bin:$PATH" \
	bash "$SCRIPT_DIR/../install_ops.sh" --build >/dev/null 2>&1 || true
[ -x "$OPS_BIN" ] || fail \
	"The ops CLI could not be installed into '.venv'. Run it by hand to see why:" \
	"  source .venv/bin/activate && bash ops/scripts/install_ops.sh --build"

# 5. Dockerfiles rendered? They are generated from ops/build/docker-templates.
if ! ls "$OPS_DIR"/build/docker/Dockerfile.* &>/dev/null; then
	(cd "$OPS_DIR/.." && "$OPS_BIN" dockerfile create) >/dev/null || fail \
		"The Dockerfiles could not be generated (details above)." \
		"  source .venv/bin/activate && ops dockerfile create"
fi

# 6. Mounts for apps that come from a local path. devcontainer.json names the
#    generated compose file, so it has to exist before Compose starts — also
#    when there is no such app.
(cd "$OPS_DIR/.." && "$OPS_BIN" devcontainer-apps) >/dev/null || fail \
	"The compose override for the local apps could not be written." \
	"Check the 'apps:' block in ops/build/stages.yml:" \
	"  source .venv/bin/activate && ops devcontainer-apps"

# 7. Image in sync with the checkout: the dev target's first tag is its content
#    checksum, so this is a no-op unless something image-relevant changed or the
#    image is missing (the first build takes a while). Build or skip, VERSION and
#    latest are then re-pointed at the checksum image. A failed build aborts:
#    starting on the previous 'latest' is what this check exists to prevent.
#
#    Via the stage, not 'ops build -t dev': only the stage knows the apps block,
#    and the apps reach the build as build args derived from it.
(cd "$OPS_DIR/.." && "$OPS_BIN" stage build dev) || fail \
	"Building the dev image failed (details above)." \
	"Fix the build, then Reopen in Container. Manual path:" \
	"  source .venv/bin/activate && ops stage build dev"

# 8. IQ_IMAGE/IQ_IMAGE_TAG (ops/env/.env) name what the build produced?
docker image inspect "$IMG" &>/dev/null || fail \
	"Docker image '${IMG}' not found after 'ops build -t dev'." \
	"Check IQ_IMAGE and IQ_IMAGE_TAG in ops/env/.env."

# 9. Image architecture matches the host? Tags are platform-blind — a stale
#    amd64 image would silently run under emulation on an arm64 machine while
#    the apps volume keeps amd64 node_modules binaries.
IMG_ARCH="$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$IMG")"
case "$(uname -m)" in
arm64 | aarch64) WANT_ARCH="linux/arm64" ;;
*) WANT_ARCH="linux/amd64" ;;
esac
[ "$IMG_ARCH" = "$WANT_ARCH" ] || [ -n "${IQ_IMAGE_PLATFORM:-}" ] || fail \
	"Docker image '${IMG}' is ${IMG_ARCH}, but this machine expects ${WANT_ARCH}." \
	"Rebuild it and reset the volumes (or set IQ_IMAGE_PLATFORM to keep it):" \
	"  ops stage build dev --force" \
	"  docker compose -p ${COMPOSE_PROJECT_NAME:-<project>} down -v"

# All checks passed — clean up any previous error file
rm -f "$OPS_DIR/DEVCONTAINER_ERROR.md"

# Publish the current image's build stamp (Dockerfile.dev bakes it) into the
# checkout, where the in-container start banner reads it through the bind.
# The attached container may still run an OLDER image — a plain 'Reopen'
# neither re-derives VS Code's container nor reconciles compose services —
# and compares its own /etc/image-build-stamp against this to warn about that.
docker run --rm --entrypoint cat "$IMG" /etc/image-build-stamp \
	>"$OPS_DIR/env/.image-build-current" 2>/dev/null || true
