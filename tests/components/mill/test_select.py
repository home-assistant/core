"""Tests for the Mill select platform."""

from collections.abc import Generator
from enum import Enum
from unittest.mock import MagicMock, patch

from mill_local import DisplayUnit, OperationMode, PredictiveHeatingType
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import mill
from homeassistant.components.mill.const import DOMAIN
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er


@pytest.fixture
def mock_mill_local() -> Generator[MagicMock]:
    """Mock the mill_local.Mill object."""
    with patch("homeassistant.components.mill.MillLocal", autospec=True) as mock_cls:
        milllocal = mock_cls.return_value
        milllocal.url = "http://dummy.url"
        milllocal.name = "heater_name"
        milllocal.mac_address = "dead:beef"
        milllocal.version = "0x210927"
        milllocal.connect.return_value = {"status": "ok"}
        milllocal.fetch_heater_and_sensor_data.return_value = {
            "ambient_temperature": 20,
            "set_temperature": 22,
            "current_power": 0,
            "control_signal": 0,
            "raw_ambient_temperature": 19,
            "operation_mode": OperationMode.CONTROL_INDIVIDUALLY.value,
        }
        milllocal.fetch_predictive_heating_type.return_value = (
            PredictiveHeatingType.SIMPLE
        )
        milllocal.fetch_display_unit.return_value = DisplayUnit.CELSIUS
        yield milllocal


@pytest.fixture
async def mock_config_entry(
    hass: HomeAssistant, mock_mill_local: MagicMock
) -> MockConfigEntry:
    """Set up a local Mill heater with only the select platform."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            mill.CONF_IP_ADDRESS: "192.168.1.59",
            mill.CONNECTION_TYPE: mill.LOCAL,
        },
    )
    config_entry.add_to_hass(hass)
    with patch("homeassistant.components.mill.PLATFORMS", [Platform.SELECT]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


async def test_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the select entities."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("entity_id", "option", "method", "expected"),
    [
        pytest.param(
            "select.heater_name_predictive_heating",
            "advanced",
            "set_predictive_heating_type",
            PredictiveHeatingType.ADVANCED,
            id="predictive_heating",
        ),
        pytest.param(
            "select.heater_name_display_unit",
            "fahrenheit",
            "set_display_unit",
            DisplayUnit.FAHRENHEIT,
            id="display_unit",
        ),
    ],
)
@pytest.mark.usefixtures("mock_config_entry")
async def test_select_option(
    hass: HomeAssistant,
    mock_mill_local: MagicMock,
    entity_id: str,
    option: str,
    method: str,
    expected: Enum,
) -> None:
    """Test changing a select option."""
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {TargetKey.ENTITY_ID: entity_id, SelectServiceArgument.OPTION: option},
        blocking=True,
    )

    getattr(mock_mill_local, method).assert_called_once_with(expected)
