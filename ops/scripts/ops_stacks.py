#!/usr/bin/env python3
"""Scoped lifecycle commands for optional Docker Compose stacks.

A stack is always scoped to a stage. The stage supplies the Compose entry file,
env files and COMPOSE_PROJECT_NAME; ops/build/optional-stacks.yml supplies the
narrower service, volume and secret scope needed for safe start/stop/clean.
"""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import click
import yaml


def _load_registry(app_root: Path) -> dict:
    registry_path = app_root / "ops" / "build" / "optional-stacks.yml"
    if not registry_path.exists():
        raise click.ClickException(f"Stack registry not found: {registry_path}")

    with registry_path.open() as handle:
        registry = yaml.safe_load(handle) or {}

    stacks = registry.get("stacks")
    if not isinstance(stacks, dict) or not stacks:
        raise click.ClickException(f"No stacks defined in {registry_path}")

    for name, stack in stacks.items():
        if not isinstance(stack, dict):
            raise click.ClickException(f"Invalid definition for stack '{name}'")
        for required in ("profile", "entry_service", "services"):
            if not stack.get(required):
                raise click.ClickException(f"Stack '{name}' is missing '{required}'")
        if stack["entry_service"] not in stack["services"]:
            raise click.ClickException(
                f"Entry service '{stack['entry_service']}' is not listed in stack '{name}'"
            )
        stack.setdefault("volumes", [])
        stack.setdefault("secrets", [])

    return stacks


def _get_stack(stacks: dict, stack_name: str) -> dict:
    if stack_name not in stacks:
        available = ", ".join(sorted(stacks))
        raise click.ClickException(
            f"Unknown stack '{stack_name}'. Available: {available}"
        )
    return stacks[stack_name]


def _read_env_file(path: Path) -> dict:
    values = {}
    if not path.is_file():
        return values
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip("'\"")
    return values


def _run(cmd: list[str], *, cwd: Path, env: dict) -> None:
    click.echo(f"   Running: {' '.join(cmd)}")
    result = subprocess.run(cmd, cwd=cwd, env=env)
    if result.returncode:
        raise click.exceptions.Exit(result.returncode)


def _run_hook(hook: dict, *, app_root: Path, values: dict) -> None:
    script = app_root / hook.get("script", "")
    if not script.is_file():
        raise click.ClickException(f"Stack hook not found: {script}")

    kind = hook.get("kind")
    if kind == "python":
        cmd = [sys.executable, str(script)]
    elif kind == "bash":
        cmd = ["bash", str(script)]
    else:
        raise click.ClickException(f"Unsupported stack hook kind: {kind!r}")

    try:
        cmd.extend(
            str(argument).format_map(values)
            for argument in hook.get("arguments", [])
        )
        env = os.environ.copy()
        env.update(
            {
                key: str(value).format_map(values)
                for key, value in hook.get("environment", {}).items()
            }
        )
    except KeyError as exc:
        raise click.ClickException(f"Unknown stack hook placeholder: {exc}") from exc

    working_directory = hook.get("working_directory", "app")
    if working_directory == "app":
        cwd = app_root
    elif working_directory == "bench":
        cwd = app_root.parent.parent
        if not (cwd / "sites").is_dir():
            raise click.ClickException(
                f"Bench working directory does not contain sites/: {cwd}"
            )
    else:
        raise click.ClickException(
            f"Unsupported stack hook working directory: {working_directory!r}"
        )

    _run(cmd, cwd=cwd, env=env)


def create_stack_group(
    *,
    get_app_root,
    load_stages_config,
    get_stage_config,
    get_compose_files,
    build_compose_cmd,
    get_combined_profiles,
    get_env_value,
):
    """Create the Click group after ops.py has defined its Compose helpers."""

    def stack_context(stage_name: str) -> dict:
        app_root = get_app_root()
        stage = get_stage_config(load_stages_config(), stage_name)
        compose_dir = app_root / "ops" / "compose"
        env_dir = app_root / "ops" / "env"
        shared_env_file = env_dir / ".env"
        stage_env_file = env_dir / stage.get("env_file", f".env.{stage_name}")
        compose_files = get_compose_files(stage)

        if not compose_files:
            raise click.ClickException(
                f"No Compose entry file found for stage '{stage_name}'"
            )

        env = os.environ.copy()
        env["STAGE_ENV_FILE"] = stage_env_file.name
        profiles = get_combined_profiles(stage, shared_env_file, stage_env_file)
        env["COMPOSE_PROFILES"] = ",".join(profiles)

        return {
            "app_root": app_root,
            "stage": stage,
            "compose_dir": compose_dir,
            "shared_env_file": shared_env_file,
            "stage_env_file": stage_env_file,
            "base_cmd": build_compose_cmd(
                stage, compose_files, shared_env_file, stage_env_file
            ),
            "env": env,
        }

    def stack_env(context: dict, definition: dict) -> dict:
        """Stage env with the stack's profile added on top of the stage profiles,
        otherwise Compose ignores the services behind it."""
        env = dict(context["env"])
        profiles = [p for p in env["COMPOSE_PROFILES"].split(",") if p]
        if definition["profile"] not in profiles:
            profiles.append(definition["profile"])
        env["COMPOSE_PROFILES"] = ",".join(profiles)
        return env

    def context_value(context: dict, key: str) -> str | None:
        return (
            context["env"].get(key)
            or get_env_value(context["stage_env_file"], key)
            or get_env_value(context["shared_env_file"], key)
        )

    def hook_values(context: dict, stage_name: str) -> dict:
        """Placeholders for hook arguments/environment: {site}, {stage} and every
        variable of the stage's env files (process env wins), e.g. {WEBDB_PORT}."""
        values = {
            **_read_env_file(context["shared_env_file"]),
            **_read_env_file(context["stage_env_file"]),
            **os.environ,
        }
        values["stage"] = stage_name
        values["site"] = context_value(context, "IQ_SITE_NAME") or ""
        return values

    @click.group("stack")
    def stack():
        """Manage an optional Compose stack without touching the core stage."""

    @stack.command("list")
    def stack_list():
        """List optional stacks."""
        stacks = _load_registry(get_app_root())
        click.echo(f"{'STACK':<22} {'PROFILE':<22} ENTRY SERVICE")
        for name, definition in sorted(stacks.items()):
            click.echo(
                f"{name:<22} {definition['profile']:<22} "
                f"{definition['entry_service']}"
            )

    @stack.command("show")
    @click.argument("stack_name")
    def stack_show(stack_name: str):
        """Show one optional stack definition."""
        definition = _get_stack(_load_registry(get_app_root()), stack_name)
        click.echo(yaml.safe_dump({stack_name: definition}, sort_keys=False).rstrip())

    @stack.command("start")
    @click.argument("stage_name")
    @click.argument("stack_name")
    @click.option("--build", is_flag=True, help="Build stack images before starting")
    def stack_start(stage_name: str, stack_name: str, build: bool):
        """Start STACK_NAME in STAGE_NAME."""
        definition = _get_stack(_load_registry(get_app_root()), stack_name)
        context = stack_context(stage_name)

        missing_secrets_before_prepare = [
            path
            for path in definition["secrets"]
            if not (context["app_root"] / path).is_file()
        ]

        if definition.get("prepare"):
            click.echo(f"🔐 Preparing stack '{stack_name}'...")
            _run_hook(
                definition["prepare"],
                app_root=context["app_root"],
                values=hook_values(context, stage_name),
            )

        missing_secrets = [
            path
            for path in definition["secrets"]
            if not (context["app_root"] / path).is_file()
        ]
        if missing_secrets and definition.get("require_secrets_before_start"):
            missing = "\n".join(f"  - {path}" for path in missing_secrets)
            raise click.ClickException(
                f"Stack '{stack_name}' needs credentials before it can start:\n"
                f"{missing}\n"
                f"Run inside the DevContainer:\n"
                f"  bench ops stack configure {stage_name} {stack_name}"
            )

        cmd = [*context["base_cmd"], "up", "-d"]
        if build:
            cmd.append("--build")
        cmd.append(definition["entry_service"])

        click.echo(
            f"🚀 Starting stack '{stack_name}' for stage '{stage_name}' "
            f"via service '{definition['entry_service']}'..."
        )
        _run(cmd, cwd=context["compose_dir"], env=stack_env(context, definition))

        if definition.get("configure") and missing_secrets_before_prepare:
            click.echo("   Configure its app integration with:")
            click.echo(f"   bench ops stack configure {stage_name} {stack_name}")

    @stack.command("stop")
    @click.argument("stage_name")
    @click.argument("stack_name")
    def stack_stop(stage_name: str, stack_name: str):
        """Stop STACK_NAME in STAGE_NAME, retaining containers and data."""
        definition = _get_stack(_load_registry(get_app_root()), stack_name)
        context = stack_context(stage_name)
        cmd = [*context["base_cmd"], "stop", *definition["services"]]

        click.echo(f"🛑 Stopping stack '{stack_name}' for stage '{stage_name}'...")
        _run(cmd, cwd=context["compose_dir"], env=stack_env(context, definition))

    @stack.command("clean")
    @click.argument("stage_name")
    @click.argument("stack_name")
    @click.option("--volumes", is_flag=True, help="Delete this stack's named volumes")
    @click.option("--secrets", is_flag=True, help="Delete this stack's secret files")
    @click.option("-y", "--yes", is_flag=True, help="Skip destructive confirmation")
    def stack_clean(
        stage_name: str,
        stack_name: str,
        volumes: bool,
        secrets: bool,
        yes: bool,
    ):
        """Remove STACK_NAME containers and optionally its data."""
        definition = _get_stack(_load_registry(get_app_root()), stack_name)
        context = stack_context(stage_name)

        if secrets and not volumes:
            raise click.UsageError(
                "--secrets requires --volumes so regenerated credentials cannot "
                "conflict with persisted stack data"
            )

        if (volumes or secrets) and not yes:
            details = []
            if volumes:
                details.append(
                    "volumes: " + (", ".join(definition["volumes"]) or "(none)")
                )
            if secrets:
                details.append(
                    "secrets: " + (", ".join(definition["secrets"]) or "(none)")
                )
            if not click.confirm(
                f"Delete data for stack '{stack_name}' ({'; '.join(details)})?",
                default=False,
            ):
                click.echo("Aborted.")
                return

        click.echo(
            f"🧹 Removing stack '{stack_name}' containers for stage '{stage_name}'..."
        )
        _run(
            [*context["base_cmd"], "rm", "-s", "-f", *definition["services"]],
            cwd=context["compose_dir"],
            env=stack_env(context, definition),
        )

        if volumes and definition["volumes"]:
            project_name = context_value(context, "COMPOSE_PROJECT_NAME")
            if not project_name:
                raise click.ClickException(
                    f"COMPOSE_PROJECT_NAME is not set for stage '{stage_name}'; "
                    "refusing to select volumes"
                )

            volume_names = []
            for volume in definition["volumes"]:
                result = subprocess.run(
                    [
                        "docker",
                        "volume",
                        "ls",
                        "-q",
                        "--filter",
                        f"label=com.docker.compose.project={project_name}",
                        "--filter",
                        f"label=com.docker.compose.volume={volume}",
                    ],
                    capture_output=True,
                    text=True,
                    env=context["env"],
                )
                if result.returncode:
                    raise click.exceptions.Exit(result.returncode)
                volume_names.extend(result.stdout.split())

            if volume_names:
                _run(
                    ["docker", "volume", "rm", *volume_names],
                    cwd=context["compose_dir"],
                    env=context["env"],
                )
            else:
                click.echo("   No matching stack volumes found.")

        if secrets:
            for relative_path in definition["secrets"]:
                path = (context["app_root"] / relative_path).resolve()
                if not path.is_relative_to(context["app_root"].resolve()):
                    raise click.ClickException(
                        f"Secret path escapes the application root: {relative_path}"
                    )
                if path.exists():
                    path.unlink()
                    click.echo(f"   Deleted {relative_path}")

    @stack.command("configure")
    @click.argument("stage_name")
    @click.argument("stack_name")
    def stack_configure(stage_name: str, stack_name: str):
        """Configure a stack's app integration from a Bench environment."""
        definition = _get_stack(_load_registry(get_app_root()), stack_name)
        hook = definition.get("configure")
        if not hook:
            click.echo(f"Stack '{stack_name}' needs no app configuration.")
            return

        if importlib.util.find_spec("frappe") is None:
            raise click.ClickException(
                "This command needs the Bench/Frappe environment. Run it inside "
                f"the DevContainer:\n"
                f"  bench ops stack configure {stage_name} {stack_name}"
            )

        context = stack_context(stage_name)
        missing_secrets = [
            path
            for path in definition["secrets"]
            if not (context["app_root"] / path).is_file()
        ]
        if missing_secrets and definition.get("configure_requires_secrets"):
            raise click.ClickException(
                f"Secrets for stack '{stack_name}' are missing. Start or prepare "
                "the stack on the host first."
            )

        values = hook_values(context, stage_name)
        click.echo(
            f"🔧 Configuring stack '{stack_name}' for stage '{stage_name}' "
            f"on site '{values['site']}'..."
        )
        _run_hook(hook, app_root=context["app_root"], values=values)

    return stack
