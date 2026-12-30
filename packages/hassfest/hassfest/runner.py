"""Execute hassfest plugins and report validation results."""

from collections.abc import Sequence
from operator import attrgetter
import os
import sys
from time import monotonic
from types import ModuleType

from .model import Config, Error, Integration

_BOLD = "1"
_RED = "31"
_YELLOW = "33"


def run(config: Config, plugins: Sequence[ModuleType]) -> int:
    """Validate integrations and generate files using the supplied plugins."""
    if config.specific_integrations:
        integrations = {}

        for int_path in config.specific_integrations:
            integration = Integration(int_path, config)
            integration.load_manifest()
            integrations[integration.domain] = integration

    else:
        integrations = Integration.load_dir(config.core_integrations_path, config)

    for plugin in plugins:
        plugin_name = plugin.__name__.rsplit(".", maxsplit=1)[-1]
        try:
            start = monotonic()
            print(f"Validating {plugin_name}...", end="", flush=True)
            if (
                plugin_name == "requirements"
                and config.requirements
                and not config.specific_integrations
            ):
                print()
            plugin.validate(integrations, config)
            print(f" done in {monotonic() - start:.2f}s")
        except RuntimeError as err:
            print()
            print()
            print("Error!")
            print(err)
            return 1

    # When we generate, all errors that are fixable will be ignored,
    # as generating them will be fixed.
    if config.action == "generate":
        general_errors = [err for err in config.errors if not err.fixable]
        invalid_itg = [
            itg
            for itg in integrations.values()
            if any(not error.fixable for error in itg.errors)
        ]
    else:
        # action == validate
        general_errors = config.errors
        invalid_itg = [itg for itg in integrations.values() if itg.errors]

    warnings_itg = [itg for itg in integrations.values() if itg.warnings]

    print()
    print("Integrations:", len(integrations))
    print("Invalid integrations:", len(invalid_itg))
    print()

    if not invalid_itg and not general_errors:
        print_warnings(config, warnings_itg)

        if config.action == "generate":
            for plugin in plugins:
                if hasattr(plugin, "generate"):
                    plugin.generate(integrations, config)
        return 0

    if config.action == "generate":
        print("Found errors. Generating files canceled.")
        print()

    # Print the errors last, so they are not buried between the warnings
    print_warnings(config, warnings_itg)

    if general_errors:
        print(_style("General errors:", _BOLD))
        for error in general_errors:
            _print_error(error)
        print()

    print_errors(config, invalid_itg)

    return 1


def _in_github_actions() -> bool:
    """Return if hassfest runs in GitHub Actions."""
    return os.environ.get("GITHUB_ACTIONS") == "true"


def _style(text: str, code: str) -> str:
    """Style text when the output supports it."""
    if os.environ.get("NO_COLOR") or not (_in_github_actions() or sys.stdout.isatty()):
        return text
    return f"\033[{code}m{text}\033[0m"


def _escape_command(message: str) -> str:
    """Escape the message of a GitHub Actions workflow command."""
    return message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _print_error(error: Error, prefix: str = "") -> None:
    """Print an error, as an annotation in GitHub Actions."""
    if _in_github_actions():
        print(f"::error title=hassfest::{_escape_command(f'{prefix}{error}')}")
    else:
        print("*", _style("[ERROR]", _RED), error)


def _print_warning(warning: Error, prefix: str) -> None:
    """Print a warning, looking like an annotation in GitHub Actions.

    GitHub shows only 10 annotations per step, so warnings do not create them.
    """
    if _in_github_actions():
        print(f"{_style('Warning:', _YELLOW)} {prefix}{warning}")
    else:
        print("*", _style("[WARNING]", _YELLOW), warning)


def _print_integration_header(config: Config, integration: Integration) -> None:
    """Print the header above the results of an integration."""
    extra = f" - {integration.path}" if config.specific_integrations else ""
    print(_style(f"Integration {integration.domain}{extra}:", _BOLD))


def print_errors(config: Config, integrations: list[Integration]) -> None:
    """Print the errors of integrations that cannot be fixed by generating."""
    for integration in sorted(integrations, key=attrgetter("domain")):
        _print_integration_header(config, integration)
        for error in integration.errors:
            if not error.fixable:
                _print_error(error, f"{integration.domain}: ")
        print()


def print_warnings(config: Config, integrations: list[Integration]) -> None:
    """Print the warnings of integrations, collapsed in GitHub Actions."""
    if not integrations:
        return

    if _in_github_actions():
        count = sum(len(integration.warnings) for integration in integrations)
        print(f"::group::Warnings ({count})")
    for integration in sorted(integrations, key=attrgetter("domain")):
        _print_integration_header(config, integration)
        for warning in integration.warnings:
            _print_warning(warning, f"{integration.domain}: ")
        print()
    if _in_github_actions():
        print("::endgroup::")
