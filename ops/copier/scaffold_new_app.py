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


def ensure_dock(app_dir: Path, app_name: str, project_name: str) -> None:
    """Ship a `Dock` for the app's module (v16+): it is the app's only way onto the desk rail.

    The entry opens the module's sidebar, which frappe computes from the module's content until
    the app ships a `Sidebar` of its own. Skipped when the app already has a dock or more than
    one module, where the right entries are the app's call.
    """
    if (app_dir / "dock").exists():
        return

    modules_txt = app_dir / "modules.txt"
    modules = [line.strip() for line in modules_txt.read_text().splitlines() if line.strip()] if modules_txt.exists() else []
    if len(modules) != 1:
        return

    import json
    from datetime import datetime

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")
    dock_dir = app_dir / "dock" / app_name
    dock_dir.mkdir(parents=True, exist_ok=True)
    (dock_dir / f"{app_name}.json").write_text(json.dumps({
        "app": app_name,
        "creation": now,
        "docstatus": 0,
        "doctype": "Dock",
        "idx": 0,
        "items": [{
            "added": 0,
            "hidden": 0,
            "icon": "layout-grid",
            "link_to": modules[0],
            "link_type": "Sidebar",
            "title": project_name,
        }],
        "modified": now,
        "modified_by": "Administrator",
        "name": app_name,
        "owner": "Administrator",
        "standard": 1,
        "user": "",
    }, indent=1) + "\n")
    print(f"[scaffold] Created dock {dock_dir.relative_to(app_dir.parent)}/{app_name}.json")


GLYPHS_5X7 = {
    "A": "01110 10001 10001 11111 10001 10001 10001",
    "B": "11110 10001 10001 11110 10001 10001 11110",
    "C": "01110 10001 10000 10000 10000 10001 01110",
    "D": "11100 10010 10001 10001 10001 10010 11100",
    "E": "11111 10000 10000 11110 10000 10000 11111",
    "F": "11111 10000 10000 11110 10000 10000 10000",
    "G": "01110 10001 10000 10111 10001 10001 01111",
    "H": "10001 10001 10001 11111 10001 10001 10001",
    "I": "01110 00100 00100 00100 00100 00100 01110",
    "J": "00111 00010 00010 00010 00010 10010 01100",
    "K": "10001 10010 10100 11000 10100 10010 10001",
    "L": "10000 10000 10000 10000 10000 10000 11111",
    "M": "10001 11011 10101 10101 10001 10001 10001",
    "N": "10001 10001 11001 10101 10011 10001 10001",
    "O": "01110 10001 10001 10001 10001 10001 01110",
    "P": "11110 10001 10001 11110 10000 10000 10000",
    "Q": "01110 10001 10001 10001 10101 10010 01101",
    "R": "11110 10001 10001 11110 10100 10010 10001",
    "S": "01111 10000 10000 01110 00001 00001 11110",
    "T": "11111 00100 00100 00100 00100 00100 00100",
    "U": "10001 10001 10001 10001 10001 10001 01110",
    "V": "10001 10001 10001 10001 10001 01010 00100",
    "W": "10001 10001 10001 10101 10101 10101 01010",
    "X": "10001 10001 01010 00100 01010 10001 10001",
    "Y": "10001 10001 10001 01010 00100 00100 00100",
    "Z": "11111 00001 00010 00100 01000 10000 11111",
    "0": "01110 10001 10011 10101 11001 10001 01110",
    "1": "00100 01100 00100 00100 00100 00100 01110",
    "2": "01110 10001 00001 00010 00100 01000 11111",
    "3": "11111 00010 00100 00010 00001 10001 01110",
    "4": "00010 00110 01010 10010 11111 00010 00010",
    "5": "11111 10000 11110 00001 00001 10001 01110",
    "6": "00110 01000 10000 11110 10001 10001 01110",
    "7": "11111 00001 00010 00100 01000 01000 01000",
    "8": "01110 10001 10001 01110 10001 10001 01110",
    "9": "01110 10001 10001 01111 00001 00010 01100",
}


def logo_initial(project_name: str, app_name: str) -> str:
    return (project_name.strip()[:1] or app_name[:1]).upper()


def logo_png(initial: str, size: int = 128) -> bytes:
    """The SVG logo as a PNG, for mail clients that do not render SVG.

    Pure Python, because copier tasks run without Pillow: the letter comes from a 5x7 bitmap
    font, and an initial the font lacks leaves the tile plain.
    """
    import struct
    import zlib

    background, foreground = (0x24, 0x90, 0xEF), (0xFF, 0xFF, 0xFF)
    radius = size * 14 / 64
    glyph = GLYPHS_5X7.get(initial, "").split()
    cell = size // 12
    left, top = (size - 5 * cell) // 2, (size - 7 * cell) // 2
    samples = 4

    rows = []
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            covered = 0
            for sy in range(samples):
                for sx in range(samples):
                    px, py = x + (sx + 0.5) / samples, y + (sy + 0.5) / samples
                    dx = max(radius - px, 0, px - (size - radius))
                    dy = max(radius - py, 0, py - (size - radius))
                    covered += dx * dx + dy * dy <= radius * radius
            column, line = (x - left) // cell, (y - top) // cell
            lit = bool(glyph) and 0 <= column < 5 and 0 <= line < 7 and glyph[line][column] == "1"
            row += bytes(foreground if lit else background)
            row.append(round(255 * covered / samples**2))
        rows.append(bytes(row))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"".join(rows), 9))
        + chunk(b"IEND", b"")
    )


def ensure_logo_png(app_dir: Path, app_name: str, project_name: str) -> None:
    """Ship `public/logo.png`: site_defaults puts it into the header of the account mails."""
    public_dir = app_dir / "public"
    logo = public_dir / "logo.png"
    if not public_dir.is_dir() or logo.exists():
        return

    logo.write_bytes(logo_png(logo_initial(project_name, app_name)))
    print(f"[scaffold] Created {logo}")


def desk_hooks(app_name: str) -> str:
    """Hooks for site defaults, navigation trimming and desk JS — always enabled."""
    return (
        f'\n'
        f'# Site defaults: favicon, brand, account mails, default app, first day of week, time zone, email link login.\n'
        f'# Applied once on first migrate; see {app_name}.setup.site_defaults.\n'
        f'after_migrate = ["{app_name}.setup.site_defaults.apply_site_defaults"]\n'
        f'\n'
        f'# Remove Flow from the desk (via boot payload) for all users.\n'
        f'extend_bootinfo = ["{app_name}.setup.navigation.trim_bootinfo"]\n'
        f'\n'
        f'# Client JS: hides "All apps", "Help" from sidebar; relabels dock logo.\n'
        f'app_include_js = ["/assets/{app_name}/js/desk_trim.js"]\n'
    )


def desk_scope_hooks(app_name: str) -> str:
    """Additional hooks when module whitelist is enabled."""
    return (
        f'\n'
        f'# Desk scope: users without an exempt role see only these modules in the desk.\n'
        f'# Additive across the apps of a site; see {app_name}.setup.desk_scope.\n'
        f'desk_module_whitelist = ["{app_name}"]\n'
        f'# desk_scope_exempt_roles = []  # System Manager is always exempt\n'
        f'\n'
        f'after_install = ["{app_name}.setup.desk_scope.sync_desk_scope"]\n'
        f'after_migrate = after_migrate + ["{app_name}.setup.desk_scope.sync_desk_scope"]\n'
        f'\n'
        f'doc_events = {{\n'
        f'    "User": {{"before_validate": "{app_name}.setup.desk_scope.on_user_update"}},\n'
        f'}}\n'
    )


def main():
    if len(sys.argv) < 4:
        print("Usage: scaffold_new_app.py <app_name> <project_name> <author_name> [feature_desk_scope]")
        sys.exit(1)

    app_name = sys.argv[1]
    project_name = sys.argv[2]
    author_name = sys.argv[3]
    desk_scope = len(sys.argv) > 4 and sys.argv[4].lower() == "true"

    app_dir = Path(app_name)

    # copier creates the directory even when the desk scope files are switched off
    setup_dir = app_dir / "setup"
    if setup_dir.is_dir() and not any(setup_dir.iterdir()):
        setup_dir.rmdir()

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
        ensure_dock(app_dir, app_name, project_name)
        ensure_logo_png(app_dir, app_name, project_name)
        hooks_py = app_dir / "hooks.py"
        if desk_scope and hooks_py.exists() and "desk_module_whitelist" not in hooks_py.read_text():
            print(f"[hint] feature_desk_scope is on, but {hooks_py} does not wire it yet. Add:")
            print(desk_scope_hooks(app_name))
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
        + desk_hooks(app_name)
        + (desk_scope_hooks(app_name) if desk_scope else "")
    )
    ensure_dock(app_dir, app_name, project_name)

    # {app_name}/public/logo.svg — referenced by add_to_apps_screen
    initial = logo_initial(project_name, app_name)
    (app_dir / "public" / "logo.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        '<rect width="64" height="64" rx="14" fill="#2490ef"/>'
        '<text x="32" y="43" font-family="Inter, Arial, sans-serif" font-size="32" '
        f'font-weight="600" fill="#fff" text-anchor="middle">{initial}</text>'
        '</svg>\n'
    )
    ensure_logo_png(app_dir, app_name, project_name)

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
