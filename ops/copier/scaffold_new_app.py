#!/usr/bin/env python3
"""Copier Task: Scaffold a minimal Frappe app if none exists.

Auto-detects whether the target directory already contains a Frappe app
by checking for indicator files (__init__.py, hooks.py, pyproject.toml, setup.py).
If any exist, the script skips silently — safe for copier update.

The scaffold matches the structure that `bench new-app` creates (Frappe v15+),
so all downstream tooling (bench, pip install, Docker build) works unchanged.

Usage: python3 scaffold_new_app.py <app_name> <project_name> <author_name>
"""

import os
import re
import subprocess
import sys
from pathlib import Path


def scrub_module_name(value: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", value.strip().lower()).strip("_")


def is_empty_module_dir(path: Path) -> bool:
    if not path.exists():
        return True

    allowed = {"__init__.py", "__pycache__"}
    return all(child.name in allowed for child in path.iterdir())


def ensure_default_module(app_dir: Path, app_name: str, project_name: str) -> None:
    """Ensure minimal scaffolded apps contain an importable default module."""
    modules_txt = app_dir / "modules.txt"
    if not modules_txt.exists():
        return

    module_dir = app_dir / app_name
    lines = [line.strip() for line in modules_txt.read_text().splitlines() if line.strip()]

    if app_name in lines:
        module_dir.mkdir(parents=True, exist_ok=True)
        (module_dir / "__init__.py").touch()
        return

    current_module = lines[0] if len(lines) == 1 else ""
    old_module_dir = app_dir / scrub_module_name(current_module)
    if len(lines) == 1 and current_module != app_name and is_empty_module_dir(old_module_dir):
        modules_txt.write_text(f"{app_name}\n")
        module_dir.mkdir(parents=True, exist_ok=True)
        (module_dir / "__init__.py").touch()
        print(f"[patch] Replaced scaffold module '{current_module}' with '{app_name}'")


def main():
    if len(sys.argv) < 4:
        print("Usage: scaffold_new_app.py <app_name> <project_name> <author_name>")
        sys.exit(1)

    app_name = sys.argv[1]
    project_name = sys.argv[2]
    author_name = sys.argv[3]

    app_dir = Path(app_name)

    indicators = [
        app_dir / "__init__.py",
        app_dir / "hooks.py",
        Path("pyproject.toml"),
        Path("setup.py"),
        Path("setup.cfg"),
    ]

    if any(f.exists() for f in indicators):
        found = [str(f) for f in indicators if f.exists()]
        ensure_default_module(app_dir, app_name, project_name)
        print(f"[skip] App already exists (found: {', '.join(found)})")
        return

    print(f"[scaffold] Creating new Frappe app '{app_name}' ...")

    app_dir.mkdir(parents=True, exist_ok=True)
    module_dir = app_dir / app_name
    module_dir.mkdir(parents=True, exist_ok=True)
    (app_dir / "public" / "css").mkdir(parents=True, exist_ok=True)
    (app_dir / "public" / "js").mkdir(parents=True, exist_ok=True)
    (app_dir / "templates" / "pages").mkdir(parents=True, exist_ok=True)
    (app_dir / "templates" / "includes").mkdir(parents=True, exist_ok=True)

    # {app_name}/__init__.py
    (app_dir / "__init__.py").write_text('__version__ = "0.0.1"\n')

    # {app_name}/modules.txt — entries are imported as {app_name}.{module_name}
    (app_dir / "modules.txt").write_text(f"{app_name}\n")

    # {app_name}/{app_name}/__init__.py — Frappe imports this module during setup
    (module_dir / "__init__.py").write_text("")

    # {app_name}/patches.txt
    (app_dir / "patches.txt").write_text("")

    # {app_name}/templates/__init__.py
    (app_dir / "templates" / "__init__.py").write_text("")

    # {app_name}/hooks.py — minimal, matches Frappe v15 boilerplate structure
    (app_dir / "hooks.py").write_text(
        f'app_name = "{app_name}"\n'
        f'app_title = "{project_name}"\n'
        f'app_publisher = "{author_name}"\n'
        f'app_description = "{project_name}"\n'
        f'app_email = ""\n'
        f'app_license = "MIT"\n'
        f'\n'
        f'# Shown on the apps screen (/apps, "All apps"); without it only Frappe is listed\n'
        f'add_to_apps_screen = [\n'
        f'    {{\n'
        f'        "name": app_name,\n'
        f'        "logo": "/assets/{app_name}/logo.svg",\n'
        f'        "title": app_title,\n'
        f'        "route": "/desk",\n'
        f'    }}\n'
        f']\n'
    )

    # {app_name}/public/logo.svg — referenced by add_to_apps_screen
    initial = (project_name.strip()[:1] or app_name[:1]).upper()
    (app_dir / "public" / "logo.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        '<rect width="64" height="64" rx="14" fill="#2490ef"/>'
        '<text x="32" y="43" font-family="Inter, Arial, sans-serif" font-size="32" '
        f'font-weight="600" fill="#fff" text-anchor="middle">{initial}</text>'
        '</svg>\n'
    )

    # pyproject.toml — compatible with bench + setuptools
    Path("pyproject.toml").write_text(
        f'[project]\n'
        f'name = "{app_name}"\n'
        f'authors = [\n'
        f'  {{ name = "{author_name}" }}\n'
        f']\n'
        f'description = "{project_name}"\n'
        f'requires-python = ">=3.10"\n'
        f'readme = "README.md"\n'
        f'dynamic = ["version"]\n'
        f'dependencies = [\n'
        f'  # "frappe~=15.0.0" # Installed and managed by bench.\n'
        f']\n'
        f'\n'
        f'[build-system]\n'
        f'requires = ["setuptools"]\n'
        f'build-backend = "setuptools.build_meta"\n'
        f'\n'
        f'[tool.setuptools]\n'
        f'packages = ["{app_name}"]\n'
        f'\n'
        f'[tool.setuptools.dynamic]\n'
        f'version = {{attr = "{app_name}.__version__"}}\n'
        f'\n'
        f'[tool.bench.dev-dependencies]\n'
        f'# package_name = "~=1.1.0"\n'
    )

    # setup.py — fallback for bench versions that call `python setup.py develop`
    setup_py_tmpl = """\
import re
from pathlib import Path
from setuptools import find_packages, setup

_version = re.search(
    r'__version__\\s*=\\s*[\"\\'](.+?)[\"\\']',
    Path("{app_name}/__init__.py").read_text(),
).group(1)

setup(
    name="{app_name}",
    version=_version,
    packages=find_packages(),
)
"""
    Path("setup.py").write_text(setup_py_tmpl.format(app_name=app_name))

    # requirements.txt — bench checks for this file
    Path("requirements.txt").write_text("# Frappe app dependencies\n")

    # package.json — bench needs this for `bench setup requirements --node`
    import json
    Path("package.json").write_text(json.dumps({
        "name": app_name,
        "private": True,
        "scripts": {
            "dev": "node esbuild --watch",
            "production": "node esbuild --production --run-build-command",
        },
        "dependencies": {},
        "devDependencies": {},
    }, indent=2) + "\n")

    print(f"[scaffold] Created Frappe app scaffold in '{app_name}/'")
    print(f"[scaffold] Created pyproject.toml + setup.py")

    # Bootstrap a venv so subsequent copier tasks (update_feature_skips.py) have pyyaml
    venv_dir = Path(".venv")
    if not venv_dir.exists():
        print("[scaffold] Creating Python venv ...")
        try:
            subprocess.run(
                [sys.executable, "-m", "venv", str(venv_dir)],
                check=True, capture_output=True,
            )
            venv_pip = venv_dir / "bin" / "pip"
            subprocess.run(
                [str(venv_pip), "install", "--quiet", "pyyaml"],
                check=True, capture_output=True,
            )
            print("[scaffold] Created .venv/ with pyyaml")

            # Install ops CLI + baker-cli into the fresh venv
            install_script = Path("ops") / "scripts" / "install_ops.sh"
            if install_script.exists():
                env = {
                    **os.environ,
                    "VIRTUAL_ENV": str(venv_dir.resolve()),
                    "PATH": f"{venv_dir.resolve() / 'bin'}:{os.environ.get('PATH', '')}",
                }
                subprocess.run(
                    ["bash", str(install_script), "--build"],
                    check=True, capture_output=True, env=env,
                )
                print("[scaffold] Installed ops CLI into .venv/")
        except Exception as e:
            print(f"[scaffold] Could not create venv: {e}")
            print("           Install manually: python3 -m venv .venv && .venv/bin/pip install pyyaml")


if __name__ == "__main__":
    main()
