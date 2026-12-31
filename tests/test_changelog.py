"""The changelog entry that becomes a version's GitHub release."""

import importlib.util
from pathlib import Path

import gss

SCRIPT = Path(__file__).parent.parent / "scripts" / "changelog_entry.py"
spec = importlib.util.spec_from_file_location("changelog_entry", SCRIPT)
changelog_entry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(changelog_entry)

SAMPLE = "# Changelog\n\n## 1.0.10\n\nNew.\n\n- **One.**\n\n## 1.0.1\n\nOld.\n\n## 1.0.0\n"


def test_only_that_versions_entry():
    assert changelog_entry.entry("1.0.10", SAMPLE) == "New.\n\n- **One.**"
    assert changelog_entry.entry("1.0.1", SAMPLE) == "Old."


def test_missing_or_empty_entry():
    assert changelog_entry.entry("1.0", SAMPLE) == ""
    assert changelog_entry.entry("1.0.0", SAMPLE) == ""


def test_the_current_version_has_an_entry():
    # Without one, the release after the build would have no notes.
    assert changelog_entry.entry(gss.__version__, changelog_entry.CHANGELOG.read_text(encoding="utf-8"))
