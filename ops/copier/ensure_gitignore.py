#!/usr/bin/env python3
"""Copier Task: Ensure the project has a .gitignore with the template's entries.

The template repo's own .gitignore is excluded from rendering (copier matches
_exclude against the rendered name, so a .gitignore.jinja would be dropped too).
Creates the file if missing, otherwise appends only the entries it lacks --
user edits are kept, and the task is safe to re-run on `copier update`.

Usage: python3 ensure_gitignore.py <project_root> <app_name> <feature_mkdocs>
"""

import sys
from pathlib import Path


def wanted_entries(app_name: str, mkdocs: bool) -> list[tuple[str, list[str]]]:
    sections = [
        # no bare build/ or dist/: that would also hide ops/build/
        ("", [".DS_Store", "*.pyc", "*.egg-info", "*.swp", "tags", "__pycache__/", "node_modules/"]),
        ("# host venv for the ops CLI (ops/scripts/install_ops.sh)", [".venv/"]),
        ("# js/css bundles written by 'bench build'", [f"{app_name}/public/dist/"]),
    ]
    if mkdocs:
        sections.append((
            "# mkdocs: build output and images copied in by 'bench mkdocs-build'",
            [f"{app_name}/mkdocs/dist/", f"{app_name}/mkdocs/docs/img/public_doc_assets/"],
        ))
    return sections


def main():
    if len(sys.argv) < 4:
        print("Usage: ensure_gitignore.py <project_root> <app_name> <feature_mkdocs>")
        sys.exit(1)

    gitignore = Path(sys.argv[1]) / ".gitignore"
    app_name = sys.argv[2]
    mkdocs = sys.argv[3].lower() == "true"

    existing = gitignore.read_text().splitlines() if gitignore.exists() else []
    present = {line.strip() for line in existing}

    blocks = []
    for comment, entries in wanted_entries(app_name, mkdocs):
        missing = [e for e in entries if e not in present]
        if missing:
            blocks.append(([comment] if comment else []) + missing)

    if not blocks:
        return

    lines = list(existing)
    for block in blocks:
        if lines and lines[-1].strip():
            lines.append("")
        lines.extend(block)
    gitignore.write_text("\n".join(lines) + "\n")
    added = sum(1 for b in blocks for line in b if not line.startswith("#"))
    print(f"[gitignore] {'Updated' if existing else 'Created'} .gitignore ({added} entries)")


if __name__ == "__main__":
    main()
