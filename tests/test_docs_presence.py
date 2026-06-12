"""Smoke tests confirming required documentation is present in README.md.

These guard Requirement 15 (Portability And Run Instructions):
- 15.1: written setup/run instructions for Ubuntu and CentOS.
- 15.2: written instructions for installing the local tooling required for
  advanced data collection (Playwright + browser binary).
"""

from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
README_PATH = REPO_ROOT / "README.md"


@pytest.fixture(scope="module")
def readme_text() -> str:
    assert README_PATH.is_file(), f"README.md not found at {README_PATH}"
    return README_PATH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def readme_lower(readme_text: str) -> str:
    return readme_text.lower()


def test_readme_exists():
    """README.md must exist at the repository root."""
    assert README_PATH.is_file(), f"README.md not found at {README_PATH}"


def test_readme_has_ubuntu_setup_instructions(readme_text: str, readme_lower: str):
    """Req 15.1: README provides Ubuntu setup/run instructions."""
    assert "### Ubuntu" in readme_text, (
        "README is missing the '### Ubuntu' setup/run section"
    )
    # The Ubuntu section should reference its package manager so it is real
    # setup guidance, not just a bare heading.
    assert "apt" in readme_lower, (
        "Ubuntu section should include apt-based prerequisite instructions"
    )


def test_readme_has_centos_setup_instructions(readme_text: str, readme_lower: str):
    """Req 15.1: README provides CentOS setup/run instructions."""
    assert "### CentOS" in readme_text, (
        "README is missing the '### CentOS' setup/run section"
    )
    # The CentOS section should reference its package manager.
    assert "dnf" in readme_lower or "yum" in readme_lower, (
        "CentOS section should include dnf/yum-based prerequisite instructions"
    )


def test_readme_has_local_tooling_install_instructions(
    readme_text: str, readme_lower: str
):
    """Req 15.2: README documents installing local tooling for advanced collection."""
    assert "Installing local tooling for advanced collection" in readme_text, (
        "README is missing the 'Installing local tooling for advanced collection' "
        "section"
    )
    assert "playwright" in readme_lower, (
        "Local tooling section should mention Playwright"
    )
    assert "playwright install chromium" in readme_lower, (
        "Local tooling section should include the browser install command "
        "'python -m playwright install chromium'"
    )
