"""Test the Anova BLE number entities."""

from unittest.mock import MagicMock

from pyanova_ble import AnovaBLERejectedError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    mock_restore_cache_with_extra_data,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import setup_integration

DURATION_ENTITY_ID = "number.anova_timer_duration"
CALIBRATION_ENTITY_ID = "number.anova_calibration_offset"


@pytest.fixture
def platforms() -> list[Platform]:
    """Only set up the number platform."""
    return [Platform.NUMBER]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_entities(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the number entities match the snapshot."""
    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


async def test_calibration_disabled_by_default(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the calibration offset is disabled unless enabled on purpose."""
    assert entity_registry.async_get(CALIBRATION_ENTITY_ID).disabled_by is not None
    assert hass.states.get(CALIBRATION_ENTITY_ID) is None


async def test_set_timer_duration(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_anova: MagicMock
) -> None:
    """Test the duration is kept for the timer switch, not sent to the cooker."""
    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: DURATION_ENTITY_ID, NumberServiceArgument.VALUE: 90},
        blocking=True,
    )
    assert hass.states.get(DURATION_ENTITY_ID).state == "90"
    assert config_entry.runtime_data.timer_minutes == 90
    mock_anova.async_start_timer.assert_not_called()


async def test_timer_duration_restored(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_anova: MagicMock
) -> None:
    """Test the duration survives a restart."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(DURATION_ENTITY_ID, "45"),
                {
                    "native_max_value": 6000,
                    "native_min_value": 1,
                    "native_step": 1,
                    "native_unit_of_measurement": "min",
                    "native_value": 45,
                },
            )
        ],
    )
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(DURATION_ENTITY_ID).state == "45"
    assert mock_config_entry.runtime_data.timer_minutes == 45


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_set_calibration(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_anova: MagicMock
) -> None:
    """Test setting the calibration offset on the cooker."""
    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: CALIBRATION_ENTITY_ID, NumberServiceArgument.VALUE: 0.5},
        blocking=True,
    )
    mock_anova.async_set_calibration.assert_awaited_once_with(0.5)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_set_calibration_rejected(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_anova: MagicMock
) -> None:
    """Test the cooker refusing the offset raises a translated error."""
    mock_anova.async_set_calibration.side_effect = AnovaBLERejectedError("kept")
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: CALIBRATION_ENTITY_ID,
                NumberServiceArgument.VALUE: 0.5,
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "value_rejected"
