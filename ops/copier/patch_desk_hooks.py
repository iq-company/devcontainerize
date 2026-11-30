#!/usr/bin/env python3
"""Copier Task: Wire desk hooks (site defaults, navigation, desk trim) into hooks.py.

Adds ``after_migrate``, ``extend_bootinfo`` and ``app_include_js`` entries for the
desk-customisation files that every devcontainerize app ships.  Runs on every
``copier copy`` / ``copier update``; each entry is added only when it is not already
present (idempotent).

Usage: python3 patch_desk_hooks.py <app_name>
"""

import re
import sys
from pathlib import Path


ENTRIES = [
    ("after_migrate", "{app}.setup.site_defaults.apply_site_defaults"),
    ("extend_bootinfo", "{app}.setup.navigation.trim_bootinfo"),
    ("app_include_js", "/assets/{app}/js/desk_trim.js"),
]


def ensure_entry(content: str, hook: str, entry: str) -> tuple[str, bool]:
    """Make sure *entry* appears under *hook*.  Returns ``(text, changed)``."""
    if entry in content:
        return content, False

    # 1) Hook exists as a list — append inside the brackets.
    list_re = re.compile(
        rf"^({hook}\s*=\s*\[)(.*?)(\])", re.MULTILINE | re.DOTALL
    )
    m = list_re.search(content)
    if m:
        # Detect indentation from existing entries (default: one tab)
        indent_match = re.search(r'\n([ \t]+)["\']', m.group(2))
        indent = indent_match.group(1) if indent_match else "    "
        inside = m.group(2).rstrip()
        sep = "," if inside and not inside.endswith(",") else ""
        replacement = f'{m.group(1)}{inside}{sep}\n{indent}"{entry}",\n{m.group(3)}'
        return content[: m.start()] + replacement + content[m.end() :], True

    # 2) Hook exists as a bare string — convert to a list.
    str_re = re.compile(rf'^({hook}\s*=\s*)["\'](.+?)["\']', re.MULTILINE)
    m = str_re.search(content)
    if m:
        old = m.group(2)
        replacement = f'{m.group(1)}[\n    "{old}",\n    "{entry}",\n]'
        return content[: m.start()] + replacement + content[m.end() :], True

    # 3) Hook not present at all — insert a new definition before the ops_hooks import
    #    (or at the end of the file when that import does not exist yet).
    block = f'\n{hook} = ["{entry}"]\n'

    ops_re = re.search(
        r"\n(# Import operations hooks.*\nfrom .+\.ops_hooks import \*\n?)", content
    )
    if ops_re:
        return content[: ops_re.start()] + block + content[ops_re.start() :], True

    if not content.endswith("\n"):
        content += "\n"
    return content + block, True


def main():
    if len(sys.argv) < 2:
        print("Usage: patch_desk_hooks.py <app_name>")
        sys.exit(1)

    app_name = sys.argv[1]
    hooks_path = Path(app_name) / "hooks.py"

    if not hooks_path.exists():
        print(f"[skip] {hooks_path} does not exist")
        return

    content = hooks_path.read_text()
    changed = False

    for hook, entry_tpl in ENTRIES:
        entry = entry_tpl.format(app=app_name)
        content, was_changed = ensure_entry(content, hook, entry)
        changed = changed or was_changed

    if changed:
        hooks_path.write_text(content)
        print(f"[patch] Wired desk hooks in {hooks_path}")
    else:
        print(f"[ok] Desk hooks already present in {hooks_path}")


if __name__ == "__main__":
    main()
