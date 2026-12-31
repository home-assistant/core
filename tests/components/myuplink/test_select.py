"""Tests for myuplink select module."""

from datetime import timedelta
from unittest.mock import MagicMock, patch

from aiohttp import ClientError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.myuplink.const import DOMAIN
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectEntityCapabilityAttribute,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

pytestmark = pytest.mark.parametrize("platforms", [(Platform.SELECT,)])

ENTITY_ID = "select.gotham_city_comfort_mode"
ENTITY_FRIENDLY_NAME = "Gotham City comfort mode"
ENTITY_UID = "robin-r-1234-20240201-123456-aa-bb-cc-dd-ee-ff-47041"
DEVICE_ID = "robin-r-1234-20240201-123456-aa-bb-cc-dd-ee-ff"


async def test_selecting(
    hass: HomeAssistant,
    mock_myuplink_client: MagicMock,
    setup_platform: None,
) -> None:
    """Test select option service."""

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            SelectServiceArgument.OPTION: "Economy",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    mock_myuplink_client.async_set_device_points.assert_called_once()

    # Test handling of exception from API.

    mock_myuplink_client.async_set_device_points.side_effect = ClientError
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                SelectServiceArgument.OPTION: "Economy",
            },
            blocking=True,
        )
    assert mock_myuplink_client.async_set_device_points.call_count == 2


@pytest.mark.parametrize(
    "load_device_points_file",
    ["device_points_nibe_smo20.json"],
)
async def test_entity_registry_smo20(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_myuplink_client: MagicMock,
    setup_platform: None,
) -> None:
    """Test that the entities are registered in the entity registry."""

    entry = entity_registry.async_get("select.gotham_city_all")
    assert entry.unique_id == "robin-r-1234-20240201-123456-aa-bb-cc-dd-ee-ff-47660"


@pytest.mark.parametrize(
    "load_device_points_file",
    ["device_points_ctc_i555.json"],
)
async def test_decimal_enum_values(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_myuplink_client: MagicMock,
    setup_platform: None,
) -> None:
    """Test select entities for enum values with decimals, as a CTC i555 reports."""
    lower_heater = entity_registry.async_get_entity_id(
        SELECT_DOMAIN, DOMAIN, f"{DEVICE_ID}-61590"
    )
    upper_heater = entity_registry.async_get_entity_id(
        SELECT_DOMAIN, DOMAIN, f"{DEVICE_ID}-61591"
    )
    assert lower_heater is not None
    assert upper_heater is not None

    lower_state = hass.states.get(lower_heater)
    assert lower_state.state == "3.0"
    assert lower_state.attributes[SelectEntityCapabilityAttribute.OPTIONS] == [
        "0.0",
        "3.0",
    ]
    assert hass.states.get(upper_heater).state == "8.7"

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: upper_heater,
            SelectServiceArgument.OPTION: "0.3",
        },
        blocking=True,
    )
    mock_myuplink_client.async_set_device_points.assert_called_once_with(
        DEVICE_ID, data={"61591": "0.3"}
    )


async def test_select_states(
    hass: HomeAssistant,
    mock_myuplink_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    setup_platform: None,
) -> None:
    """Test select entity state."""

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


SMART_HOME_MODE_ENTITY_ID = "select.gotham_city_smart_home_mode"
SYSTEM_ID = "123456-7890-1234"


async def test_smart_home_mode(
    hass: HomeAssistant,
    mock_myuplink_client: MagicMock,
    entity_registry: er.EntityRegistry,
    setup_platform: None,
) -> None:
    """Test the system's smart home mode select."""
    entry = entity_registry.async_get(SMART_HOME_MODE_ENTITY_ID)
    assert entry.unique_id == f"{SYSTEM_ID}-smart_home_mode"
    state = hass.states.get(SMART_HOME_MODE_ENTITY_ID)
    assert state.state == "normal"
    assert state.attributes[SelectEntityCapabilityAttribute.OPTIONS] == [
        "default",
        "normal",
        "away",
        "vacation",
        "home",
    ]

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: SMART_HOME_MODE_ENTITY_ID,
            SelectServiceArgument.OPTION: "vacation",
        },
        blocking=True,
    )
    mock_myuplink_client.async_set_smart_home_mode.assert_awaited_once_with(
        SYSTEM_ID, {"smartHomeMode": "Vacation"}
    )
    assert hass.states.get(SMART_HOME_MODE_ENTITY_ID).state == "vacation"


async def _async_next_update(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Advance time to the next coordinator update and let it finish."""
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_smart_home_mode_pending(
    hass: HomeAssistant,
    mock_myuplink_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    setup_platform: None,
) -> None:
    """Test that a new mode is shown until the API reports it, or for 30 minutes."""
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: SMART_HOME_MODE_ENTITY_ID,
            SelectServiceArgument.OPTION: "away",
        },
        blocking=True,
    )

    # The API still reports the old mode for a while after accepting the new one.
    await _async_next_update(hass, freezer)
    assert hass.states.get(SMART_HOME_MODE_ENTITY_ID).state == "away"

    # After the pending time the reported mode wins again.
    freezer.tick(timedelta(minutes=30))
    await _async_next_update(hass, freezer)
    assert hass.states.get(SMART_HOME_MODE_ENTITY_ID).state == "normal"

    # Once the API reports the new mode, it is shown as reported.
    mock_myuplink_client.async_get_smart_home_mode.return_value = {
        "smartHomeMode": "Home"
    }
    await _async_next_update(hass, freezer)
    assert hass.states.get(SMART_HOME_MODE_ENTITY_ID).state == "home"


async def test_smart_home_mode_confirmed(
    hass: HomeAssistant,
    mock_myuplink_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    setup_platform: None,
) -> None:
    """Test that the reported mode is shown again once the API confirms a change."""
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: SMART_HOME_MODE_ENTITY_ID,
            SelectServiceArgument.OPTION: "away",
        },
        blocking=True,
    )
    mock_myuplink_client.async_get_smart_home_mode.return_value = {
        "smartHomeMode": "Away"
    }
    await _async_next_update(hass, freezer)
    assert hass.states.get(SMART_HOME_MODE_ENTITY_ID).state == "away"

    # Well within the 30 minutes, a later report is shown as it is.
    mock_myuplink_client.async_get_smart_home_mode.return_value = {
        "smartHomeMode": "Vacation"
    }
    await _async_next_update(hass, freezer)
    assert hass.states.get(SMART_HOME_MODE_ENTITY_ID).state == "vacation"


async def test_smart_home_mode_read_fails(
    hass: HomeAssistant,
    mock_myuplink_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    setup_platform: None,
) -> None:
    """Test that the select is unavailable while its mode can't be read.

    The failure and the recovery are each logged once.
    """
    mock_myuplink_client.async_get_smart_home_mode.side_effect = ClientError
    await _async_next_update(hass, freezer)
    await _async_next_update(hass, freezer)
    assert hass.states.get(SMART_HOME_MODE_ENTITY_ID).state == STATE_UNAVAILABLE
    assert caplog.text.count("Smart home mode unavailable for system") == 1

    mock_myuplink_client.async_get_smart_home_mode.side_effect = None
    await _async_next_update(hass, freezer)
    await _async_next_update(hass, freezer)
    assert hass.states.get(SMART_HOME_MODE_ENTITY_ID).state == "normal"
    assert caplog.text.count("Smart home mode available again for system") == 1


async def test_smart_home_mode_set_error(
    hass: HomeAssistant,
    mock_myuplink_client: MagicMock,
    setup_platform: None,
) -> None:
    """Test that a failed request raises and keeps the reported mode."""
    mock_myuplink_client.async_set_smart_home_mode.side_effect = ClientError
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: SMART_HOME_MODE_ENTITY_ID,
                SelectServiceArgument.OPTION: "vacation",
            },
            blocking=True,
        )
    assert hass.states.get(SMART_HOME_MODE_ENTITY_ID).state == "normal"


@pytest.mark.parametrize("error", [ClientError, TimeoutError])
async def test_smart_home_mode_unavailable_at_setup(
    hass: HomeAssistant,
    mock_myuplink_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    platforms: list[Platform],
    error: type[Exception],
) -> None:
    """Test that a mode that can't be read at setup gets its select later."""
    mock_myuplink_client.async_get_smart_home_mode.side_effect = error
    mock_config_entry.add_to_hass(hass)
    with patch(f"homeassistant.components.{DOMAIN}.PLATFORMS", platforms):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        assert hass.states.get(SMART_HOME_MODE_ENTITY_ID) is None
        # The rest of the integration still sets up.
        assert hass.states.get(ENTITY_ID) is not None

        mock_myuplink_client.async_get_smart_home_mode.side_effect = None
        await _async_next_update(hass, freezer)

    assert hass.states.get(SMART_HOME_MODE_ENTITY_ID).state == "normal"
