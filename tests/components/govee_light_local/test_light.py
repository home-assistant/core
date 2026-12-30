"""Test Govee light local."""

import asyncio
from errno import EACCES, EADDRINUSE, EADDRNOTAVAIL, EAFNOSUPPORT, ENETDOWN
from ipaddress import IPv4Network
import logging
import os
from typing import Any
from unittest.mock import AsyncMock, MagicMock, call, patch

from freezegun.api import FrozenDateTimeFactory
from govee_local_api import GoveeLightCapabilities
from govee_local_api.light_capabilities import COMMON_FEATURES, ON_OFF_CAPABILITIES
from govee_local_api.message import DevStatusResponse
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.govee_light_local.const import (
    CLEANUP_TIMEOUT,
    DEVICE_TIMEOUT,
    DOMAIN,
    REBIND_INTERVAL,
    SCAN_INTERVAL,
)
from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightEntityCapabilityAttribute,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .conftest import (
    EXPECTED_LISTENING_ADDRESSES,
    SCENE_CAPABILITIES,
    answer_scans,
    create_device,
    create_entry,
    scan_reply,
    setup_light,
)


async def test_light_known_device(
    hass: HomeAssistant, mock_govee_api: AsyncMock
) -> None:
    """Test adding a known device."""
    entry, _ = await setup_light(hass, mock_govee_api)

    assert len(hass.states.async_all()) == 1

    light = hass.states.get("light.H615A")
    assert light is not None

    color_modes = light.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES]
    assert set(color_modes) == {ColorMode.COLOR_TEMP, ColorMode.RGB}

    # Remove
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("light.H615A") is None


async def test_light_unknown_device(
    hass: HomeAssistant, mock_govee_api: AsyncMock
) -> None:
    """Test adding an unknown device."""
    await setup_light(
        hass,
        mock_govee_api,
        ON_OFF_CAPABILITIES,
        ip="192.168.1.101",
        fingerprint="unkown_device",
        sku="XYZK",
    )

    assert len(hass.states.async_all()) == 1

    light = hass.states.get("light.XYZK")
    assert light is not None

    assert light.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        ColorMode.ONOFF
    ]

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {"entity_id": light.entity_id},
        blocking=True,
    )

    light = hass.states.get("light.XYZK")
    assert light is not None
    assert light.state == STATE_ON
    assert light.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.ONOFF


@pytest.mark.parametrize(
    ("temperature_range", "expected_min", "expected_max"),
    [
        pytest.param(None, 2000, 9000, id="default_range"),
        pytest.param((2700, 6500), 2700, 6500, id="device_range"),
    ],
)
async def test_light_color_temperature_range(
    hass: HomeAssistant,
    mock_govee_api: AsyncMock,
    temperature_range: tuple[int, int] | None,
    expected_min: int,
    expected_max: int,
) -> None:
    """Test the color temperature range comes from the device capabilities."""
    await setup_light(
        hass,
        mock_govee_api,
        GoveeLightCapabilities(
            features=COMMON_FEATURES, temperature_range=temperature_range
        ),
    )

    light = hass.states.get("light.H615A")
    assert light is not None
    assert (
        light.attributes[LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN]
        == expected_min
    )
    assert (
        light.attributes[LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN]
        == expected_max
    )


async def test_light_remove(hass: HomeAssistant, mock_govee_api: AsyncMock) -> None:
    """Test remove device."""
    entry, _ = await setup_light(hass, mock_govee_api, fingerprint="asdawdqwdqwd1")

    assert hass.states.get("light.H615A") is not None

    # Remove 1
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert len(hass.states.async_all()) == 0


async def test_light_setup_retry(
    hass: HomeAssistant, mock_govee_api: AsyncMock
) -> None:
    """Test setup is retried while the lamp does not answer."""

    entry = create_entry(hass, create_device(mock_govee_api))

    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.reason == "The light did not respond"
    mock_govee_api.add_device_to_discovery_queue.assert_called_once_with(
        "192.168.1.100"
    )
    mock_govee_api.remove_device_from_discovery_queue.assert_called_once_with(
        "192.168.1.100"
    )
    # Nothing else uses the controller, so the port is released.
    mock_govee_api.cleanup.assert_called_once_with(timeout=CLEANUP_TIMEOUT)


@pytest.mark.parametrize(
    ("bind_errno", "expected_error"),
    [
        pytest.param(
            EADDRINUSE, "Port 4002 is already in use", id="address_already_in_use"
        ),
        pytest.param(
            EADDRNOTAVAIL,
            "Could not listen for Govee devices: Cannot assign requested address",
            id="address_unavailable",
        ),
        pytest.param(
            ENETDOWN,
            "Could not listen for Govee devices: Network is down",
            id="network_down",
        ),
    ],
)
async def test_light_setup_retry_when_no_address_binds(
    hass: HomeAssistant,
    mock_govee_api: AsyncMock,
    bind_errno: int,
    expected_error: str,
) -> None:
    """Test setup is retried whenever the controller binds no address at all."""

    mock_govee_api.start.side_effect = OSError(bind_errno, os.strerror(bind_errno))
    device = create_device(mock_govee_api)
    answer_scans(mock_govee_api, device)
    entry = create_entry(hass, device)

    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.reason == expected_error


@pytest.mark.parametrize(
    ("bind_errno", "expected_error"),
    [
        pytest.param(
            EACCES,
            "Could not listen for Govee devices: Permission denied",
            id="permission_denied",
        ),
        pytest.param(
            EAFNOSUPPORT,
            "Could not listen for Govee devices: Address family not supported by protocol",
            id="address_family_unsupported",
        ),
    ],
)
async def test_light_setup_error_when_bind_fails_permanently(
    hass: HomeAssistant,
    mock_govee_api: AsyncMock,
    bind_errno: int,
    expected_error: str,
) -> None:
    """Test setup fails without retrying when the bind error cannot clear on its own."""

    mock_govee_api.start.side_effect = OSError(bind_errno, os.strerror(bind_errno))
    entry = create_entry(hass, create_device(mock_govee_api))

    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.reason == expected_error


async def test_light_on_off(hass: HomeAssistant, mock_govee_api: AsyncMock) -> None:
    """Test light on and then off."""
    _, device = await setup_light(hass, mock_govee_api)

    assert len(hass.states.async_all()) == 1

    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "off"

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {"entity_id": light.entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "on"
    mock_govee_api.turn_on_off.assert_awaited_with(device, True)

    # Turn off
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {"entity_id": light.entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "off"
    mock_govee_api.turn_on_off.assert_awaited_with(device, False)


@pytest.mark.parametrize(
    ("attribute", "value", "mock_call", "mock_call_args", "mock_call_kwargs"),
    [
        (
            LightServiceArgument.RGB_COLOR,
            [100, 255, 50],
            "set_color",
            [],
            {"temperature": None, "rgb": (100, 255, 50)},
        ),
        (
            LightServiceArgument.COLOR_TEMP_KELVIN,
            4400,
            "set_color",
            [],
            {"temperature": 4400, "rgb": None},
        ),
        (LightServiceArgument.EFFECT, "sunrise", "set_scene", ["sunrise"], {}),
    ],
)
async def test_turn_on_call_order(
    hass: HomeAssistant,
    mock_govee_api: AsyncMock,
    attribute: str,
    value: str | int | list[int],
    mock_call: str,
    mock_call_args: list[str],
    mock_call_kwargs: dict[str, Any],
) -> None:
    """Test that turn_on is called after set_brightness/set_color/set_preset."""
    _, device = await setup_light(hass, mock_govee_api, SCENE_CAPABILITIES)

    assert len(hass.states.async_all()) == 1

    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "off"

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            "entity_id": light.entity_id,
            LightServiceArgument.BRIGHTNESS_PCT: 50,
            attribute: value,
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    mock_govee_api.assert_has_calls(
        [
            call.set_brightness(device, 50),
            getattr(call, mock_call)(device, *mock_call_args, **mock_call_kwargs),
            call.turn_on_off(device, True),
        ]
    )


async def test_light_brightness(hass: HomeAssistant, mock_govee_api: AsyncMock) -> None:
    """Test changing brightness."""
    _, device = await setup_light(hass, mock_govee_api)

    assert len(hass.states.async_all()) == 1

    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "off"

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {"entity_id": light.entity_id, LightServiceArgument.BRIGHTNESS_PCT: 50},
        blocking=True,
    )
    await hass.async_block_till_done()

    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "on"
    mock_govee_api.set_brightness.assert_awaited_with(device, 50)
    assert light.attributes[LightEntityStateAttribute.BRIGHTNESS] == 127

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {"entity_id": light.entity_id, LightServiceArgument.BRIGHTNESS: 255},
        blocking=True,
    )
    await hass.async_block_till_done()

    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "on"
    assert light.attributes[LightEntityStateAttribute.BRIGHTNESS] == 255
    mock_govee_api.set_brightness.assert_awaited_with(device, 100)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {"entity_id": light.entity_id, LightServiceArgument.BRIGHTNESS: 255},
        blocking=True,
    )
    await hass.async_block_till_done()

    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "on"
    assert light.attributes[LightEntityStateAttribute.BRIGHTNESS] == 255
    mock_govee_api.set_brightness.assert_awaited_with(device, 100)


async def test_light_color(hass: HomeAssistant, mock_govee_api: AsyncMock) -> None:
    """Test changing color."""
    _, device = await setup_light(hass, mock_govee_api)

    assert len(hass.states.async_all()) == 1

    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "off"

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {"entity_id": light.entity_id, LightServiceArgument.RGB_COLOR: [100, 255, 50]},
        blocking=True,
    )
    await hass.async_block_till_done()

    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "on"
    assert light.attributes[LightEntityStateAttribute.RGB_COLOR] == (100, 255, 50)
    assert light.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.RGB

    mock_govee_api.set_color.assert_awaited_with(
        device, rgb=(100, 255, 50), temperature=None
    )

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {"entity_id": light.entity_id, LightServiceArgument.COLOR_TEMP_KELVIN: 4400},
        blocking=True,
    )
    await hass.async_block_till_done()

    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "on"
    assert light.attributes[LightEntityStateAttribute.COLOR_TEMP_KELVIN] == 4400
    assert (
        light.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.COLOR_TEMP
    )

    mock_govee_api.set_color.assert_awaited_with(device, rgb=None, temperature=4400)


async def test_scene_on(hass: HomeAssistant, mock_govee_api: AsyncMock) -> None:
    """Test turning on scene."""
    _, device = await setup_light(hass, mock_govee_api, SCENE_CAPABILITIES)

    assert len(hass.states.async_all()) == 1

    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "off"

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {"entity_id": light.entity_id, LightServiceArgument.EFFECT: "sunrise"},
        blocking=True,
    )
    await hass.async_block_till_done()

    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "on"
    assert light.attributes[LightEntityStateAttribute.EFFECT] == "sunrise"
    mock_govee_api.turn_on_off.assert_awaited_with(device, True)


async def test_scene_restore_rgb(
    hass: HomeAssistant, mock_govee_api: AsyncMock
) -> None:
    """Test restore rgb color."""
    _, device = await setup_light(hass, mock_govee_api, SCENE_CAPABILITIES)

    assert len(hass.states.async_all()) == 1

    initial_color = (12, 34, 56)
    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "off"

    # Set initial color
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {"entity_id": light.entity_id, LightServiceArgument.RGB_COLOR: initial_color},
        blocking=True,
    )
    await hass.async_block_till_done()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {"entity_id": light.entity_id, LightServiceArgument.BRIGHTNESS: 255},
        blocking=True,
    )
    await hass.async_block_till_done()

    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "on"
    assert light.attributes[LightEntityStateAttribute.RGB_COLOR] == initial_color
    assert light.attributes[LightEntityStateAttribute.BRIGHTNESS] == 255
    mock_govee_api.turn_on_off.assert_awaited_with(device, True)

    # Activate scene
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {"entity_id": light.entity_id, LightServiceArgument.EFFECT: "sunrise"},
        blocking=True,
    )
    await hass.async_block_till_done()

    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "on"
    assert light.attributes[LightEntityStateAttribute.EFFECT] == "sunrise"
    mock_govee_api.turn_on_off.assert_awaited_with(device, True)

    # Deactivate scene
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {"entity_id": light.entity_id, LightServiceArgument.EFFECT: "none"},
        blocking=True,
    )
    await hass.async_block_till_done()

    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "on"
    assert light.attributes[LightEntityStateAttribute.EFFECT] is None
    assert light.attributes[LightEntityStateAttribute.RGB_COLOR] == initial_color
    assert light.attributes[LightEntityStateAttribute.BRIGHTNESS] == 255


async def test_scene_restore_temperature(
    hass: HomeAssistant, mock_govee_api: AsyncMock
) -> None:
    """Test restore color temperature."""
    _, device = await setup_light(hass, mock_govee_api, SCENE_CAPABILITIES)

    assert len(hass.states.async_all()) == 1

    initial_color = 3456
    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "off"

    # Set initial color
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            "entity_id": light.entity_id,
            LightServiceArgument.COLOR_TEMP_KELVIN: initial_color,
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "on"
    assert (
        light.attributes[LightEntityStateAttribute.COLOR_TEMP_KELVIN] == initial_color
    )
    mock_govee_api.turn_on_off.assert_awaited_with(device, True)

    # Activate scene
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {"entity_id": light.entity_id, LightServiceArgument.EFFECT: "sunrise"},
        blocking=True,
    )
    await hass.async_block_till_done()

    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "on"
    assert light.attributes[LightEntityStateAttribute.EFFECT] == "sunrise"
    mock_govee_api.set_scene.assert_awaited_with(device, "sunrise")

    # Deactivate scene
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {"entity_id": light.entity_id, LightServiceArgument.EFFECT: "none"},
        blocking=True,
    )
    await hass.async_block_till_done()

    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "on"
    assert light.attributes[LightEntityStateAttribute.EFFECT] is None
    assert (
        light.attributes[LightEntityStateAttribute.COLOR_TEMP_KELVIN] == initial_color
    )


async def test_update_callback_registered_and_triggers_state_update(
    hass: HomeAssistant, mock_govee_api: AsyncMock
) -> None:
    """Test that update callback is registered and triggers state update."""
    _, device = await setup_light(hass, mock_govee_api)

    assert device.update_callback is not None

    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "off"

    # Mutate device state and fire callback
    await device.turn_on()
    device.update_callback(device)
    await hass.async_block_till_done()

    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "on"


async def test_update_callback_cleared_on_remove(
    hass: HomeAssistant, mock_govee_api: AsyncMock
) -> None:
    """Test that update callback is cleared when entity is removed."""
    entry, device = await setup_light(hass, mock_govee_api)

    assert device.update_callback is not None

    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert device.update_callback is None


async def test_scene_none(hass: HomeAssistant, mock_govee_api: AsyncMock) -> None:
    """Test turn on 'none' scene."""
    _, device = await setup_light(hass, mock_govee_api, SCENE_CAPABILITIES)

    assert len(hass.states.async_all()) == 1

    initial_color = (12, 34, 56)
    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "off"

    # Set initial color
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {"entity_id": light.entity_id, LightServiceArgument.RGB_COLOR: initial_color},
        blocking=True,
    )
    await hass.async_block_till_done()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {"entity_id": light.entity_id, LightServiceArgument.BRIGHTNESS: 255},
        blocking=True,
    )
    await hass.async_block_till_done()

    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "on"
    assert light.attributes[LightEntityStateAttribute.RGB_COLOR] == initial_color
    assert light.attributes[LightEntityStateAttribute.BRIGHTNESS] == 255
    mock_govee_api.turn_on_off.assert_awaited_with(device, True)

    # Activate scene
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {"entity_id": light.entity_id, LightServiceArgument.EFFECT: "none"},
        blocking=True,
    )
    await hass.async_block_till_done()
    light = hass.states.get("light.H615A")
    assert light is not None
    assert light.state == "on"
    assert light.attributes[LightEntityStateAttribute.EFFECT] is None
    mock_govee_api.set_scene.assert_not_called()


def _status_response(
    *,
    is_on: bool = False,
    brightness: int = 0,
    r: int = 0,
    g: int = 0,
    b: int = 0,
    color_temp: int = 0,
) -> DevStatusResponse:
    """Build a DevStatusResponse matching the library's wire format.

    Driving availability tests through the library's public ``device.update``
    keeps the test honest about the contract we depend on: ``lastseen`` is
    refreshed whenever a status response is applied.
    """
    return DevStatusResponse(
        {
            "onOff": 1 if is_on else 0,
            "brightness": brightness,
            "color": {"r": r, "g": g, "b": b},
            "colorTemInKelvin": color_temp,
        }
    )


async def test_device_availability(
    hass: HomeAssistant,
    mock_govee_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test device availability tracks lastseen against DEVICE_TIMEOUT.

    Walks the full timeline in a single fixture: stays available below the
    timeout, goes unavailable past it, and recovers when a status response
    refreshes ``lastseen``.
    """
    _, device = await setup_light(hass, mock_govee_api)

    state = hass.states.get("light.H615A")
    assert state is not None
    assert state.state == STATE_OFF

    # Advance but stay below DEVICE_TIMEOUT: the device must remain available
    # even though no status responses have arrived.
    freezer.tick(DEVICE_TIMEOUT - SCAN_INTERVAL)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()

    state = hass.states.get("light.H615A")
    assert state is not None
    assert state.state == STATE_OFF

    # Advance past DEVICE_TIMEOUT: the device should go unavailable.
    freezer.tick(SCAN_INTERVAL * 2)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()

    state = hass.states.get("light.H615A")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    # A status response refreshes lastseen and fires the entity callback, so
    # the device recovers without waiting for another coordinator poll.
    device.update(_status_response())
    await hass.async_block_till_done()

    state = hass.states.get("light.H615A")
    assert state is not None
    assert state.state == STATE_OFF


async def test_light_unavailable_when_update_fails(
    hass: HomeAssistant,
    mock_govee_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the light is unavailable while the status request fails."""
    await setup_light(hass, mock_govee_api)

    mock_govee_api.send_update_message.side_effect = OSError
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()

    state = hass.states.get("light.H615A")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    mock_govee_api.send_update_message.side_effect = None
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()

    state = hass.states.get("light.H615A")
    assert state is not None
    assert state.state == STATE_OFF


async def test_status_reply_recovers_failed_update(
    hass: HomeAssistant,
    mock_govee_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a status reply makes the light available before the next poll."""
    _, device = await setup_light(hass, mock_govee_api)

    mock_govee_api.send_update_message.side_effect = OSError
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get("light.H615A").state == STATE_UNAVAILABLE

    device.update(_status_response(is_on=True, brightness=50))
    await hass.async_block_till_done()

    assert hass.states.get("light.H615A").state == STATE_ON


async def test_lights_recover_without_polling(
    hass: HomeAssistant,
    mock_govee_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a light recovers from the last failed poll once nothing polls."""
    disabled_entry, device = await setup_light(hass, mock_govee_api)
    hass.config_entries.async_update_entry(disabled_entry, pref_disable_polling=True)
    polling_entry, _ = await setup_light(
        hass, mock_govee_api, ip="192.168.1.101", fingerprint="polling", sku="H615B"
    )

    mock_govee_api.send_update_message.side_effect = OSError
    assert await hass.config_entries.async_unload(polling_entry.entry_id)
    # The refresh that was already scheduled fails, and none follows it.
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get("light.H615A").state == STATE_UNAVAILABLE

    mock_govee_api.send_update_message.reset_mock()
    device.update(_status_response(is_on=True, brightness=50))
    await hass.async_block_till_done()

    assert hass.states.get("light.H615A").state == STATE_ON
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    mock_govee_api.send_update_message.assert_not_called()


async def test_one_silent_device_does_not_affect_others(
    hass: HomeAssistant,
    mock_govee_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that one silent device does not pull the others unavailable."""
    await setup_light(hass, mock_govee_api, fingerprint="silent_device")
    _, chatty = await setup_light(
        hass,
        mock_govee_api,
        ip="192.168.1.101",
        fingerprint="chatty_device",
        sku="H615B",
    )

    # Tick past the timeout, but have the chatty device reply along the way.
    freezer.tick(SCAN_INTERVAL)
    chatty.update(_status_response())
    freezer.tick(DEVICE_TIMEOUT)
    chatty.update(_status_response())

    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()

    silent_state = hass.states.get("light.H615A")
    chatty_state = hass.states.get("light.H615B")
    assert silent_state is not None
    assert chatty_state is not None
    assert silent_state.state == STATE_UNAVAILABLE
    assert chatty_state.state == STATE_OFF


@pytest.mark.usefixtures("mock_network_adapters")
async def test_single_controller_for_all_adapters(
    hass: HomeAssistant, mock_govee_api: AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a single controller serves every lamp on every enabled adapter address."""

    caplog.set_level(logging.DEBUG, logger="homeassistant.components.govee_light_local")

    with patch(
        "homeassistant.components.govee_light_local.coordinator.GoveeController",
        return_value=mock_govee_api,
    ) as mock_controller:
        await setup_light(hass, mock_govee_api)
        await setup_light(
            hass, mock_govee_api, ip="192.168.1.101", fingerprint="other", sku="H615B"
        )

    assert mock_controller.call_count == 1
    assert (
        mock_controller.call_args.kwargs["listening_addresses"]
        == EXPECTED_LISTENING_ADDRESSES
    )

    assert "Adapter eth0 (enabled): ['192.168.1.2/24', '192.168.1.2/24']" in caplog.text
    assert "Adapter eth2 (disabled): ['172.16.0.5/16']" in caplog.text
    assert "Listening on port 4002: 10.0.0.7 (10.0.0.0/8)" in caplog.text
    assert "192.168.1.2 (192.168.1.0/24)" in caplog.text


@pytest.mark.usefixtures("mock_network_adapters")
async def test_setup_with_partial_bind(
    hass: HomeAssistant, mock_govee_api: AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    """Test setup succeeds when only some of the adapter addresses bind."""

    caplog.set_level(logging.DEBUG, logger="homeassistant.components.govee_light_local")

    # The controller drops what it could not bind, keeping both lists aligned.
    mock_govee_api.listening_addresses = ["192.168.1.2"]
    mock_govee_api.networks = [IPv4Network("192.168.1.0/24")]
    mock_govee_api.bind_failures = [
        ("10.0.0.7", OSError(EADDRNOTAVAIL, "Cannot assign requested address"))
    ]

    entry, _ = await setup_light(hass, mock_govee_api)

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("light.H615A") is not None

    mock_govee_api.start.assert_awaited_once_with(require_all=False)
    assert "Listening on port 4002: 192.168.1.2 (192.168.1.0/24)" in caplog.text
    assert "Not listening on 10.0.0.7: Cannot assign requested address" in caplog.text


@pytest.mark.usefixtures("mock_network_adapters")
async def test_partial_bind_is_retried(
    hass: HomeAssistant,
    mock_govee_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test addresses that failed to bind are retried once per REBIND_INTERVAL.

    Walks a single timeline: the first retry still fails and the interval
    holds across the next poll, the second retry brings the adapter back,
    and nothing is retried once every address is bound.
    """

    caplog.set_level(logging.DEBUG, logger="homeassistant.components.govee_light_local")

    mock_govee_api.listening_addresses = ["192.168.1.2"]
    mock_govee_api.networks = [IPv4Network("192.168.1.0/24")]
    mock_govee_api.bind_failures = [
        ("10.0.0.7", OSError(EADDRNOTAVAIL, "Cannot assign requested address"))
    ]

    async def rebind_failed() -> list[str]:
        if mock_govee_api.rebind_failed.await_count == 1:
            return []
        mock_govee_api.listening_addresses = ["10.0.0.7", "192.168.1.2"]
        mock_govee_api.networks = [
            IPv4Network("10.0.0.0/8"),
            IPv4Network("192.168.1.0/24"),
        ]
        mock_govee_api.bind_failures = []
        return ["10.0.0.7"]

    mock_govee_api.rebind_failed.side_effect = rebind_failed

    await setup_light(hass, mock_govee_api)
    caplog.clear()

    # Nothing is retried before REBIND_INTERVAL has elapsed.
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    mock_govee_api.rebind_failed.assert_not_awaited()

    # First retry: the address still does not bind.
    freezer.tick(REBIND_INTERVAL)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert mock_govee_api.rebind_failed.await_count == 1
    assert "Listening on port 4002" not in caplog.text

    # The next poll does not retry outside the interval.
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert mock_govee_api.rebind_failed.await_count == 1

    # Second retry: the adapter is back and the live set is logged.
    freezer.tick(REBIND_INTERVAL)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert mock_govee_api.rebind_failed.await_count == 2
    assert (
        "Listening on port 4002: 10.0.0.7 (10.0.0.0/8), 192.168.1.2 (192.168.1.0/24)"
        in caplog.text
    )

    # Everything is bound, so later polls leave the controller alone.
    freezer.tick(REBIND_INTERVAL)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert mock_govee_api.rebind_failed.await_count == 2


async def test_full_bind_is_never_retried(
    hass: HomeAssistant,
    mock_govee_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a controller that bound every address never calls rebind_failed."""

    await setup_light(hass, mock_govee_api)

    freezer.tick(REBIND_INTERVAL + SCAN_INTERVAL)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()

    mock_govee_api.rebind_failed.assert_not_awaited()


@pytest.mark.usefixtures("mock_network_adapters")
async def test_unload_waits_for_in_flight_rebind(
    hass: HomeAssistant,
    mock_govee_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test unloading lets a running rebind finish before the controller is cleaned up."""

    mock_govee_api.bind_failures = [
        ("10.0.0.7", OSError(EADDRNOTAVAIL, "Cannot assign requested address"))
    ]
    events: list[str] = []
    rebind_started = asyncio.Event()
    rebind_unblocked = asyncio.Event()

    async def rebind_failed() -> list[str]:
        rebind_started.set()
        await rebind_unblocked.wait()
        events.append("rebind_done")
        return []

    mock_govee_api.rebind_failed.side_effect = rebind_failed
    mock_govee_api.cleanup.side_effect = lambda **_: (
        events.append("cleanup") or mock_govee_api.cleanup.return_value
    )

    _entry, _ = await setup_light(hass, mock_govee_api)

    freezer.tick(REBIND_INTERVAL)
    async_fire_time_changed(hass, dt_util.utcnow())
    await rebind_started.wait()

    unload_task = hass.async_create_task(
        hass.config_entries.async_unload(_entry.entry_id)
    )
    await asyncio.sleep(0)
    # Unload is waiting on the rebind, so the controller is still untouched.
    assert events == []

    rebind_unblocked.set()
    assert await unload_task
    await hass.async_block_till_done()

    assert events == ["rebind_done", "cleanup"]


@pytest.mark.parametrize(
    "bind_failures",
    [
        pytest.param(
            [("10.0.0.7", OSError(EADDRNOTAVAIL, "Cannot assign requested address"))],
            id="after_partial_bind",
        ),
        pytest.param([], id="after_full_bind"),
    ],
)
async def test_reload_when_all_endpoints_lost(
    hass: HomeAssistant,
    mock_govee_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    bind_failures: list[tuple[str, OSError]],
) -> None:
    """Test the entries are reloaded once the controller has no live endpoint left."""

    mock_govee_api.bind_failures = bind_failures
    entry, _ = await setup_light(hass, mock_govee_api)
    other_entry, _ = await setup_light(
        hass, mock_govee_api, ip="192.168.1.101", fingerprint="other", sku="H615B"
    )
    assert mock_govee_api.start.await_count == 1

    async def start(**kwargs: Any) -> None:
        # The reloaded controller binds again.
        mock_govee_api.protocols = [MagicMock()]

    mock_govee_api.start.side_effect = start
    mock_govee_api.protocols = []

    # Past REBIND_INTERVAL so a partial bind would otherwise retry.
    freezer.tick(REBIND_INTERVAL + SCAN_INTERVAL)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()

    assert "Lost every network listener, reloading" in caplog.text
    mock_govee_api.rebind_failed.assert_not_awaited()
    # Both entries moved to the one controller that replaced the dead one.
    assert mock_govee_api.start.await_count == 2
    assert mock_govee_api.cleanup.call_count == 1
    assert entry.state is ConfigEntryState.LOADED
    assert other_entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.coordinator is other_entry.runtime_data.coordinator
    assert entry.runtime_data.coordinator.last_update_success


async def test_lost_endpoints_reload_only_served_entries(
    hass: HomeAssistant,
    mock_govee_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test only the entries of the coordinator that lost its endpoints reload."""

    entry, _ = await setup_light(hass, mock_govee_api)
    # Loaded, but not served by this coordinator, like one that finished
    # setting up on a coordinator that replaced it.
    unrelated_entry = MockConfigEntry(
        domain=DOMAIN, unique_id="unrelated", state=ConfigEntryState.LOADED
    )
    unrelated_entry.add_to_hass(hass)

    mock_govee_api.protocols = []
    mock_govee_api.send_update_message.reset_mock()
    with patch.object(
        hass.config_entries, "async_schedule_reload"
    ) as mock_schedule_reload:
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()
        # The dead coordinator no longer polls, so it does not reload them again.
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()

    mock_schedule_reload.assert_called_once_with(entry.entry_id)
    mock_govee_api.send_update_message.assert_not_called()


async def test_lost_endpoints_reload_entry_set_up_late(
    hass: HomeAssistant,
    mock_govee_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an entry that finishes setting up on a dead coordinator reloads too."""

    entry, _ = await setup_light(hass, mock_govee_api)
    late_device = create_device(
        mock_govee_api, ip="192.168.1.101", fingerprint="late", sku="H615B"
    )
    late_entry = create_entry(hass, late_device)
    scan_sent = asyncio.Event()
    mock_govee_api.send_discovery_message.side_effect = scan_sent.set

    with (
        # Longer than a poll, so the lamp is still awaited when the poll fails.
        patch(
            "homeassistant.components.govee_light_local.coordinator.DISCOVERY_TIMEOUT",
            SCAN_INTERVAL.total_seconds() * 2,
        ),
        patch.object(
            hass.config_entries, "async_schedule_reload"
        ) as mock_schedule_reload,
    ):
        setup_task = hass.async_create_task(
            hass.config_entries.async_setup(late_entry.entry_id)
        )
        await scan_sent.wait()

        mock_govee_api.protocols = []
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass, dt_util.utcnow())
        # async_block_till_done would wait for the setup still awaiting its lamp.
        for _ in range(20):
            await asyncio.sleep(0)
        mock_schedule_reload.assert_called_once_with(entry.entry_id)

        scan_reply(mock_govee_api, late_device)
        assert await setup_task

    assert late_entry.state is ConfigEntryState.LOADED
    assert mock_schedule_reload.call_args_list == [
        call(entry.entry_id),
        call(late_entry.entry_id),
    ]
