"""
Command runners for local and remote (SSH) execution.

The update orchestrator in ops_update.py does not know whether it talks to the
local Docker daemon or to one on a deploy node. It calls ctx.run() and gets a
subprocess.CompletedProcess back either way.

Why SSH and not DOCKER_HOST=ssh://:
    With DOCKER_HOST, the compose files and every `env_file:` they reference are
    read on the *client*. The stage env file (with its passwords) would have to
    sit on every workstation that deploys. Running compose on the node keeps the
    secrets on the node.

Why not a merged compose file:
    `docker compose config` cannot resolve `include: compose.${DBMS}.yml` without
    interpolation, and interpolating bakes either the secrets or the `:-default`
    fallbacks into the output. Uploading ops/compose/ verbatim keeps the relative
    `../env/...` paths valid and leaves nothing to resolve twice.
"""

import os
import shlex
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

# Only these reach the remote shell. The local process env holds a lot more
# (SSH_AUTH_SOCK, VIRTUAL_ENV, tokens from the CI) and none of it belongs on a
# node that serves the public internet.
REMOTE_ENV_ALLOWLIST = (
    "IQ_IMAGE",
    "IQ_IMAGE_TAG",
    "IQ_PROXY_IMAGE",
    "IQ_PROXY_IMAGE_TAG",
    "COMPOSE_PROFILES",
    "STAGE_ENV_FILE",
    "ROLLBACK_TAG",
    "IQ_UPDATE_SITES",
)


class LocalRunner:
    """Runs commands on this machine. The behaviour ops had before deploy existed."""

    is_remote = False
    label = "local"

    def __init__(self, work_dir: Path = None):
        self.work_dir = Path(work_dir) if work_dir else None

    def run(self, cmd, capture=False, env=None, cwd=None, input=None):
        return subprocess.run(
            cmd,
            cwd=str(cwd or self.work_dir) if (cwd or self.work_dir) else None,
            env=env,
            capture_output=capture,
            text=True if capture else None,
            input=input,
        )

    def path_exists(self, path) -> bool:
        return Path(path).exists()

    def read_file(self, path) -> str:
        p = Path(path)
        return p.read_text() if p.is_file() else ""

    def write_file(self, path, content: str, mode: int = 0o644):
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        p.chmod(mode)

    def makedirs(self, path, mode: int = 0o755):
        Path(path).mkdir(parents=True, exist_ok=True, mode=mode)


class RemoteRunner:
    """Runs commands on a deploy node over SSH.

    One ControlMaster connection is shared by every call. A deploy makes a few
    dozen round trips; without multiplexing each one pays the TCP and crypto
    handshake again, which over a tailnet is most of the wall clock time.
    """

    is_remote = True

    def __init__(self, host: str, work_dir: str, control_dir: str = None):
        self.host = host
        self.work_dir = str(work_dir)
        self.label = host
        self._control_dir = control_dir or tempfile.mkdtemp(prefix="ops-ssh-")
        self._control_path = str(Path(self._control_dir) / "cm-%C")
        self._master_started = False

    # ── SSH plumbing ────────────────────────────────────────────────

    def _ssh_base(self) -> list:
        return [
            "ssh",
            "-o", "BatchMode=yes",
            "-o", "ControlMaster=auto",
            "-o", f"ControlPath={self._control_path}",
            "-o", "ControlPersist=60s",
            self.host,
        ]

    def ssh_argv(self, remote_command: str) -> list:
        """argv for one remote shell command. Public so callers can build pipelines."""
        return self._ssh_base() + [remote_command]

    def _wrap(self, cmd, env=None, cwd=None) -> str:
        """Turn argv plus env into a single shell command for the remote side."""
        parts = []
        work_dir = cwd or self.work_dir
        if work_dir:
            parts.append(f"cd {shlex.quote(str(work_dir))}")

        assignments = []
        for key in REMOTE_ENV_ALLOWLIST:
            value = (env or {}).get(key)
            if value:
                assignments.append(f"{key}={shlex.quote(str(value))}")

        command = cmd if isinstance(cmd, str) else shlex.join(str(c) for c in cmd)
        if assignments:
            command = "env " + " ".join(assignments) + " " + command
        parts.append(command)
        return " && ".join(parts)

    # ── Runner interface ────────────────────────────────────────────

    def run(self, cmd, capture=False, env=None, cwd=None, input=None):
        argv = self.ssh_argv(self._wrap(cmd, env=env, cwd=cwd))
        return subprocess.run(
            argv,
            capture_output=capture,
            text=True if (capture or input is not None) else None,
            input=input,
        )

    def path_exists(self, path) -> bool:
        result = self.run(["test", "-e", str(path)], capture=True, cwd="/")
        return result.returncode == 0

    def read_file(self, path) -> str:
        result = self.run(["cat", str(path)], capture=True, cwd="/")
        return result.stdout if result.returncode == 0 else ""

    def write_file(self, path, content: str, mode: int = 0o644):
        """Write via stdin, so the content never shows up in a process list."""
        target = PurePosixPath(str(path))
        remote = (
            f"mkdir -p {shlex.quote(str(target.parent))} && "
            f"cat > {shlex.quote(str(target))} && "
            f"chmod {mode:o} {shlex.quote(str(target))}"
        )
        result = subprocess.run(
            self.ssh_argv(remote), input=content, text=True, capture_output=True
        )
        if result.returncode != 0:
            raise RuntimeError(f"write_file {path}: {result.stderr.strip()}")

    def makedirs(self, path, mode: int = 0o755):
        result = self.run(
            ["mkdir", "-p", "-m", f"{mode:o}", str(path)], capture=True, cwd="/"
        )
        if result.returncode != 0:
            raise RuntimeError(f"mkdir {path}: {result.stderr.strip()}")

    # ── Transfers ───────────────────────────────────────────────────

    def upload_dir(self, local_dir: Path, remote_dir: str, excludes=()) -> None:
        """Copy a directory with tar over SSH.

        Not rsync: MicroOS ships without it, and installing it on a transactional
        system costs a reboot. tar is in the base image.

        The upload goes to <remote_dir>.new and is swapped in afterwards, so a
        broken connection cannot leave a half-written compose directory behind.
        """
        local_dir = Path(local_dir)
        if not local_dir.is_dir():
            raise RuntimeError(f"{local_dir} is not a directory")

        target = PurePosixPath(remote_dir)
        staging = f"{target}.new"
        tar_cmd = ["tar", "-C", str(local_dir.parent), "-cf", "-"]
        for pattern in excludes:
            tar_cmd.append(f"--exclude={pattern}")
        tar_cmd.append(local_dir.name)

        remote = (
            f"rm -rf {shlex.quote(staging)} && "
            f"mkdir -p {shlex.quote(staging)} && "
            f"tar -C {shlex.quote(staging)} -xf - --strip-components=1"
        )

        packer = subprocess.Popen(tar_cmd, stdout=subprocess.PIPE)
        try:
            receiver = subprocess.run(
                self.ssh_argv(remote), stdin=packer.stdout, capture_output=True, text=True
            )
        finally:
            if packer.stdout:
                packer.stdout.close()
            packer.wait()

        if packer.returncode != 0 or receiver.returncode != 0:
            raise RuntimeError(f"upload {local_dir.name}: {receiver.stderr.strip()}")

        swap = self.run(
            [
                "sh", "-c",
                f"rm -rf {shlex.quote(str(target))}.old && "
                f"if [ -e {shlex.quote(str(target))} ]; then "
                f"mv {shlex.quote(str(target))} {shlex.quote(str(target))}.old; fi && "
                f"mv {shlex.quote(staging)} {shlex.quote(str(target))} && "
                f"rm -rf {shlex.quote(str(target))}.old",
            ],
            capture=True,
            cwd="/",
        )
        if swap.returncode != 0:
            raise RuntimeError(f"activate {target}: {swap.stderr.strip()}")

    def upload_file(self, local_file: Path, remote_file: str, mode: int = 0o644) -> None:
        self.write_file(remote_file, Path(local_file).read_text(), mode=mode)

    # ── Images ──────────────────────────────────────────────────────

    def image_id(self, ref: str) -> str:
        result = self.run(
            ["docker", "image", "inspect", ref, "--format", "{{.Id}}"],
            capture=True,
            cwd="/",
        )
        return result.stdout.strip() if result.returncode == 0 else ""

    def has_command(self, name: str) -> bool:
        result = self.run(["sh", "-c", f"command -v {shlex.quote(name)}"], capture=True, cwd="/")
        return result.returncode == 0

    def send_image(self, ref: str, echo=print) -> bool:
        """Stream one image to the node: docker save | zstd | ssh | docker load.

        Compression happens in flight, nothing is written to disk on either side.
        zstd is roughly three times faster than gzip at a similar ratio for
        container layers; gzip is the fallback because it is everywhere.
        """
        if self.has_command("zstd") and _local_has_command("zstd"):
            compress, decompress = ["zstd", "-3", "-T0"], "zstd -d"
        else:
            compress, decompress = ["gzip", "-1"], "gzip -d"
            echo("   zstd not available on both ends, falling back to gzip")

        echo(f"   {ref} → {self.host}")
        saver = subprocess.Popen(["docker", "save", ref], stdout=subprocess.PIPE)
        packer = subprocess.Popen(compress, stdin=saver.stdout, stdout=subprocess.PIPE)
        if saver.stdout:
            saver.stdout.close()

        loader = subprocess.run(
            self.ssh_argv(f"{decompress} | docker load"),
            stdin=packer.stdout,
            capture_output=True,
            text=True,
        )
        if packer.stdout:
            packer.stdout.close()
        packer.wait()
        saver.wait()

        if saver.returncode != 0 or packer.returncode != 0 or loader.returncode != 0:
            echo(f"   failed: {loader.stderr.strip() or 'docker save/load error'}")
            return False
        return True


def local_image_id(ref: str) -> str:
    """Image ID of a local image, empty if it is not there.

    Lives here and not in ops.py because that file is a copier template: a Go
    format string like {{.Id}} would be eaten by Jinja at render time.
    """
    result = subprocess.run(
        ["docker", "image", "inspect", ref, "--format", "{{.Id}}"],
        capture_output=True,
        text=True,
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def _local_has_command(name: str) -> bool:
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        if directory and (Path(directory) / name).exists():
            return True
    return False


def make_runner(deploy: dict, local_work_dir: Path):
    """LocalRunner for a stage without a deploy block, RemoteRunner otherwise."""
    if not deploy or not deploy.get("host"):
        return LocalRunner(local_work_dir)
    path = deploy.get("path")
    if not path:
        raise RuntimeError("deploy.host is set but deploy.path is missing")
    return RemoteRunner(deploy["host"], str(PurePosixPath(path) / "compose"))
