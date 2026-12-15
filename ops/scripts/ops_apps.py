"""Resolve the `apps:` block of ops/build/stages.yml.

An entry describes where an app comes from and how far it travels:

    - name: mkt
      source: ../mkt         # local | git URL | path relative to the app root
      ref: version-15        # branch, tag or commit — git sources only
      in_image: true         # baked into the built image
      auto_install: true     # installed by 'bench new-site'

`in_image` and `auto_install` are independent. An app can sit in the image
without being installed into every new site (that is what `install_apps` in
common_site_config.json is for), and a local app can be mounted into the
devcontainer without being baked in at all.

stages.yml is checked in, so a path that only exists on one workstation would
make the file unusable for everyone else. The source and the ref can therefore
be redirected from the stage's env file:

    IQ_APP_SOURCE_MKT=../../somewhere-else/mkt
    IQ_APP_REF_ERPNEXT_EMAIL_MARKETING=my-feature-branch

Local apps cannot be read from outside the Docker build context, so the build
stages them into ops/build/.local-apps/ first — see stage_local_apps().
"""

import hashlib
import json
import re
import shutil
from pathlib import Path

# Everything the build does not need and that would otherwise bloat the
# context: virtualenvs, caches and the dependency trees that get reinstalled
# in the image anyway.
STAGING_EXCLUDES = (
    ".git", ".github", ".venv", "venv", "env", "node_modules", "__pycache__",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".yarn", ".tox", "dist",
    "*.pyc", "*.pyo", "*.log",
)

# Relative to the app root.
STAGING_DIR = Path("ops") / "build" / ".local-apps"

# Where the staged apps land in the image. The Dockerfile copies the whole
# staging directory here, so a staged app looks exactly like any other local
# app to setup_bench_apps.py.
IMAGE_APPS_DIR = "/opt/apps"

SOURCE_LOCAL = "local"

_GIT_PREFIXES = ("http://", "https://", "git@", "ssh://", "git://")


def env_var(kind: str, app_name: str) -> str:
    """Name of the env variable that overrides `kind` for `app_name`."""
    suffix = re.sub(r"[^A-Z0-9]+", "_", app_name.upper())
    return f"IQ_APP_{kind}_{suffix}"


def is_git_source(source: str) -> bool:
    return source.startswith(_GIT_PREFIXES)


def resolve(apps: list, env: dict, app_root: Path, main_app: str) -> list:
    """Normalise raw stages.yml entries into something the callers can use.

    Adds the defaults, applies the env overrides and classifies every app:

        kind == "main"  the checkout itself, copied by the Dockerfile
        kind == "git"   cloned by 'bench get-app' during the build
        kind == "path"  a directory on this machine, staged into the context

    Entries keep their order: it decides the install order in the bench.
    """
    resolved = []

    for app in apps:
        name = app.get("name")
        if not name:
            raise ValueError(f"App without a name in stages.yml: {app!r}")

        source = str(env.get(env_var("SOURCE", name)) or app.get("source") or SOURCE_LOCAL)
        ref = str(env.get(env_var("REF", name)) or app.get("ref") or "HEAD")

        entry = {
            "name": name,
            "source": source,
            "ref": ref,
            "in_image": bool(app.get("in_image", True)),
            "auto_install": bool(app.get("auto_install", True)),
        }

        if source == SOURCE_LOCAL:
            if name != main_app:
                raise ValueError(
                    f"App '{name}': source 'local' means the checkout itself and only "
                    f"works for '{main_app}'. Give a path instead, e.g. ../{name}."
                )
            entry["kind"] = "main"
            entry["path"] = app_root
        elif is_git_source(source):
            entry["kind"] = "git"
        else:
            entry["kind"] = "path"
            entry["path"] = Path(source) if Path(source).is_absolute() else (app_root / source).resolve()

        resolved.append(entry)

    return resolved


def check_paths(apps: list) -> list:
    """Problems with local path apps, as ready-to-print lines."""
    issues = []
    for app in apps:
        if app["kind"] != "path":
            continue
        path = app["path"]
        if not path.is_dir():
            issues.append(
                f"App '{app['name']}': {path} does not exist.\n"
                f"   Fix the path in stages.yml or set {env_var('SOURCE', app['name'])} "
                f"in the stage's env file."
            )
        elif not (path / app["name"]).is_dir():
            # A frappe app holds its python package in a directory of the same
            # name. Without it 'bench get-app' fails late and cryptically.
            issues.append(
                f"App '{app['name']}': {path} has no '{app['name']}/' directory — "
                f"is that really the app, or does the name differ from the folder?"
            )
    return issues


def image_apps(apps: list, main_app: str) -> list:
    """Apps the build has to fetch: everything baked in except frappe and the
    checkout, which the Dockerfile handles on its own."""
    return [
        a for a in apps
        if a["in_image"] and a["kind"] != "main" and a["name"] not in ("frappe", main_app)
    ]


def custom_apps_arg(apps: list, main_app: str) -> str:
    """Value for the CUSTOM_APPS build arg: 'url#ref' or an in-image path."""
    specs = []
    for app in image_apps(apps, main_app):
        if app["kind"] == "git":
            spec = app["source"]
            if app["ref"] and app["ref"] != "HEAD":
                spec += f"#{app['ref']}"
        else:
            spec = f"{IMAGE_APPS_DIR}/{app['name']}"
        specs.append(spec)
    return ",".join(specs)


def auto_install_arg(apps: list) -> str:
    """Value for the AUTO_INSTALL_APPS build arg.

    Only apps that are in the image can be installed from it. frappe is left
    out: 'bench new-site' always installs it.
    """
    return ",".join(
        a["name"] for a in apps
        if a["auto_install"] and a["in_image"] and a["name"] != "frappe"
    )


def devcontainer_apps(apps: list, main_app: str) -> list:
    """Local path apps that the devcontainer should mount live.

    The checkout itself is excluded — compose.dev.override.yml already binds it.
    """
    return [a for a in apps if a["kind"] == "path" and a["name"] != main_app]


# ---------------------------------------------------------------------------
# Staging into the build context
# ---------------------------------------------------------------------------

def stage_local_apps(apps: list, app_root: Path, main_app: str) -> tuple:
    """Copy local path apps into the build context.

    Docker cannot read anything above the context root, so an app next to the
    checkout is out of reach of the build. Copying it in is the only way that
    works without additional named build contexts, which the baker version in
    use cannot emit.

    Returns the staged names and a digest over their contents. baker decides
    whether to rebuild from hash_files and build args; the staged files are in
    neither, so the digest travels as a build arg to make a changed app rebuild
    the image.
    """
    staging = app_root / STAGING_DIR
    staged = [a for a in image_apps(apps, main_app) if a["kind"] == "path"]

    if staging.is_dir():
        for child in staging.iterdir():
            if child.name == ".gitkeep":
                continue
            shutil.rmtree(child) if child.is_dir() else child.unlink()
    else:
        staging.mkdir(parents=True)

    digests = {}
    for app in staged:
        target = staging / app["name"]
        shutil.copytree(app["path"], target, symlinks=True,
                        ignore=shutil.ignore_patterns(*STAGING_EXCLUDES))
        digests[app["name"]] = _tree_digest(target)

    combined = hashlib.sha256(
        json.dumps(digests, sort_keys=True).encode()
    ).hexdigest()[:16] if digests else ""

    return [a["name"] for a in staged], combined


def _tree_digest(root: Path) -> str:
    """Content digest over a directory, stable across machines and runs."""
    digest = hashlib.sha256()
    for file in sorted(p for p in root.rglob("*") if p.is_file()):
        digest.update(str(file.relative_to(root)).encode())
        digest.update(file.read_bytes())
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# Devcontainer mounts
# ---------------------------------------------------------------------------

def devcontainer_override(apps: list, app_root: Path, main_app: str,
                          image_user: str) -> str:
    """Compose override that mounts the local apps into the dev services.

    compose.dev.override.yml is rendered by copier and cannot know this list,
    and devcontainer.json needs every compose file it names to exist. The file
    is therefore always written, even when it only carries the explanation.
    """
    mounts = []
    # Compose resolves relative paths against the project directory — the
    # directory of the first file in devcontainer.json's dockerComposeFile
    # (ops/compose/), not the directory of the file that declares them.
    base = app_root / "ops" / "compose"
    for app in devcontainer_apps(apps, main_app):
        try:
            source = Path(_relative_to(app["path"], base))
        except ValueError:
            source = app["path"]
        mounts.append((app["name"], str(source)))

    lines = [
        "# Generated by 'ops devcontainer-apps' — do not edit, do not check in.",
        "#",
        "# Mounts the local apps from the 'apps:' block of ops/build/stages.yml",
        "# into the dev services, the same way compose.dev.override.yml mounts the",
        "# checkout itself. Paths differ per workstation, hence the generated file.",
        "#",
        "# Redirect a path without touching stages.yml:",
        "#   IQ_APP_SOURCE_<APP>=../../elsewhere/<app>   in ops/env/.env.dev",
        "",
    ]

    if not mounts:
        lines += ["# No local apps configured.", "services: {}", ""]
        return "\n".join(lines)

    lines.append("services:")
    for service in ("init", "app"):
        lines.append(f"  {service}:")
        lines.append("    volumes:")
        for name, source in mounts:
            lines.append(f"      - {source}:/home/{image_user}/bench/apps/{name}")
    lines.append("")
    return "\n".join(lines)


def _relative_to(path: Path, base: Path) -> str:
    """Path of `path` as seen from `base`, going up as far as needed."""
    import os
    return os.path.relpath(str(path), str(base))
