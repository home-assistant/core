"""Test typing helpers."""

import logging
from types import ModuleType
from typing import Any

import pytest
from pytest_homeassistant.common import (
    help_test_all,
    import_and_test_deprecated_alias,
    import_deprecated_constant,
)

from homeassistant.helpers import (
    device_registry as dr,
    entity,
    typing as ha_typing,
    update_coordinator,
)


def test_all() -> None:
    """Test module.__all__ is correctly set."""
    help_test_all(ha_typing)


@pytest.mark.parametrize(
    ("alias_name", "replacement", "replacement_name"),
    [
        (
            "UNDEFINED",
            ha_typing.Undefined,
            "homeassistant.helpers.typing.Undefined",
        ),
        (
            "UndefinedType",
            ha_typing.Undefined,
            "homeassistant.helpers.typing.Undefined",
        ),
    ],
)
def test_deprecated_undefined_aliases(
    caplog: pytest.LogCaptureFixture,
    alias_name: str,
    replacement: Any,
    replacement_name: str,
) -> None:
    """Test deprecated Undefined aliases."""
    import_and_test_deprecated_alias(
        caplog,
        ha_typing,
        alias_name,
        replacement,
        "2027.12",
        replacement_name=replacement_name,
    )


@pytest.mark.parametrize("module", [dr, entity, update_coordinator])
@pytest.mark.parametrize("alias_name", ["UNDEFINED", "UndefinedType"])
def test_deprecated_undefined_aliases_in_other_helpers(
    caplog: pytest.LogCaptureFixture, module: ModuleType, alias_name: str
) -> None:
    """Test deprecated Undefined aliases integrations took from other helpers."""
    for _ in range(2):
        value = import_deprecated_constant(module, alias_name)
        assert value is getattr(ha_typing, alias_name)

    assert caplog.record_tuples == [
        (
            module.__name__,
            logging.WARNING,
            f"The deprecated alias {alias_name} was used from "
            "test_constant_deprecation. It will be removed in HA Core 2027.12. Use "
            "homeassistant.helpers.typing.Undefined instead, please report "
            "it to the author of the 'test_constant_deprecation' custom integration",
        )
    ]
