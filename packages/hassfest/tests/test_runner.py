"""Test the hassfest runner."""

from dataclasses import replace
import json
from types import ModuleType
from typing import Literal
from unittest.mock import Mock

from hassfest.model import Config, Integration
from hassfest.runner import run
import pytest


@pytest.mark.parametrize(
    ("action", "returncode", "generated"),
    [("validate", 1, False), ("generate", 0, True)],
)
def test_fixable_errors(
    config: Config,
    action: Literal["validate", "generate"],
    returncode: int,
    generated: bool,
) -> None:
    """Fixable errors fail validation but allow generation using supplied plugins."""
    config = replace(config, action=action)
    integration_path = config.core_integrations_path / "test"
    integration_path.mkdir(parents=True)
    (integration_path / "manifest.json").write_text(
        json.dumps({"domain": "test", "name": "Test"})
    )

    def validate(integrations: dict[str, Integration], config: Config) -> None:
        """Report a fixable error from an external plugin."""
        integrations["test"].add_error("test_plugin", "Outdated data", fixable=True)

    plugin = ModuleType("test_plugin")
    plugin.validate = validate
    plugin.generate = generate = Mock()

    assert run(config, [plugin]) == returncode
    assert generate.called is generated


@pytest.mark.parametrize(
    ("github_actions", "expected"),
    [
        (
            "true",
            "::group::Warnings (1)\n"
            "\033[1mIntegration test:\033[0m\n"
            "\033[33mWarning:\033[0m test: [TEST_PLUGIN] Careful\n"
            "\n"
            "::endgroup::\n"
            "\033[1mGeneral errors:\033[0m\n"
            "::error title=hassfest::[TEST_PLUGIN] Line 1%0ALine 2\n"
            "\n"
            "\033[1mIntegration test:\033[0m\n"
            "::error title=hassfest::test: [TEST_PLUGIN] Use [%25key:a%25]\n"
            "\n",
        ),
        (
            "",
            "Integration test:\n"
            "* [WARNING] [TEST_PLUGIN] Careful\n"
            "\n"
            "General errors:\n"
            "* [ERROR] [TEST_PLUGIN] Line 1\nLine 2\n"
            "\n"
            "Integration test:\n"
            "* [ERROR] [TEST_PLUGIN] Use [%key:a%]\n"
            "\n",
        ),
    ],
)
def test_report(
    config: Config,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    github_actions: str,
    expected: str,
) -> None:
    """Errors come after warnings, and use workflow commands in GitHub Actions."""
    monkeypatch.setenv("GITHUB_ACTIONS", github_actions)
    monkeypatch.delenv("NO_COLOR", raising=False)
    integration_path = config.core_integrations_path / "test"
    integration_path.mkdir(parents=True)
    (integration_path / "manifest.json").write_text(
        json.dumps({"domain": "test", "name": "Test"})
    )

    def validate(integrations: dict[str, Integration], config: Config) -> None:
        """Report a warning and errors."""
        integrations["test"].add_warning("test_plugin", "Careful")
        integrations["test"].add_error("test_plugin", "Use [%key:a%]")
        config.add_error("test_plugin", "Line 1\nLine 2")

    plugin = ModuleType("test_plugin")
    plugin.validate = validate

    assert run(config, [plugin]) == 1
    assert capsys.readouterr().out.endswith(f"Invalid integrations: 1\n\n{expected}")


@pytest.mark.parametrize(
    ("no_color", "expected"),
    [
        ("", "* \033[31m[ERROR]\033[0m [TEST_PLUGIN] Broken\n"),
        ("1", "* [ERROR] [TEST_PLUGIN] Broken\n"),
    ],
)
def test_terminal_colors(
    config: Config,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    no_color: str,
    expected: str,
) -> None:
    """A terminal gets colors, unless NO_COLOR is set."""
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("NO_COLOR", no_color)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    config.core_integrations_path.mkdir(parents=True)

    def validate(integrations: dict[str, Integration], config: Config) -> None:
        """Report an error."""
        config.add_error("test_plugin", "Broken")

    plugin = ModuleType("test_plugin")
    plugin.validate = validate

    assert run(config, [plugin]) == 1
    assert expected in capsys.readouterr().out
