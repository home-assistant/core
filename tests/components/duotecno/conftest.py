"""Common fixtures for the duotecno tests."""

from collections.abc import Callable, Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.duotecno.const import DOMAIN
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT
from homeassistant.core import HomeAssistant


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.duotecno.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_get_units() -> Generator[MagicMock]:
    """Mock a connected gateway; set its units with units_by_type()."""
    with (
        patch("duotecno.controller.PyDuotecno.connect"),
        patch("duotecno.controller.PyDuotecno.disconnect"),
        patch(
            "duotecno.controller.PyDuotecno.get_units", return_value=[]
        ) as mock_get_units,
    ):
        yield mock_get_units


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="1.1.1.1",
        data={CONF_HOST: "1.1.1.1", CONF_PORT: 1234, CONF_PASSWORD: "test-password"},
    )


def mock_unit(unit_class: type, number: int, name: str, **attributes: Any) -> MagicMock:
    """Return a unit of node 12 as pyDuotecno reports it."""
    unit = MagicMock(spec=unit_class)
    unit.get_node_address.return_value = 12
    unit.get_node_name.return_value = "Ground floor"
    unit.get_number.return_value = number
    unit.get_name.return_value = name
    unit.is_available.return_value = True
    unit.device_class = attributes.pop("device_class", "")
    for method, value in attributes.items():
        getattr(unit, method).return_value = value
    return unit


def units_by_type(*units: MagicMock) -> Callable[[str | list[str]], list[MagicMock]]:
    """Return a get_units side effect that hands out the units by class name."""

    def get_units(unit_type: str | list[str]) -> list[MagicMock]:
        wanted = [unit_type] if isinstance(unit_type, str) else unit_type
        return [u for u in units if u._spec_class.__name__ in wanted]

    return get_units


async def setup_units(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    mock_get_units: MagicMock,
    *units: MagicMock,
) -> None:
    """Set up the integration with these units on the gateway."""
    mock_get_units.side_effect = units_by_type(*units)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
