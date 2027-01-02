"""Common fixtures for the duotecno tests."""

from collections.abc import Callable, Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.duotecno.const import DOMAIN
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT
from homeassistant.core import HomeAssistant

GATEWAY_ID = "1b1021"
USER_INPUT = {CONF_HOST: "1.1.1.1", CONF_PORT: 1234, CONF_PASSWORD: "test-password"}


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.duotecno.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def gateway_id() -> str | None:
    """Hardware address the mocked gateway reports."""
    return GATEWAY_ID


@pytest.fixture
def mock_controller(gateway_id: str | None) -> Generator[dict[str, AsyncMock]]:
    """Mock the gateway connection of pyDuotecno."""
    with (
        patch("duotecno.controller.PyDuotecno.connect") as connect,
        patch("duotecno.controller.PyDuotecno.disconnect") as disconnect,
        patch(
            "duotecno.controller.PyDuotecno.fetch_gateway_info"
        ) as fetch_gateway_info,
        patch(
            "duotecno.controller.PyDuotecno.gateway_id",
            new_callable=PropertyMock,
            return_value=gateway_id,
        ) as gateway_id_mock,
        patch("duotecno.controller.PyDuotecno.get_units", return_value=[]) as get_units,
    ):
        yield {
            "connect": connect,
            "disconnect": disconnect,
            "fetch_gateway_info": fetch_gateway_info,
            "get_units": get_units,
            "gateway_id": gateway_id_mock,
        }


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a config entry keyed on the gateway's hardware address."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="1.1.1.1",
        unique_id=GATEWAY_ID,
        data=USER_INPUT,
        minor_version=2,
    )


@pytest.fixture
def mock_legacy_config_entry() -> MockConfigEntry:
    """Return a config entry from before multiple gateways were supported."""
    return MockConfigEntry(domain=DOMAIN, title="1.1.1.1", data=USER_INPUT)


@pytest.fixture
def mock_get_units(mock_controller: dict[str, AsyncMock]) -> MagicMock:
    """Mock a connected gateway; set its units with units_by_type()."""
    return mock_controller["get_units"]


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
