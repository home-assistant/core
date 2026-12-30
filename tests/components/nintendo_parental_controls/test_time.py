"""Test the time platform."""

from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from pynintendoparental.exceptions import BedtimeOutOfRangeError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.time import (
    DOMAIN as TIME_DOMAIN,
    TimeService,
    TimeServiceArgument,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import setup_integration


async def test_time(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_client: AsyncMock,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test time platform."""
    with patch(
        "homeassistant.components.nintendo_parental_controls._PLATFORMS",
        [Platform.TIME],
    ):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("entity_id", "new_value", "called_function_name"),
    [
        ("time.home_assistant_test_bedtime_alarm", "20:00:00", "set_bedtime_alarm"),
        (
            "time.home_assistant_test_bedtime_end_time",
            "06:30:00",
            "set_bedtime_end_time",
        ),
    ],
)
async def test_set_time(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_client: AsyncMock,
    mock_nintendo_device: AsyncMock,
    entity_id: str,
    new_value: str,
    called_function_name: str,
) -> None:
    """Test time platform service validation errors."""
    with patch(
        "homeassistant.components.nintendo_parental_controls._PLATFORMS",
        [Platform.TIME],
    ):
        await setup_integration(hass, mock_config_entry)
    await hass.services.async_call(
        TIME_DOMAIN,
        TimeService.SET_VALUE,
        service_data={TimeServiceArgument.TIME: new_value},
        target={TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert len(getattr(mock_nintendo_device, called_function_name).mock_calls) == 1


@pytest.mark.parametrize(
    ("entity_id", "new_value", "translation_key", "called_function_name"),
    [
        (
            "time.home_assistant_test_bedtime_alarm",
            "03:00:00",
            "bedtime_alarm_out_of_range",
            "set_bedtime_alarm",
        ),
        (
            "time.home_assistant_test_bedtime_end_time",
            "10:00:00",
            "bedtime_end_time_out_of_range",
            "set_bedtime_end_time",
        ),
    ],
)
async def test_set_time_service_exceptions(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_client: AsyncMock,
    mock_nintendo_device: AsyncMock,
    entity_id: str,
    new_value: str,
    translation_key: str,
    called_function_name: str,
) -> None:
    """Test time platform service validation errors."""
    getattr(
        mock_nintendo_device, called_function_name
    ).side_effect = BedtimeOutOfRangeError(None)
    with patch(
        "homeassistant.components.nintendo_parental_controls._PLATFORMS",
        [Platform.TIME],
    ):
        await setup_integration(hass, mock_config_entry)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            TIME_DOMAIN,
            TimeService.SET_VALUE,
            service_data={TimeServiceArgument.TIME: new_value},
            target={TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
    assert len(getattr(mock_nintendo_device, called_function_name).mock_calls) == 1
    assert err.value.translation_key == translation_key


async def test_new_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_client: AsyncMock,
    mock_new_nintendo_device: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test time entities are added for a device that appears after setup."""
    with patch(
        "homeassistant.components.nintendo_parental_controls._PLATFORMS",
        [Platform.TIME],
    ):
        await setup_integration(hass, mock_config_entry)

    assert hass.states.get("time.second_switch_bedtime_alarm") is None

    mock_nintendo_client.devices["newdevid"] = mock_new_nintendo_device
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get("time.second_switch_bedtime_alarm")
    assert state is not None
    assert state.state == "20:00:00"

    state = hass.states.get("time.second_switch_bedtime_end_time")
    assert state is not None
    assert state.state == "07:00:00"
