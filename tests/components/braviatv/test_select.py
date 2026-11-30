"""Test the Bravia TV select."""

from datetime import timedelta
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from pybravia import BraviaError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.braviatv.coordinator import (
    POWER_SAVING_MODE_SETTLE_TIME,
    SCAN_INTERVAL,
)
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import init_integration

ENTITY_ID = "select.bravia_tv_model_power_saving_mode"


@pytest.mark.usefixtures("mock_braviatv_client")
async def test_select(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test states of the select."""
    with patch("homeassistant.components.braviatv.PLATFORMS", [Platform.SELECT]):
        await init_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("mode", "expected_state"),
    [
        ("off", "off"),
        ("low", "low"),
        ("high", "high"),
        ("pictureOff", "picture_off"),
        ("", STATE_UNKNOWN),
        ("unexpected", STATE_UNKNOWN),
    ],
)
async def test_select_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_braviatv_client: AsyncMock,
    mode: str,
    expected_state: str,
) -> None:
    """Test the select maps the mode reported by the TV."""
    mock_braviatv_client.get_power_saving_mode.return_value = mode

    await init_integration(hass, mock_config_entry)

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == expected_state


async def test_select_unavailable_in_standby(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_braviatv_client: AsyncMock,
) -> None:
    """Test the select is unavailable while the TV is in standby."""
    mock_braviatv_client.get_power_status.return_value = "standby"

    await init_integration(hass, mock_config_entry)

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == STATE_UNAVAILABLE
    mock_braviatv_client.get_power_saving_mode.assert_not_called()


@pytest.mark.parametrize(
    ("option", "mode"),
    [
        ("off", "off"),
        ("low", "low"),
        ("high", "high"),
        ("picture_off", "pictureOff"),
    ],
)
async def test_select_option(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_braviatv_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    option: str,
    mode: str,
) -> None:
    """Test selecting a power saving mode."""
    mock_braviatv_client.get_power_saving_mode.return_value = "unexpected"
    await init_integration(hass, mock_config_entry)

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {TargetKey.ENTITY_ID: ENTITY_ID, SelectServiceArgument.OPTION: option},
        blocking=True,
    )

    mock_braviatv_client.set_power_saving_mode.assert_called_once_with(mode)
    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == option

    # The debounced refresh after the selection still reads the previous mode
    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_braviatv_client.get_power_saving_mode.call_count == 2
    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == option

    mock_braviatv_client.get_power_saving_mode.return_value = mode
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_braviatv_client.get_power_saving_mode.call_count == 3
    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == option


async def test_select_option_not_applied(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_braviatv_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the TV's mode wins when it still differs after the settle time."""
    await init_integration(hass, mock_config_entry)

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            SelectServiceArgument.OPTION: "picture_off",
        },
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == "picture_off"

    freezer.tick(POWER_SAVING_MODE_SETTLE_TIME)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == "off"


async def test_select_option_rejected(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_braviatv_client: AsyncMock,
) -> None:
    """Test selecting a power saving mode the TV does not accept."""
    await init_integration(hass, mock_config_entry)

    mock_braviatv_client.set_power_saving_mode.return_value = False

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                SelectServiceArgument.OPTION: "picture_off",
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "power_saving_mode_rejected"
    assert exc_info.value.translation_placeholders == {
        "device": "BRAVIA TV-Model",
        "mode": "pictureOff",
    }


async def test_select_option_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_braviatv_client: AsyncMock,
) -> None:
    """Test error while selecting a power saving mode."""
    await init_integration(hass, mock_config_entry)

    mock_braviatv_client.set_power_saving_mode.side_effect = BraviaError

    with pytest.raises(
        HomeAssistantError, match="Error sending command to BRAVIA TV-Model"
    ):
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                SelectServiceArgument.OPTION: "picture_off",
            },
            blocking=True,
        )
