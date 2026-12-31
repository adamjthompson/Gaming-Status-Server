"""Print one version's entry from the changelog, as its release notes.

    python scripts/changelog_entry.py 1.0.1
"""

import sys
from pathlib import Path

CHANGELOG = Path(__file__).parent.parent / "gaming_status_server" / "CHANGELOG.md"


def entry(version: str, changelog: str) -> str:
    """The text below "## <version>", up to the next version. Empty if the
    version isn't there or has no text."""
    lines = changelog.splitlines()
    try:
        start = lines.index(f"## {version}") + 1
    except ValueError:
        return ""
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("## ")), len(lines))
    return "\n".join(lines[start:end]).strip()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    notes = entry(sys.argv[1], CHANGELOG.read_text(encoding="utf-8"))
    if not notes:
        sys.exit(f"CHANGELOG.md has no entry for {sys.argv[1]}.")
    print(notes)
