"""Tests for the Lunatone integration."""

from copy import deepcopy
from unittest.mock import AsyncMock

import aiohttp
from freezegun.api import FrozenDateTimeFactory
from lunatone_rest_api_client.models import DeviceData, FeaturesStatus, LineStatus
from lunatone_rest_api_client.models.common import Status
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.components.lunatone.const import DOMAIN
from homeassistant.components.lunatone.coordinator import (
    DEFAULT_DEVICES_UPDATE_INTERVAL,
    DEFAULT_INFO_UPDATE_INTERVAL,
)
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import setup_integration


async def test_setup(
    hass: HomeAssistant,
    mock_lunatone_info: AsyncMock,
    mock_lunatone_devices: AsyncMock,
    mock_lunatone_sensors: AsyncMock,
    mock_lunatone_scan: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the Lunatone configuration entry loading/unloading."""
    await setup_integration(hass, mock_config_entry)

    entities = hass.states.async_all(Platform.LIGHT)
    for entity_state in entities:
        entity_entry = entity_registry.async_get(entity_state.entity_id)
        assert entity_entry
        assert entity_entry == snapshot(name=f"{entity_entry.entity_id}-entry")
        assert entity_state == snapshot(name=f"{entity_entry.entity_id}-state")


async def test_device_added_after_setup(
    hass: HomeAssistant,
    mock_lunatone_info: AsyncMock,
    mock_lunatone_devices: AsyncMock,
    mock_lunatone_sensors: AsyncMock,
    mock_lunatone_scan: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a device added after setup creates an entity."""
    entity_id = "light.device_1"
    device = mock_lunatone_devices.data.devices.pop(0)

    await setup_integration(hass, mock_config_entry)

    entity = hass.states.get(entity_id)
    assert entity is None

    mock_lunatone_devices.data.devices.append(device)

    freezer.tick(DEFAULT_DEVICES_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    entity = hass.states.get(entity_id)
    assert entity


async def test_device_removed_after_setup(
    hass: HomeAssistant,
    mock_lunatone_info: AsyncMock,
    mock_lunatone_devices: AsyncMock,
    mock_lunatone_sensors: AsyncMock,
    mock_lunatone_scan: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that removing a device after setup removes its entity."""
    entity_id = "light.device_6"

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(entity_id)
    assert entity_registry.async_get(entity_id)

    mock_lunatone_devices.data.devices.pop()

    freezer.tick(DEFAULT_DEVICES_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id) is None
    assert entity_registry.async_get(entity_id) is None


async def test_light_added_before_line_device(
    hass: HomeAssistant,
    mock_lunatone_info: AsyncMock,
    mock_lunatone_devices: AsyncMock,
    mock_lunatone_sensors: AsyncMock,
    mock_lunatone_scan: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a light is added before its line device and linked later."""
    entity_id = "light.device_7"

    await setup_integration(hass, mock_config_entry)

    new_device_data = DeviceData(
        id=7,
        name="Device 7",
        line=2,
        address=0,
        features=FeaturesStatus(switchable=Status[bool](status=False)),
    )
    mock_lunatone_devices.data.devices.append(new_device_data)

    freezer.tick(DEFAULT_DEVICES_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state

    light_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{mock_config_entry.unique_id}-device7"),
        mock_config_entry.entry_id,
    )
    assert light_device
    assert light_device.via_device_id is None

    info_data = deepcopy(mock_lunatone_info.data)
    info_data.lines["2"] = deepcopy(info_data.lines["1"])
    mock_lunatone_info.data = info_data

    freezer.tick(DEFAULT_INFO_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state

    assert mock_config_entry.unique_id

    line_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{mock_config_entry.unique_id}-line2"),
        mock_config_entry.entry_id,
    )
    assert line_device

    light_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{mock_config_entry.unique_id}-device7"), mock_config_entry.entry_id
    )
    assert light_device
    assert light_device.via_device_id == line_device.id


async def test_turn_on_off(
    hass: HomeAssistant,
    mock_lunatone_info: AsyncMock,
    mock_lunatone_devices: AsyncMock,
    mock_lunatone_sensors: AsyncMock,
    mock_lunatone_scan: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the light can be turned on and off."""
    device_id = 1
    entity_id = f"light.device_{device_id}"

    await setup_integration(hass, mock_config_entry)

    async def fake_update():
        device = mock_lunatone_devices.data.devices[device_id - 1]
        device.features.switchable.status = not device.features.switchable.status

    mock_lunatone_devices.async_update.side_effect = fake_update

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_ON

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF


async def test_turn_on_off_with_connection_error(
    hass: HomeAssistant,
    mock_lunatone_info: AsyncMock,
    mock_lunatone_devices: AsyncMock,
    mock_lunatone_sensors: AsyncMock,
    mock_lunatone_scan: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a connection error is raised while turning on and off the light."""
    device_id = 1
    entity_id = f"light.device_{device_id}"

    await setup_integration(hass, mock_config_entry)

    device = mock_config_entry.runtime_data.coordinator_devices.data[0][device_id]
    device.switch_on.side_effect = aiohttp.ClientConnectionError()

    with pytest.raises(
        HomeAssistantError,
        match=f"Unable to connect to the device and turn on {entity_id}",
    ):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id, LightServiceArgument.BRIGHTNESS: 128},
            blocking=True,
        )

    device.switch_off.side_effect = aiohttp.ClientConnectionError()

    with pytest.raises(
        HomeAssistantError,
        match=f"Unable to connect to the device and turn off {entity_id}",
    ):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_OFF,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )


async def test_turn_on_off_with_brightness(
    hass: HomeAssistant,
    mock_lunatone_info: AsyncMock,
    mock_lunatone_devices: AsyncMock,
    mock_lunatone_sensors: AsyncMock,
    mock_lunatone_scan: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the light can be turned on with brightness."""
    device_id = 2
    entity_id = f"light.device_{device_id}"
    expected_brightness = 128
    brightness_percentages = iter([50.0, 0.0, 50.0])

    await setup_integration(hass, mock_config_entry)

    async def fake_update():
        brightness = next(brightness_percentages)
        device = mock_lunatone_devices.data.devices[device_id - 1]
        device.features.switchable.status = brightness > 0
        device.features.dimmable.status = brightness

    mock_lunatone_devices.async_update.side_effect = fake_update

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.BRIGHTNESS: expected_brightness,
        },
        blocking=True,
    )

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_ON
    assert state.attributes["brightness"] == expected_brightness

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF
    assert not state.attributes["brightness"]

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_ON
    assert state.attributes["brightness"] == expected_brightness


async def test_turn_on_off_broadcast(
    hass: HomeAssistant,
    mock_lunatone_info: AsyncMock,
    mock_lunatone_devices: AsyncMock,
    mock_lunatone_sensors: AsyncMock,
    mock_lunatone_scan: AsyncMock,
    mock_lunatone_dali_broadcast: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the broadcast light can be turned on and off."""
    line_id = mock_lunatone_dali_broadcast.line
    entity_id = f"light.dali_line_{line_id}"
    light_status = iter((True, True, False))

    await setup_integration(hass, mock_config_entry)

    async def fake_update():
        status = next(light_status)
        for device in mock_lunatone_devices.data.devices:
            device.features.switchable.status = (
                status if device.line == line_id else True
            )

    mock_lunatone_devices.async_update.side_effect = fake_update

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert mock_lunatone_dali_broadcast.fade_to_brightness.await_count == 1
    mock_lunatone_dali_broadcast.fade_to_brightness.assert_awaited()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_ON

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id, LightServiceArgument.BRIGHTNESS: 128},
        blocking=True,
    )

    assert mock_lunatone_dali_broadcast.fade_to_brightness.await_count == 2
    mock_lunatone_dali_broadcast.fade_to_brightness.assert_awaited()

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert mock_lunatone_dali_broadcast.fade_to_brightness.await_count == 3
    mock_lunatone_dali_broadcast.fade_to_brightness.assert_awaited()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF


async def test_turn_on_off_broadcast_last_brightness(
    hass: HomeAssistant,
    mock_lunatone_info: AsyncMock,
    mock_lunatone_devices: AsyncMock,
    mock_lunatone_sensors: AsyncMock,
    mock_lunatone_scan: AsyncMock,
    mock_lunatone_dali_broadcast: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the broadcast light can be turned on and off and last brightness is set correctly."""
    turn_on_brightness_value = 80.0
    line_id = mock_lunatone_dali_broadcast.line
    entity_id = f"light.dali_line_{line_id}"
    light_status = iter(
        (
            (True, turn_on_brightness_value),
            (False, 50.0),
            (False, 0.0),
            (True, turn_on_brightness_value),
            (False, 0.0),
        )
    )

    await setup_integration(hass, mock_config_entry)

    async def fake_update():
        is_on, brightness = next(light_status)
        for device in mock_lunatone_devices.data.devices:
            if device.line == line_id:
                device.features.switchable.status = is_on
                if device.features.dimmable is not None:
                    device.features.dimmable.status = brightness

    mock_lunatone_devices.async_update.side_effect = fake_update

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id, LightServiceArgument.BRIGHTNESS: 204},
        blocking=True,
    )

    assert mock_lunatone_dali_broadcast.fade_to_brightness.await_count == 1
    mock_lunatone_dali_broadcast.fade_to_brightness.assert_awaited_with(
        turn_on_brightness_value
    )

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_ON
    assert state.attributes["brightness"] == 204

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert mock_lunatone_dali_broadcast.fade_to_brightness.await_count == 2
    mock_lunatone_dali_broadcast.fade_to_brightness.assert_awaited()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert mock_lunatone_dali_broadcast.fade_to_brightness.await_count == 3
    mock_lunatone_dali_broadcast.fade_to_brightness.assert_awaited()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert mock_lunatone_dali_broadcast.fade_to_brightness.await_count == 4
    mock_lunatone_dali_broadcast.fade_to_brightness.assert_awaited_with(
        turn_on_brightness_value
    )

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_ON
    assert state.attributes["brightness"] == 204

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert mock_lunatone_dali_broadcast.fade_to_brightness.await_count == 5
    mock_lunatone_dali_broadcast.fade_to_brightness.assert_awaited()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF


async def test_turn_on_off_broadcast_with_connection_error(
    hass: HomeAssistant,
    mock_lunatone_info: AsyncMock,
    mock_lunatone_devices: AsyncMock,
    mock_lunatone_sensors: AsyncMock,
    mock_lunatone_scan: AsyncMock,
    mock_lunatone_dali_broadcast: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a connection error is raised while turning on and off the broadcast light."""
    line_id = mock_lunatone_dali_broadcast.line
    entity_id = f"light.dali_line_{line_id}"

    await setup_integration(hass, mock_config_entry)

    mock_lunatone_dali_broadcast.fade_to_brightness.side_effect = (
        aiohttp.ClientConnectionError()
    )

    with pytest.raises(
        HomeAssistantError,
        match=f"Unable to connect to the device and turn on {entity_id}",
    ):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id, LightServiceArgument.BRIGHTNESS: 128},
            blocking=True,
        )

    mock_lunatone_dali_broadcast.fade_to_brightness.side_effect = (
        aiohttp.ClientConnectionError()
    )

    with pytest.raises(
        HomeAssistantError,
        match=f"Unable to connect to the device and turn off {entity_id}",
    ):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_OFF,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )


async def test_line_broadcast_available_status(
    hass: HomeAssistant,
    mock_lunatone_info: AsyncMock,
    mock_lunatone_devices: AsyncMock,
    mock_lunatone_sensors: AsyncMock,
    mock_lunatone_scan: AsyncMock,
    mock_lunatone_dali_broadcast: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test if the broadcast light is available."""
    line_id = str(mock_lunatone_dali_broadcast.line)
    entity_id = f"light.dali_line_{line_id}"
    line_status = iter((LineStatus.NOT_REACHABLE, LineStatus.OK))

    await setup_integration(hass, mock_config_entry)

    async def fake_update():
        info_data = deepcopy(mock_lunatone_info.data)
        info_data.lines[line_id].line_status = next(line_status)
        mock_lunatone_info.data = info_data

    mock_lunatone_info.async_update.side_effect = fake_update

    state = hass.states.get(entity_id)
    assert state
    assert state.state != STATE_UNAVAILABLE

    freezer.tick(DEFAULT_INFO_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNAVAILABLE

    freezer.tick(DEFAULT_INFO_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state
    assert state.state != STATE_UNAVAILABLE


@pytest.mark.parametrize(
    "color_temp_kelvin",
    [10000, 5000, 1000],
)
async def test_turn_on_with_color_temperature(
    hass: HomeAssistant,
    mock_lunatone_info: AsyncMock,
    mock_lunatone_devices: AsyncMock,
    mock_lunatone_sensors: AsyncMock,
    mock_lunatone_scan: AsyncMock,
    mock_config_entry: MockConfigEntry,
    color_temp_kelvin: int,
) -> None:
    """Test the color temperature of the light can be set."""
    device_id = 3
    entity_id = f"light.device_{device_id}"

    await setup_integration(hass, mock_config_entry)

    async def fake_update():
        device = mock_lunatone_devices.data.devices[device_id - 1]
        device.features.switchable.status = True
        device.features.color_kelvin.status = float(color_temp_kelvin)

    mock_lunatone_devices.async_update.side_effect = fake_update

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.COLOR_TEMP_KELVIN: color_temp_kelvin,
        },
        blocking=True,
    )

    state = hass.states.get(entity_id)
    assert state
    assert (
        state.attributes[LightEntityStateAttribute.COLOR_TEMP_KELVIN]
        == color_temp_kelvin
    )


@pytest.mark.parametrize(
    "rgb_color",
    [(255, 128, 0), (0, 255, 128), (128, 0, 255)],
)
async def test_turn_on_with_rgb_color(
    hass: HomeAssistant,
    mock_lunatone_info: AsyncMock,
    mock_lunatone_devices: AsyncMock,
    mock_lunatone_sensors: AsyncMock,
    mock_lunatone_scan: AsyncMock,
    mock_config_entry: MockConfigEntry,
    rgb_color: tuple[int, int, int],
) -> None:
    """Test the RGB color of the light can be set."""
    device_id = 4
    entity_id = f"light.device_{device_id}"

    await setup_integration(hass, mock_config_entry)

    async def fake_update():
        device = mock_lunatone_devices.data.devices[device_id - 1]
        device.features.switchable.status = True
        device.features.color_rgb.status.red = rgb_color[0] / 255
        device.features.color_rgb.status.green = rgb_color[1] / 255
        device.features.color_rgb.status.blue = rgb_color[2] / 255

    mock_lunatone_devices.async_update.side_effect = fake_update

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.RGB_COLOR: rgb_color,
        },
        blocking=True,
    )

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes[LightEntityStateAttribute.RGB_COLOR] == rgb_color


@pytest.mark.parametrize(
    "rgbw_color",
    [(255, 128, 0, 255), (0, 255, 128, 128), (128, 0, 255, 0)],
)
async def test_turn_on_with_rgbw_color(
    hass: HomeAssistant,
    mock_lunatone_info: AsyncMock,
    mock_lunatone_devices: AsyncMock,
    mock_lunatone_sensors: AsyncMock,
    mock_lunatone_scan: AsyncMock,
    mock_config_entry: MockConfigEntry,
    rgbw_color: tuple[int, int, int, int],
) -> None:
    """Test the RGBW color of the light can be set."""
    device_id = 5
    entity_id = f"light.device_{device_id}"

    await setup_integration(hass, mock_config_entry)

    async def fake_update():
        device = mock_lunatone_devices.data.devices[device_id - 1]
        device.features.switchable.status = True
        device.features.color_rgb.status.red = rgbw_color[0] / 255
        device.features.color_rgb.status.green = rgbw_color[1] / 255
        device.features.color_rgb.status.blue = rgbw_color[2] / 255
        device.features.color_waf.status.white = rgbw_color[3] / 255

    mock_lunatone_devices.async_update.side_effect = fake_update

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.RGBW_COLOR: rgbw_color,
        },
        blocking=True,
    )

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes[LightEntityStateAttribute.RGBW_COLOR] == rgbw_color
