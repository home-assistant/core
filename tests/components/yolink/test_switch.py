"""Tests for YoLink switch."""

from datetime import timedelta
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from yolink.const import ATTR_DEVICE_SWITCH
from yolink.device import YoLinkDeviceMode
from yolink.devices import create_device
from yolink.exception import (
    YoLinkAuthFailError,
    YoLinkClientError,
    YoLinkConnectionError,
)
from yolink.http_client import YoLinkHttpClient
from yolink.model import BRDP

from homeassistant.components.homeassistant import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    HomeAssistantService,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import STATE_OFF, STATE_UNAVAILABLE, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from . import setup_device

ENTITY_ID = "switch.device"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    "error",
    [
        pytest.param(YoLinkConnectionError("offline"), id="connection"),
        pytest.param(YoLinkClientError("000202", "failed"), id="client"),
    ],
)
async def test_command_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    error: Exception,
) -> None:
    """A device command failure reaches the caller without changing state."""
    client, _ = await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SWITCH,
        {"state": "close"},
    )
    client.execute.side_effect = error
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            target={TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    assert hass.states.get(ENTITY_ID).state == "off"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_refresh_connection_error(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """A failed device refresh makes the entity unavailable."""
    client, _ = await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SWITCH,
        {"state": "close"},
    )
    client.execute.side_effect = YoLinkConnectionError("offline")
    assert await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        target={TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    assert hass.states.get(ENTITY_ID).state == "unavailable"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_command_authentication_failure(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """A rejected device command starts reauthentication."""
    client, _ = await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SWITCH,
        {"state": "close"},
    )
    client.execute.side_effect = YoLinkAuthFailError("010104", "expired")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            target={TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    await hass.async_block_till_done()
    assert (
        len(list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))) == 1
    )
    assert hass.states.get(ENTITY_ID).state == "off"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_refresh_authentication_failure(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """A rejected device refresh starts reauthentication."""
    client, _ = await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SWITCH,
        {"state": "close"},
    )
    client.execute.side_effect = YoLinkAuthFailError("010104", "expired")
    assert await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        target={TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert (
        len(list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))) == 1
    )


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_multi_outlet_report(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Expose separate switch states for the outlets."""
    await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        "MultiOutlet",
        {"state": ["open", "close"]},
    )
    assert hass.states.get("switch.device_plug_1").state == "on"
    assert hass.states.get("switch.device_plug_2").state == "off"
    device = mock_yolink_home.return_value.get_devices.return_value[0]
    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, {"state": ["close", "open"]})
    await hass.async_block_till_done()
    assert hass.states.get("switch.device_plug_1").state == "off"
    assert hass.states.get("switch.device_plug_2").state == "on"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_switch_recovers_availability_on_button_report(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
) -> None:
    """Restore switch availability when a button report has no relay state."""
    client = MagicMock(spec=YoLinkHttpClient)
    client.execute.return_value = BRDP(
        code="000000",
        data={"state": {"state": "close"}, "reportAt": dt_util.utcnow().isoformat()},
    )
    device = create_device(
        YoLinkDeviceMode(
            deviceId="test-device",
            name="Test Device",
            token="token",
            type=ATTR_DEVICE_SWITCH,
            modelName="YS5708-UC",
        ),
        client,
    )
    mock_yolink_home.return_value.get_devices.return_value = [device]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = "switch.test_device"
    assert hass.states.get(entity_id).state == STATE_OFF

    freezer.tick(timedelta(seconds=device.keepalive_time + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    device.update_last_report_at(dt_util.utcnow())
    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, {"event": {"type": "Press", "keyMask": 1}})
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_OFF


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_switch_report(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Update the switch entity from a device report."""
    await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SWITCH,
        {"state": "close"},
    )
    assert hass.states.get(ENTITY_ID).state == "off"

    device = mock_yolink_home.return_value.get_devices.return_value[0]
    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, {"state": "open"})
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == "on"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    ("initial", "action", "expected_state"),
    [
        pytest.param("close", SwitchService.TURN_ON, "on", id="turn-on"),
        pytest.param("open", SwitchService.TURN_OFF, "off", id="turn-off"),
    ],
)
async def test_switch_action(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    initial: str,
    action: SwitchService,
    expected_state: str,
) -> None:
    """Send a switch command and update the entity state."""
    client, _ = await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SWITCH,
        {"state": initial},
    )
    assert hass.states.get(ENTITY_ID) is not None

    await hass.services.async_call(
        SWITCH_DOMAIN, action, target={TargetKey.ENTITY_ID: ENTITY_ID}, blocking=True
    )

    client.execute.assert_awaited_once()
    assert client.execute.await_args.kwargs["bsdp"]["method"] == "Switch.setState"
    assert hass.states.get(ENTITY_ID).state == expected_state
