"""
Modular Update System for Stage Deployments.

This module provides a step-based update orchestration with hooks for customization.
Each step can be run individually via --only-<step> CLI flags.

Hook system:
    - Hooks are defined in hooks.py as ops_update_hooks = {
          "pre_migrate": [{"id": "backup", "order": 10, "function": "module.path.func"}],
          "post_migrate": [...]
      }
    - Hooks with same ID are deduplicated (later definition wins)
    - Hooks are sorted by order, then executed in sequence
"""

import importlib
import json
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import click

try:
    import frappe
    _HAS_FRAPPE = True
except ImportError:
    _HAS_FRAPPE = False
    frappe = None


def _short_id(image_id: str) -> str:
    """'sha256:69fc7d38a772...' and '69fc7d38a772' as the same 12 characters."""
    return image_id.split(":", 1)[-1][:12]


# =============================================================================
# Data Classes
# =============================================================================

@dataclass
class UpdateContext:
    """Shared context for update steps."""
    stage_name: str
    compose_dir: Path
    env_dir: Path
    app_root: Path

    # Runtime state
    env: dict = field(default_factory=dict)
    base_cmd: list = field(default_factory=list)

    # Where docker runs. A LocalRunner behaves exactly like the plain
    # subprocess calls this module used before; a RemoteRunner sends the same
    # commands to a deploy node over SSH. Every step goes through ctx.run(),
    # so no step needs to know which one it got.
    runner: object = None

    # Image management
    image_name: str = ""
    rollback_tag: str = ""
    tagged_images: dict = field(default_factory=dict)
    has_registry: bool = False
    was_running: bool = False
    # Deploy nodes keep the previous images so a later 'ops deploy --rollback'
    # still has something to go back to. Locally a rebuild is one command away,
    # so there the images are dropped after a successful update as before.
    keep_rollback_images: bool = False
    # With keep_rollback_images: how many versions before the rollback image
    # stay on the node as well (stages.yml: deploy.keep_old_versions).
    keep_old_versions: int = 0

    # Env files
    shared_env_file: Path = None
    stage_env_file: Path = None
    env_file_name: str = ".env.dev"

    # Rollback state: profiles/env from the PREVIOUS running stack.
    # If the update fails, rollback uses these instead of the (possibly changed) current env.
    rollback_profiles: list = field(default_factory=list)

    # Error tracking
    errors: list = field(default_factory=list)

    # Env files already read, so a remote lookup costs one round trip per file
    # instead of one per key.
    _env_file_cache: dict = field(default_factory=dict)
    _update_sites: Optional[list] = None

    def add_error(self, step: str, message: str):
        """Add an error to the context."""
        self.errors.append({"step": step, "message": message, "time": datetime.now().isoformat()})

    def run(self, cmd, capture=False, env=None, cwd=None):
        """Run a command where this stage's docker lives."""
        return self.runner.run(
            cmd,
            capture=capture,
            env=self.env if env is None else env,
            cwd=self.compose_dir if cwd is None else cwd,
        )

    def env_value(self, key: str) -> str:
        """Look up a setting like Compose does: process env, then stage env file, then shared.

        A key the stage file sets to an empty value stays empty, as in the
        container: "IQ_SITE_NAME=" there switches the shared default off.
        """
        if self.env.get(key):
            return self.env[key]
        for path in (self.stage_env_file, self.shared_env_file):
            if not path:
                continue
            if path not in self._env_file_cache:
                self._env_file_cache[path] = _parse_env(self.runner.read_file(path))
            if key in self._env_file_cache[path]:
                return self._env_file_cache[path][key]
        return ""

    def run_bench(self, site_name: str, *args: str):
        """Run a bench command for the site inside the stage's backend container."""
        cmd = self.base_cmd + ["exec", "-T", "backend", "bench", "--site", site_name, *args]
        return self.run(cmd, capture=True)

    def update_sites(self) -> list[str]:
        """Sites that maintenance, backup and cache clearing work on.

        IQ_UPDATE_SITES selects them: empty means IQ_SITE_NAME alone, "all"
        every site in the sites volume, otherwise a comma-separated list.
        init_site.sh reads the same variable for the migration.
        """
        if self._update_sites is not None:
            return self._update_sites

        primary = self.env_value("IQ_SITE_NAME")
        spec = self.env_value("IQ_UPDATE_SITES").strip()
        fallback = [primary] if primary else []

        if not spec:
            self._update_sites = fallback
            return fallback

        if spec == "all":
            sites = self._list_sites()
            if sites is None:
                # Not cached: the backend may be up by the time the next step asks.
                click.echo("⚠️  Could not list the sites (backend not running?), "
                           f"using IQ_SITE_NAME only: {primary or '(none)'}")
                return fallback
        else:
            # init_site.sh always handles IQ_SITE_NAME, so a list never drops it
            sites = fallback + [s.strip() for s in spec.split(",") if s.strip()]

        ordered = ([primary] if primary in sites else []) + sorted(set(sites) - {primary})
        self._update_sites = ordered
        return ordered

    def _list_sites(self) -> Optional[list]:
        """Site directories in the backend's sites volume, None if it cannot be read."""
        script = ('cd "$HOME/bench/sites" && for f in */site_config.json; do '
                  '[ -f "$f" ] && echo "${f%/site_config.json}"; done; true')
        result = self.run(self.base_cmd + ["exec", "-T", "backend", "sh", "-c", script],
                          capture=True)
        if result.returncode != 0:
            return None
        return [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]


def _parse_env(text: str) -> dict:
    values = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip("'\"")
    return values


def _read_env_file(path: Path) -> dict:
    """Read a local env file. Kept for callers outside the orchestrator."""
    p = Path(path)
    return _parse_env(p.read_text()) if p.is_file() else {}


def _load_sibling(name: str):
    """Import a module next to this file.

    Not a plain import: ops.py loads this module by path without putting the
    scripts directory on sys.path, so `import ops_remote` would only work when
    ops.py happens to be started from that directory.
    """
    module_path = Path(__file__).resolve().parent / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, module_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@dataclass
class HookDefinition:
    """Definition of a hook."""
    id: str
    order: int
    function: str
    description: str = ""


# =============================================================================
# Base Step Class
# =============================================================================

class UpdateStep(ABC):
    """Base class for update steps."""

    # Step identification
    name: str = "base"
    description: str = "Base update step"

    # Execution order (lower = earlier)
    order: int = 50

    # Step configuration
    can_run_isolated: bool = True  # Can be run with --only-<step>
    requires_running_stack: bool = False  # Needs stack to be running

    def __init__(self, ctx: UpdateContext):
        self.ctx = ctx

    @abstractmethod
    def execute(self) -> bool:
        """Execute the step. Returns True on success, False on failure."""
        pass

    def rollback(self) -> bool:
        """Rollback this step. Override if rollback is needed."""
        return True

    def should_skip(self) -> tuple[bool, str]:
        """Check if step should be skipped. Returns (skip, reason)."""
        return False, ""

    def log(self, message: str, level: str = "info"):
        """Log a message."""
        prefix = {"info": "ℹ️", "success": "✅", "error": "❌", "warning": "⚠️"}.get(level, "")
        click.echo(f"{prefix} [{self.name}] {message}")


# =============================================================================
# Update Steps Implementation
# =============================================================================

class MaintenanceModeStep(UpdateStep):
    """Enable/disable maintenance mode on the site."""

    name = "maintenance"
    description = "Enable maintenance mode"
    order = 10

    def __init__(self, ctx: UpdateContext, enable: bool = True):
        super().__init__(ctx)
        self.enable = enable

    def execute(self) -> bool:
        action = "enable" if self.enable else "disable"
        self.log(f"{'Enabling' if self.enable else 'Disabling'} maintenance mode...")

        try:
            sites = self.ctx.update_sites()
            if not sites:
                self.log("No site to update (IQ_SITE_NAME and IQ_UPDATE_SITES empty), skipping maintenance mode", "warning")
                return True

            for site_name in sites:
                result = self.ctx.run_bench(
                    site_name, "set-maintenance-mode", "on" if self.enable else "off"
                )

                if result.returncode != 0:
                    # Non-critical, continue
                    self.log(f"{site_name}: failed to {action} maintenance mode: "
                             f"{result.stderr}", "warning")
                else:
                    self.log(f"{site_name}: maintenance mode {action}d", "success")

            return True

        except Exception as e:
            self.log(f"Error setting maintenance mode: {e}", "warning")
            return True  # Non-critical

    def rollback(self) -> bool:
        # Disable maintenance mode on rollback (if we enabled it)
        if self.enable:
            self.enable = False
            return self.execute()
        return True


class StopWorkersStep(UpdateStep):
    """Stop scheduler and workers, wait for completion."""

    name = "stop_workers"
    description = "Stop scheduler and workers"
    order = 20

    def execute(self) -> bool:
        self.log("Stopping scheduler and workers...")

        # Stop scheduler and workers via compose
        services_to_stop = ["scheduler", "queue-short", "queue-long"]

        for service in services_to_stop:
            self.ctx.run(self.ctx.base_cmd + ["stop", service], capture=True)
            # Ignore errors if service doesn't exist

        self.log("Waiting for workers to finish current jobs...")
        # Give workers time to finish gracefully
        time.sleep(5)

        self.log("Workers stopped", "success")
        return True


class BackupStep(UpdateStep):
    """Create a backup before migration."""

    name = "backup"
    description = "Create database backup"
    order = 30

    def execute(self) -> bool:
        self.log("Creating backup...")

        try:
            if not self.ctx.was_running:
                self.log("Stack is not running, skipping backup", "warning")
                return True
            sites = self.ctx.update_sites()
            if not sites:
                self.log("No site to update (IQ_SITE_NAME and IQ_UPDATE_SITES empty), skipping backup", "warning")
                return True

            for site_name in sites:
                result = self.ctx.run_bench(site_name, "backup", "--with-files")

                if result.returncode != 0:
                    self.log(f"{site_name}: backup failed: {result.stderr}", "error")
                    self.ctx.add_error(self.name, f"{site_name}: {result.stderr}")
                    return False

                self.log(f"{site_name}: backup created", "success")
            return True

        except Exception as e:
            self.log(f"Backup error: {e}", "error")
            self.ctx.add_error(self.name, str(e))
            return False


class TagImagesStep(UpdateStep):
    """Tag current images for rollback."""

    name = "tag_images"
    description = "Tag current images for rollback"
    order = 35
    requires_running_stack = True

    def execute(self) -> bool:
        if not self.ctx.was_running:
            self.log("Stack was not running, skipping image tagging", "info")
            return True

        self.log(f"Tagging images with: {self.ctx.rollback_tag}")

        # Get running images
        result = self.ctx.run(self.ctx.base_cmd + ["ps", "--format", "json"], capture=True)

        if result.returncode != 0 or not result.stdout.strip():
            self.log("No running containers found", "warning")
            return True

        containers = {}
        for line in result.stdout.strip().split("\n"):
            if not line:
                continue
            try:
                container = json.loads(line)
                service = container.get("Service", "")
                container_id = container.get("ID", "")
                if service and container_id:
                    containers[service] = container_id
            except json.JSONDecodeError:
                continue

        # Tag by the image ID the container actually runs: after a local rebuild
        # the name (e.g. :latest) already points to the new image, and the old one
        # is only reachable by ID.
        for service, container_id in containers.items():
            inspect = self.ctx.run(
                ["docker", "inspect", container_id, "--format", "{{.Image}} {{.Config.Image}}"],
                capture=True,
            )
            if inspect.returncode != 0:
                self.log(f"  Could not inspect {service}: {inspect.stderr.strip()}", "warning")
                continue
            image_id, image_ref = inspect.stdout.split()

            name, _, tag = image_ref.rpartition(":")
            base_image = name if name and "/" not in tag else image_ref
            rollback_image = f"{base_image}:{self.ctx.rollback_tag}"

            result = self.ctx.run(["docker", "tag", image_id, rollback_image], capture=True)
            if result.returncode != 0:
                self.log(f"  Could not tag {service}: {result.stderr.strip()}", "warning")
                continue

            self.ctx.tagged_images[service] = {
                "rollback_ref": rollback_image,
                "image_id": image_id,
                "original_ref": image_ref
            }
            self.log(f"  Tagged {service}: {self.ctx.rollback_tag}")

        return True


class PullImagesStep(UpdateStep):
    """Pull new images from registry."""

    name = "pull_images"
    description = "Pull new images from registry"
    order = 40

    def should_skip(self) -> tuple[bool, str]:
        if not self.ctx.has_registry:
            return True, "No registry configured"
        return False, ""

    def execute(self) -> bool:
        skip, reason = self.should_skip()
        if skip:
            self.log(f"Skipping: {reason}", "info")
            return True

        self.log("Pulling new images from registry...")

        result = self.ctx.run(self.ctx.base_cmd + ["pull"])

        if result.returncode != 0:
            self.log("Failed to pull images", "error")
            self.ctx.add_error(self.name, "docker compose pull failed")
            return False

        self.log("Images pulled successfully", "success")
        return True


class MigrateStep(UpdateStep):
    """Run the init service (migrations)."""

    name = "migrate"
    description = "Run database migrations (init service)"
    order = 50

    def execute(self) -> bool:
        self.log("Running init service (migrations)...")
        self.log("  Old services continue running during migration", "info")
        if self.ctx.env_value("INIT_MODE") == "wait":
            self.log("  INIT_MODE=wait: the init service only waits, no site is migrated",
                     "warning")

        result = self.ctx.run(self.ctx.base_cmd + ["up", "init", "--wait", "--no-deps"])

        # '--wait' waits for a service to be running or healthy, so a one-shot
        # init that does its job and exits makes Compose return non-zero even
        # on success. Ask the container itself before calling it a failure.
        if result.returncode != 0 and self._init_exit_code() != 0:
            self.log("Migration failed!", "error")
            self.ctx.add_error(self.name, "init service failed")
            return False

        self.log("Migration completed successfully", "success")
        return True

    def _init_exit_code(self):
        """Exit code of the init container, or None if it cannot be determined."""
        result = self.ctx.run(
            self.ctx.base_cmd + ["ps", "-a", "--format", "json", "init"], capture=True
        )
        if result.returncode != 0:
            return None

        for line in (result.stdout or "").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            # A still-running init has no meaningful exit code yet; '--wait'
            # already failed, so do not pass it off as success.
            if entry.get("State") == "exited":
                return entry.get("ExitCode")
        return None


class ClearCacheStep(UpdateStep):
    """Clear Frappe/Redis caches."""

    name = "clear_cache"
    description = "Clear application caches"
    order = 55

    def execute(self) -> bool:
        self.log("Clearing caches...")

        try:
            sites = self.ctx.update_sites()
            if not sites:
                self.log("No site to update (IQ_SITE_NAME and IQ_UPDATE_SITES empty), skipping cache clear", "warning")
                return True

            for site_name in sites:
                result = self.ctx.run_bench(site_name, "clear-cache")

                if result.returncode != 0:
                    # Non-critical
                    self.log(f"{site_name}: cache clear failed: {result.stderr}", "warning")
                else:
                    self.log(f"{site_name}: cache cleared", "success")

            return True

        except Exception as e:
            self.log(f"Cache clear error: {e}", "warning")
            return True  # Non-critical


class StopOldStackStep(UpdateStep):
    """Stop the old stack after successful migration."""

    name = "stop_old"
    description = "Stop old stack (after successful migration)"
    order = 60

    def execute(self) -> bool:
        # This is now handled by compose up --force-recreate
        # Keep as placeholder for explicit stop if needed
        self.log("Old services will be replaced by new services", "info")
        return True


class StartNewStackStep(UpdateStep):
    """Start new stack with updated images."""

    name = "start_new"
    description = "Start services with new images"
    order = 70

    def execute(self) -> bool:
        self.log("Starting services with new images (brief downtime)...")

        result = self.ctx.run(self.ctx.base_cmd + ["up", "-d", "--force-recreate"])

        if result.returncode != 0:
            self.log("Failed to start services!", "error")
            self.ctx.add_error(self.name, "docker compose up failed")
            return False

        self.log("Services started", "success")
        return True


class VerifyServicesStep(UpdateStep):
    """Verify all services are healthy."""

    name = "verify"
    description = "Verify services are healthy"
    order = 80

    def execute(self) -> bool:
        self.log("Verifying services...")

        time.sleep(3)  # Brief wait for containers to stabilize

        result = self.ctx.run(
            self.ctx.base_cmd + ["ps", "--filter", "status=running", "-q"], capture=True
        )

        if not result.stdout.strip():
            self.log("No services running after update!", "error")
            self.ctx.add_error(self.name, "no running containers")
            return False

        running_count = len(result.stdout.strip().split("\n"))
        self.log(f"{running_count} services running", "success")
        return True


class CleanupRollbackImagesStep(UpdateStep):
    """Clean up rollback-tagged images."""

    name = "cleanup"
    description = "Clean up rollback images"
    order = 90

    def execute(self) -> bool:
        if not self.ctx.tagged_images:
            self.log("No rollback images to clean", "info")
            return True

        if self.ctx.keep_rollback_images:
            return self._prune_older()

        self.log("Cleaning up rollback images...")

        # Get current images
        result = self.ctx.run(self.ctx.base_cmd + ["ps", "--format", "json"], capture=True)

        new_images = {}
        if result.returncode == 0 and result.stdout.strip():
            for line in result.stdout.strip().split("\n"):
                if not line:
                    continue
                try:
                    container = json.loads(line)
                    service = container.get("Service", "")
                    image = container.get("Image", "")
                    if service and image:
                        new_images[service] = image
                except json.JSONDecodeError:
                    continue

        removed = 0
        for service, tag_info in self.ctx.tagged_images.items():
            rollback_ref = tag_info["rollback_ref"]
            rollback_id = tag_info["image_id"]

            # Get current image ID
            current_ref = new_images.get(service, "")
            current_id = ""
            if current_ref:
                id_cmd = ["docker", "image", "inspect", current_ref, "--format", "{{.Id}}"]
                id_result = self.ctx.run(id_cmd, capture=True)
                current_id = id_result.stdout.strip() if id_result.returncode == 0 else ""

            # Only remove if IDs differ (actual update happened)
            if rollback_id and current_id and rollback_id != current_id:
                rm_cmd = ["docker", "rmi", rollback_ref]
                rm_result = self.ctx.run(rm_cmd, capture=True)
                if rm_result.returncode == 0:
                    self.log(f"  Removed: {rollback_ref}")
                    removed += 1
            else:
                self.log(f"  Kept (same version): {rollback_ref}")

        self.log(f"Cleaned up {removed} rollback images", "success")
        return True

    def _prune_older(self) -> bool:
        """Keep what runs, the rollback images and `keep_old_versions` before them.

        A deploy target has no checkout to rebuild an old version from, so the
        previous images have to stay for 'ops deploy --rollback' to mean
        anything. Older ones only cost disk -- several GB per version -- so they
        go unless stages.yml asks for some (deploy.keep_old_versions), whatever
        tag they carry: a version tag like ':0.0.1' kept them alive before.

        Per repository of this stack's images, newest first by creation date.
        Leftover 'pre-update-*' tags on images that stay are removed as long as
        the image keeps another tag, since its last tag going would delete it.
        """
        older = self.ctx.keep_old_versions
        self.log(
            f"Keeping rollback images: {self.ctx.rollback_tag}"
            + (f" and {older} older version(s)" if older else "")
        )

        keep_refs = {info["rollback_ref"] for info in self.ctx.tagged_images.values()}
        keep_ids = {_short_id(info["image_id"]) for info in self.ctx.tagged_images.values()}
        keep_ids |= self._running_image_ids()
        repos = sorted({ref.rsplit(":", 1)[0] for ref in keep_refs})

        removed = 0
        for repo in repos:
            refs_by_id = self._refs_by_id(repo)

            candidates = [image_id for image_id in refs_by_id if image_id not in keep_ids]
            candidates.sort(key=self._created, reverse=True)
            kept_older = set(candidates[:older])

            for image_id, refs in refs_by_id.items():
                if image_id in keep_ids or image_id in kept_older:
                    stale = [
                        ref for ref in refs
                        if ref.rpartition(":")[2].startswith("pre-update-") and ref not in keep_refs
                    ]
                    drop = stale if len(stale) < len(refs) else []
                else:
                    drop = refs

                for ref in drop:
                    if self.ctx.run(["docker", "rmi", ref], capture=True).returncode == 0:
                        self.log(f"  Removed: {ref}")
                        removed += 1
                    else:
                        self.log(f"  Could not remove {ref} (still in use?)", "warning")

        self.log(f"Removed {removed} older image tags", "success")
        return True

    def _running_image_ids(self) -> set:
        """Short IDs of the images this stack's containers run."""
        result = self.ctx.run(self.ctx.base_cmd + ["ps", "-q"], capture=True)
        ids = set()
        for container_id in (result.stdout or "").split():
            inspect = self.ctx.run(
                ["docker", "inspect", container_id, "--format", "{{.Image}}"], capture=True
            )
            if inspect.returncode == 0 and inspect.stdout.strip():
                ids.add(_short_id(inspect.stdout.strip()))
        return ids

    def _refs_by_id(self, repo: str) -> dict:
        """Every tag of a repository, grouped by image. Untagged ones by their ID."""
        result = self.ctx.run(
            ["docker", "images", repo, "--format", "{{.ID}} {{.Tag}}"], capture=True
        )
        refs_by_id = {}
        if result.returncode != 0:
            return refs_by_id
        for line in (result.stdout or "").splitlines():
            parts = line.split()
            if len(parts) != 2:
                continue
            image_id, tag = _short_id(parts[0]), parts[1]
            refs_by_id.setdefault(image_id, []).append(
                image_id if tag == "<none>" else f"{repo}:{tag}"
            )
        return refs_by_id

    def _created(self, image_id: str) -> str:
        """Creation time in RFC 3339, which sorts as text."""
        result = self.ctx.run(
            ["docker", "image", "inspect", image_id, "--format", "{{.Created}}"], capture=True
        )
        return result.stdout.strip() if result.returncode == 0 else ""


# =============================================================================
# Rollback Step (special)
# =============================================================================

class RollbackStep(UpdateStep):
    """Rollback to previously tagged images and profiles.

    Uses the saved rollback state (profiles, image tag) from BEFORE the update
    so that services that didn't exist in the old stack won't be started.
    """

    name = "rollback"
    description = "Rollback to previous images"
    order = 100
    can_run_isolated = True

    def _discover_tagged_images(self) -> dict:
        """Find the rollback images by their tag.

        TagImagesStep fills ctx.tagged_images during a full update. Run on its
        own (--only-rollback, or ops deploy --rollback from another machine)
        that dict is empty, so the images are looked up by the tag instead.
        """
        found = {}
        if not self.ctx.rollback_tag:
            return found

        candidates = {"backend": self.ctx.image_name}
        proxy = self.ctx.env_value("IQ_PROXY_IMAGE")
        if proxy:
            candidates["frontend"] = proxy

        for service, image in candidates.items():
            ref = f"{image}:{self.ctx.rollback_tag}"
            result = self.ctx.run(
                ["docker", "image", "inspect", ref, "--format", "{{.Id}}"], capture=True
            )
            if result.returncode == 0:
                found[service] = {
                    "rollback_ref": ref,
                    "image_id": result.stdout.strip(),
                    "original_ref": ref,
                }
        return found

    def execute(self) -> bool:
        if not self.ctx.tagged_images:
            self.ctx.tagged_images = self._discover_tagged_images()
        if not self.ctx.tagged_images:
            self.log(
                f"No images tagged '{self.ctx.rollback_tag or '(no tag)'}' found", "error"
            )
            self.log("  Nothing to roll back to. Check: docker images | grep pre-update", "info")
            return False

        self.log("Rolling back to previous images...")
        for service, info in self.ctx.tagged_images.items():
            self.log(f"  {service}: {info['rollback_ref']}")

        # Build rollback env from the PREVIOUS state, not the (possibly changed) current env
        rollback_env = self.ctx.env.copy()
        rollback_env["IQ_IMAGE_TAG"] = self.ctx.rollback_tag
        if "frontend" in self.ctx.tagged_images:
            rollback_env["IQ_PROXY_IMAGE_TAG"] = self.ctx.rollback_tag

        # Restore previous profiles so services that didn't exist before (e.g. ocr-rt)
        # are not included in the rollback. Without this, a failed new service build
        # would also crash the rollback.
        if self.ctx.rollback_profiles:
            old_profiles = ",".join(self.ctx.rollback_profiles)
            rollback_env["COMPOSE_PROFILES"] = old_profiles
            self.log(f"  Using previous profiles: {old_profiles}")
        else:
            self.log("  No previous profile state — using current profiles", "warning")

        # Stop current containers
        self.ctx.run(self.ctx.base_cmd + ["down"], env=rollback_env, capture=True)

        # Start with rollback images (--no-build: never try to build during rollback,
        # services with build: context would fail if the Dockerfile is broken)
        result = self.ctx.run(self.ctx.base_cmd + ["up", "-d", "--no-build"], env=rollback_env)

        if result.returncode == 0:
            self.log("Rollback successful - previous version restored", "success")
            return True
        else:
            self.log("Rollback failed! Manual intervention required.", "error")
            return False


# =============================================================================
# Hook System
# =============================================================================

class HookRunner:
    """Runs hooks defined in apps' hooks.py / ops_hooks.py."""

    @staticmethod
    def _load_hooks_from_file(hook_name: str) -> list[dict]:
        """Load ops_update_hooks directly from ops_hooks.py (standalone fallback).

        Walks up from this script to the app root and imports the ops_hooks
        module without requiring frappe.
        """
        app_root = Path(__file__).resolve().parents[2]
        # Derive the package name from the app root directory
        package_name = app_root.name
        hooks_file = app_root / package_name / "ops_hooks.py"

        if not hooks_file.exists():
            return []

        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location("_ops_hooks", hooks_file)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            all_hooks = getattr(mod, "ops_update_hooks", {})
            return all_hooks.get(hook_name, [])
        except Exception:
            return []

    @staticmethod
    def get_hooks(hook_name: str) -> list[HookDefinition]:
        """Get all hooks for a given hook point, sorted by order.

        With frappe: collects hooks from all installed apps via frappe's
        hook registry (supports multi-app hook composition).
        Without frappe: loads hooks directly from the app's ops_hooks.py.
        """
        hooks_by_id = {}

        if _HAS_FRAPPE:
            try:
                installed_apps = frappe.get_installed_apps()
            except Exception:
                installed_apps = [Path(__file__).resolve().parents[2].name]

            for app_name in installed_apps:
                try:
                    app_hooks = frappe.get_hooks("ops_update_hooks", app_name=app_name) or {}
                    hook_list = app_hooks.get(hook_name, [])
                    for hook in hook_list:
                        hook_def = HookDefinition(
                            id=hook.get("id", hook.get("function", "")),
                            order=hook.get("order", 50),
                            function=hook.get("function", ""),
                            description=hook.get("description", "")
                        )
                        hooks_by_id[hook_def.id] = hook_def
                except Exception:
                    continue
        else:
            for hook in HookRunner._load_hooks_from_file(hook_name):
                hook_def = HookDefinition(
                    id=hook.get("id", hook.get("function", "")),
                    order=hook.get("order", 50),
                    function=hook.get("function", ""),
                    description=hook.get("description", "")
                )
                hooks_by_id[hook_def.id] = hook_def

        return sorted(hooks_by_id.values(), key=lambda h: h.order)

    @staticmethod
    def run_hooks(hook_name: str, ctx: UpdateContext) -> bool:
        """Run all hooks for a given hook point."""
        hooks = HookRunner.get_hooks(hook_name)

        if not hooks:
            return True

        click.echo(f"🔗 Running {hook_name} hooks...")

        for hook in hooks:
            if not hook.function:
                continue

            try:
                module_path, function_name = hook.function.rsplit(".", 1)
                module = importlib.import_module(module_path)
                func = getattr(module, function_name)

                click.echo(f"   → {hook.id} (order: {hook.order})")
                result = func(ctx)

                if result is False:
                    click.echo(f"   ❌ Hook {hook.id} failed")
                    return False

            except Exception as e:
                click.echo(f"   ❌ Hook {hook.id} error: {e}")
                ctx.add_error(f"hook:{hook_name}:{hook.id}", str(e))
                return False

        return True


# =============================================================================
# Update Orchestrator
# =============================================================================

class UpdateOrchestrator:
    """Orchestrates the update process with all steps and hooks."""

    # Standard step sequence for full update
    STANDARD_STEPS = [
        MaintenanceModeStep,
        StopWorkersStep,
        BackupStep,
        TagImagesStep,
        PullImagesStep,
        MigrateStep,
        ClearCacheStep,
        StopOldStackStep,
        StartNewStackStep,
        VerifyServicesStep,
        CleanupRollbackImagesStep,
    ]

    # Step name to class mapping
    STEP_MAP = {
        "maintenance": MaintenanceModeStep,
        "stop_workers": StopWorkersStep,
        "backup": BackupStep,
        "tag_images": TagImagesStep,
        "pull_images": PullImagesStep,
        "migrate": MigrateStep,
        "clear_cache": ClearCacheStep,
        "stop_old": StopOldStackStep,
        "start_new": StartNewStackStep,
        "verify": VerifyServicesStep,
        "cleanup": CleanupRollbackImagesStep,
        "rollback": RollbackStep,
    }

    def __init__(self, ctx: UpdateContext):
        self.ctx = ctx
        self.executed_steps: list[UpdateStep] = []

    def run_full_update(self, save_state_callback: Optional[Callable] = None) -> bool:
        """Run the complete update sequence with all hooks.

        Args:
            save_state_callback: Optional callback(env) called after successful update
                to persist the new deployment state (profiles, image tag, etc.).
        """
        click.echo(f"\n🔄 Starting controlled update for '{self.ctx.stage_name}'...")
        click.echo(f"   Image: {self.ctx.image_name}")
        click.echo(f"   Rollback tag: {self.ctx.rollback_tag}")
        if self.ctx.rollback_profiles:
            click.echo(f"   Rollback profiles: {', '.join(self.ctx.rollback_profiles)}")
        click.echo("")

        # Pre-update hooks
        if not HookRunner.run_hooks("pre_update", self.ctx):
            click.echo("❌ Pre-update hooks failed", err=True)
            return False

        # Run each step
        for step_class in self.STANDARD_STEPS:
            # Special handling for MaintenanceModeStep (enable mode)
            if step_class == MaintenanceModeStep:
                step = step_class(self.ctx, enable=True)
            else:
                step = step_class(self.ctx)

            # Check if step should be skipped
            skip, reason = step.should_skip()
            if skip:
                click.echo(f"⏭️  Skipping {step.name}: {reason}")
                continue

            # Run pre-step hook
            if not HookRunner.run_hooks(f"pre_{step.name}", self.ctx):
                click.echo(f"❌ Pre-{step.name} hooks failed", err=True)
                self._rollback()
                return False

            # Execute step
            click.echo(f"\n📍 Step: {step.description}")
            success = step.execute()

            if success:
                self.executed_steps.append(step)

                # Run post-step hook
                if not HookRunner.run_hooks(f"post_{step.name}", self.ctx):
                    click.echo(f"❌ Post-{step.name} hooks failed", err=True)
                    self._rollback()
                    return False
            else:
                click.echo(f"\n❌ Step '{step.name}' failed!", err=True)
                self._rollback()
                return False

        # Disable maintenance mode
        maintenance_off = MaintenanceModeStep(self.ctx, enable=False)
        maintenance_off.execute()

        # Post-update hooks
        if not HookRunner.run_hooks("post_update", self.ctx):
            click.echo("⚠️  Post-update hooks failed (update completed)", err=True)

        # Save the new deployment state so the NEXT rollback knows what to restore
        if save_state_callback:
            try:
                save_state_callback(self.ctx.env)
            except Exception as e:
                click.echo(f"⚠️  Could not save deployment state: {e}")

        click.echo(f"\n🎉 Stage '{self.ctx.stage_name}' updated successfully!")
        return True

    def run_single_step(self, step_name: str, **kwargs) -> bool:
        """Run a single step by name."""
        step_class = self.STEP_MAP.get(step_name)
        if not step_class:
            click.echo(f"❌ Unknown step: {step_name}", err=True)
            click.echo(f"   Available: {', '.join(self.STEP_MAP.keys())}")
            return False

        # Special handling for MaintenanceModeStep
        if step_class == MaintenanceModeStep:
            enable = kwargs.get("enable", True)
            step = step_class(self.ctx, enable=enable)
        else:
            step = step_class(self.ctx)

        if not step.can_run_isolated:
            click.echo(f"❌ Step '{step_name}' cannot be run in isolation", err=True)
            return False

        click.echo(f"\n📍 Running step: {step.description}")
        return step.execute()

    def _rollback(self):
        """Rollback executed steps in reverse order."""
        if not self.executed_steps:
            click.echo("No steps to rollback")
            return

        click.echo("\n🔄 Rolling back...")

        # If we have tagged images, do a full rollback
        if self.ctx.tagged_images:
            rollback_step = RollbackStep(self.ctx)
            rollback_step.execute()

        # Also rollback individual steps
        for step in reversed(self.executed_steps):
            try:
                step.rollback()
            except Exception as e:
                click.echo(f"⚠️  Rollback of {step.name} failed: {e}")

        # Disable maintenance mode
        maintenance_off = MaintenanceModeStep(self.ctx, enable=False)
        maintenance_off.execute()

    @classmethod
    def get_available_steps(cls) -> list[str]:
        """Get list of available step names."""
        return list(cls.STEP_MAP.keys())


# =============================================================================
# Helper Functions for CLI Integration
# =============================================================================

def create_update_context(
    stage_name: str,
    stage: dict,
    config: dict,
    app_root: Path,
    compose_dir: Path,
    env_dir: Path,
    base_cmd: list,
    env: dict,
    image_name: str,
    has_registry: bool,
    was_running: bool,
    rollback_profiles: list | None = None,
    runner=None,
) -> UpdateContext:
    """Create an UpdateContext with all required data.

    compose_dir, env_dir and the two env file paths are wherever docker runs:
    local paths for a local stage, paths on the node for a remote one. Without
    a runner the context behaves exactly like before deploy existed.
    """
    from datetime import datetime

    env_file_name = stage.get("env_file", ".env.dev")

    if runner is None:
        runner = _load_sibling("ops_remote").LocalRunner(compose_dir)

    def _join(base, name):
        # env_dir is a Path locally and a plain string on a node; both need /.
        return base / name if isinstance(base, Path) else f"{base}/{name}"

    return UpdateContext(
        stage_name=stage_name,
        compose_dir=compose_dir,
        env_dir=env_dir,
        app_root=app_root,
        env=env,
        base_cmd=base_cmd,
        runner=runner,
        image_name=image_name,
        rollback_tag=f"pre-update-{datetime.now().strftime('%Y%m%d-%H%M%S')}",
        has_registry=has_registry,
        was_running=was_running,
        shared_env_file=_join(env_dir, ".env"),
        stage_env_file=_join(env_dir, env_file_name),
        env_file_name=env_file_name,
        rollback_profiles=rollback_profiles or [],
    )
