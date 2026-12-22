"""Print the notes for a GitHub release: where to get it, then the CHANGELOG section.

    python .github/scripts/release_notes.py 1.16.0 > notes.md
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def changelog_section(version: str) -> str:
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    found = re.search(
        rf"^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## \[|\Z)", text, re.M | re.S
    )
    return unwrap(found.group(1).strip()) if found else ""


def unwrap(text: str) -> str:
    """Join the CHANGELOG's hard-wrapped lines: GitHub shows each one as a break.

    A table keeps its lines: joined together, its rows are no table any more.
    """
    lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        continues = (
            lines
            and lines[-1].strip()
            and stripped
            and not re.match(r"(-|\*|#+|\d+\.)\s|\|", stripped)
            and not lines[-1].lstrip().startswith("|")
        )
        if continues:
            lines[-1] = lines[-1].rstrip() + " " + stripped
        else:
            lines.append(line)
    return "\n".join(lines)


def main() -> int:
    version = sys.argv[1]
    sys.stdout.reconfigure(encoding="utf-8")
    print(f"""## Download

- **Windows:** the installer from https://sitekeeper.em-production.eu/download
- **Mac with Apple Silicon** (M1 or newer; *About This Mac* says "Chip: Apple M…"): `Sitekeeper-{version}-macOS-AppleSilicon.dmg` below. There is no build for Intel Macs; the last one is 1.16.2.

### Opening it on a Mac for the first time

The Mac app is not signed with an Apple developer certificate, so macOS stops it the first time:

1. Open the disk image and drag **Sitekeeper** into **Applications**.
2. Open Sitekeeper from Applications. macOS says it cannot check it - click **Done**.
3. Open **System Settings ▸ Privacy & Security**, scroll down to Sitekeeper and click **Open Anyway**, then confirm.

Or run this once in Terminal instead: `xattr -dr com.apple.quarantine /Applications/Sitekeeper.app`

On a Mac, Sitekeeper always asks for a master password and has no SQL Server console or WinSCP import. From 1.17.1 on it updates itself.

{changelog_section(version)}
""")
    return 0


if __name__ == "__main__":
    sys.exit(main())
