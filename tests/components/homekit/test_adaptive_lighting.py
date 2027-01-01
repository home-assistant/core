"""Test the adaptive lighting transition protocol of the HomeKit bridge."""

import asyncio
import base64
from datetime import timedelta
import json
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

from freezegun.api import FrozenDateTimeFactory
from pyhap.adaptive_lighting import (
    ADAPTIVE_LIGHTING_CHARS,
    CHAR_ACTIVE_TRANSITION_COUNT,
    CHAR_SUPPORTED_TRANSITION_CONFIGURATION,
    CHAR_TRANSITION_CONTROL,
    STATE_KEY,
)
from pyhap.const import (
    HAP_REPR_AID,
    HAP_REPR_CHARS,
    HAP_REPR_IID,
    HAP_REPR_VALUE,
    HAP_REPR_WRITE_RESPONSE,
)
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_mqtt_message,
    async_fire_time_changed,
    async_mock_service,
    setup_test_component_platform,
)
from pytest_homeassistant.typing import MqttMockHAClientGenerator

from homeassistant.components.homekit import STATUS_RUNNING, STATUS_STOPPED, HomeKit
from homeassistant.components.homekit.accessories import HomeBridge, HomeDriver
from homeassistant.components.homekit.aidmanager import AccessoryAidStorage
from homeassistant.components.homekit.const import (
    CHAR_BRIGHTNESS,
    CHAR_COLOR_TEMPERATURE,
    CHAR_HUE,
    CHAR_ON,
    CONF_ADAPTIVE_LIGHTING,
    DOMAIN,
    HOMEKIT_MODE_ACCESSORY,
    HOMEKIT_MODE_BRIDGE,
    SERV_LIGHTBULB,
)
from homeassistant.components.homekit.services import HomeKitService
from homeassistant.components.homekit.type_lights import (
    CHANGE_COALESCE_TIME_WINDOW,
    Light,
)
from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightEntityCapabilityAttribute,
    LightEntityStateAttribute,
    LightServiceArgument,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_GROUP_ENTITIES,
    ATTR_SERVICE,
    CONF_NAME,
    CONF_PORT,
    STATE_OFF,
    STATE_ON,
    CommonServiceArgument,
)
from homeassistant.core import Event, HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entityfilter import generate_filter
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.color import color_temperature_to_rgbww

from .test_homekit import _mock_homekit
from .util import PATH_HOMEKIT, async_init_entry

from tests.components.light.common import MockLight

# A real schedule written by the Home app to a colour temperature light. The
# curve covers 24 hours in 42 points and asks for an update every 60 seconds.
TRANSITION_CONTROL_WRITE = (
    "Av8B/wEBDQImARDE8z2pY8lMD4uJbDajPu+eAgiCLNrVvAAAAAMI7Ig7PwjVT4kDAQEF/wEP"
    "AQQXbEG/AgQcx/1DAwEAAAABEgEEMzMzvwIEAID9QwMEwLAHAAAAARIBBGzBFr8CBMdx+0MD"
    "BEB3GwAAAAESAQT1SR+/AgRyHP1DAwRAdxsAAAABGAEEbMEWvwIEx/H5QwMEQHcbAAQEgMuk"
    "AAAAARIBBLZgC78CBOS49UMDBEB3GwAAAAESAQTv7u6+AgRVVe9DAwRAdxsAAAABEgEEchzH"
    "vgIEx3HoQwMEQHcbAAAAARIBBJqZmb4CBACA4UMDBEB3GwAAAAESAQQC/83MAf9MvgIEAADa"
    "QwMEQHcbAAAAARIBBM3MzL0CBAAA00MDBEB3GwAAAAESAQSJiAi9AgQF/6sqzEMDBEB3GwAA"
    "AAESAQRhCza9AgTkOMZDAwRAdxsAAAABEgEE9UkfvgIEHMfAQwMEQHcbAAAAARIBBGELtr4C"
    "BBzHu0MDBEB3GwAAAAESAQTkOA6/AgQcR7dDAwRAdxsAAAABEgEE6ZM+vwIE5LizQwMEQHcb"
    "AAAAARIBBFuwhb8CBOQ4sUMDBEB3GwAAAAESAQQ5jqO/AgSO469DAwRAdxsAAAABEgEEjuO4"
    "vwIE5DivQwMEQHcbAAAAARIBBKVPur8CBBxHrgL/QwMEQAH/dxsAAAABEgEEpU+6vwIEHMet"
    "QwMEQHcbAAAAARIBBLy7u78CBFXVrUMDBEB3GwAAAAEF/xIBBKVPur8CBBzHrUMDBEB3GwAA"
    "AAEYAQS8u7u/AgRV1a1DAwRAdxsABASA7jYAAAABEgEEpU+6vwIEHMetQwMEQHcbAAAAARIB"
    "BHd3t78CBKsqrkMDBEB3GwAAAAESAQQGW7C/AgSO465DAwRAdxsAAAABEgEEZmamvwIEAICw"
    "QwMEQHcbAAAAARIBBJqZmb8CBAAAskMDBEB3GwAAAAESAQTNzIy/AgQAALVDAwRAdxsAAAAB"
    "EgEE0id9vwIEx3G4QwMEAv9AdxsAAAAB9wESAQSUPmm/AgQ5jr1DAwRAdxsAAAABEgEEMzMz"
    "vwIEAADEQwMEQHcbAAAAARIBBFuwBb8FtwIEchzMQwMEQHcbAAAAARIBBAZbML8CBMfx10MD"
    "BEB3GwAAAAESAQRyHEe/AgSOY+NDAwRAdxsAAAABEgEEsAVbvwIEHMfuQwMEQHcbAAAAARIB"
    "BLAFW78CBBxH+EMDBEB3GwAAAAESAQTv7m6/AgSrqv5DAwRAdxsAAAABEgEE3t1dvwIEVVX+"
    "QwMEQHcbAAAAARIBBBdsQb8CBBzH/UMDBIDGEwACAQoDDAEECgAAAAIEZAAAAAYCYOoIBMAn"
    "CQA="
)


async def _setup_light(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    state: str = STATE_ON,
    schedule: dict[str, Any] | None = None,
) -> Light:
    """Create a light accessory with adaptive lighting enabled."""
    entity_id = "light.demo"
    hass.states.async_set(
        entity_id,
        state,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP
            ],
            LightEntityStateAttribute.BRIGHTNESS: 255,
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 4000,
        },
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", entity_id, 1, {CONF_ADAPTIVE_LIGHTING: True})
    hk_driver.add_accessory(acc)
    if schedule is not None:
        hk_driver.accessory_state(1)[STATE_KEY] = schedule
    acc.run()
    await hass.async_block_till_done()
    return acc


async def _write_control(acc: Light, value: str) -> str | None:
    """Write the transition control characteristic as the Home app would.

    Goes through the driver's write path so the characteristic's delegate
    runs, like a controller's request. Returns the write response the
    characteristic answers, if any.
    """
    char_control = acc.get_service(SERV_LIGHTBULB).get_characteristic(
        CHAR_TRANSITION_CONTROL
    )
    response = await acc.driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_control.to_HAP()[HAP_REPR_IID],
                    HAP_REPR_VALUE: value,
                    HAP_REPR_WRITE_RESPONSE: True,
                }
            ]
        },
        "mock_addr",
    )
    if response is None:
        return None
    return next(
        (
            result[HAP_REPR_VALUE]
            for result in response[HAP_REPR_CHARS]
            if HAP_REPR_VALUE in result
        ),
        None,
    )


def _fire_light_coalesce(hass: HomeAssistant) -> None:
    """Fire the timer that coalesces light characteristic writes into a call."""
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=CHANGE_COALESCE_TIME_WINDOW)
    )


async def _wait_for_light_coalesce(hass: HomeAssistant) -> None:
    """Wait for the light characteristic writes to be coalesced into a call."""
    _fire_light_coalesce(hass)
    await hass.async_block_till_done()


def _active_transitions(acc: Light) -> int:
    """Return how many schedules the light says it is running."""
    service = acc.get_service(SERV_LIGHTBULB)
    return service.get_characteristic(CHAR_ACTIVE_TRANSITION_COUNT).value


async def _read_control(acc: Light) -> str:
    """Read the transition control characteristic the way the Home app does."""
    char_control = acc.get_service(SERV_LIGHTBULB).get_characteristic(
        CHAR_TRANSITION_CONTROL
    )
    # A different client address: the writing client would read its write
    # response back instead of the delegate's fresh status.
    response = await acc.driver.async_get_characteristics(
        [f"{acc.aid}.{char_control.to_HAP()[HAP_REPR_IID]}"], "other_addr"
    )
    return next(
        char[HAP_REPR_VALUE]
        for char in response[HAP_REPR_CHARS]
        if HAP_REPR_VALUE in char
    )


async def test_the_accessory_advertises_adaptive_lighting(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A light configured for adaptive lighting exposes the three characteristics."""
    acc = await _setup_light(hass, hk_driver)

    assert _active_transitions(acc) == 0
    supported = acc.get_service(SERV_LIGHTBULB).get_characteristic(
        CHAR_SUPPORTED_TRANSITION_CONFIGURATION
    )
    assert base64.b64decode(supported.value)


async def test_adaptive_lighting_is_off_without_the_option(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A default light exposes no adaptive lighting characteristics."""
    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.COLOR_TEMP]},
    )
    acc = Light(hass, hk_driver, "Light", "light.demo", 1, {})
    assert not set(ADAPTIVE_LIGHTING_CHARS) & set(acc.chars)


@pytest.mark.parametrize(
    ("color_mode", "adaptive_offered"),
    [
        (ColorMode.COLOR_TEMP, True),
        (ColorMode.RGBWW, True),
        (ColorMode.RGBW, False),
        (ColorMode.WHITE, False),
    ],
)
async def test_adaptive_lighting_needs_an_adjustable_colour_temperature(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    color_mode: ColorMode,
    adaptive_offered: bool,
) -> None:
    """WHITE and RGBW lights only select the white channel, so there is no curve."""
    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [color_mode],
            LightEntityStateAttribute.BRIGHTNESS: 255,
        },
    )
    await hass.async_block_till_done()
    acc = Light(
        hass, hk_driver, "Light", "light.demo", 1, {CONF_ADAPTIVE_LIGHTING: True}
    )

    assert (set(ADAPTIVE_LIGHTING_CHARS) <= set(acc.chars)) is adaptive_offered


class _NarrowRgbwwLight(MockLight):
    """An RGBWW light whose white channels stop at 2700 K."""

    @property
    def min_color_temp_kelvin(self) -> int:
        """Return the temperature of the warm channel."""
        return 2700

    @property
    def max_color_temp_kelvin(self) -> int:
        """Return the temperature of the cold channel."""
        return 6500


async def test_rgbww_schedule_uses_the_range_of_its_white_channels(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A light without the colour temperature mode publishes no limits."""
    light = _NarrowRgbwwLight("demo", STATE_ON, {ColorMode.RGBWW})
    setup_test_component_platform(hass, LIGHT_DOMAIN, [light])
    assert await async_setup_component(
        hass, LIGHT_DOMAIN, {LIGHT_DOMAIN: {"platform": "test"}}
    )
    await hass.async_block_till_done()
    acc = Light(
        hass, hk_driver, "Light", light.entity_id, 1, {CONF_ADAPTIVE_LIGHTING: True}
    )
    hk_driver.add_accessory(acc)

    acc.run()
    await _write_control(acc, TRANSITION_CONTROL_WRITE)
    await hass.async_block_till_done()

    assert acc.char_color_temp.properties["minValue"] == 153
    assert acc.char_color_temp.properties["maxValue"] == 370
    _, data = light.last_call("turn_on")
    assert data[LightServiceArgument.RGBWW_COLOR] == color_temperature_to_rgbww(
        2702, 255, 2700, 6500
    )


async def test_manual_rgbww_temperature_preserves_brightness(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Manual RGBWW writes apply brightness separately from the white mix."""
    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.RGBWW]},
    )
    acc = Light(
        hass, hk_driver, "Light", "light.demo", 1, {CONF_ADAPTIVE_LIGHTING: True}
    )
    hk_driver.add_accessory(acc)
    acc.run()
    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_chars(hass, hk_driver, acc, {"color_temp": 250, "brightness": 60})
    (call,) = calls
    assert call.data[LightServiceArgument.BRIGHTNESS_PCT] == 60
    _, _, _, cold, warm = call.data[LightServiceArgument.RGBWW_COLOR]
    assert min(cold, warm) > 0
    assert max(cold, warm) == 255


async def test_a_schedule_is_restored_after_a_restart(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The saved schedule is resumed without waiting for the Home app."""
    acc = await _setup_light(hass, hk_driver)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(acc, TRANSITION_CONTROL_WRITE)
    assert STATE_KEY in hk_driver.accessory_state(1)

    acc.async_stop()
    restarted = Light(
        hass, hk_driver, "Light", "light.demo", 1, {CONF_ADAPTIVE_LIGHTING: True}
    )
    hk_driver.add_accessory(restarted)
    restarted.run()
    await hass.async_block_till_done()

    assert _active_transitions(restarted) == 1


async def test_disabling_adaptive_lighting_drops_the_stored_schedule(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A restart without the option clears the schedule for good."""
    acc = await _setup_light(hass, hk_driver)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(acc, TRANSITION_CONTROL_WRITE)
    assert STATE_KEY in hk_driver.accessory_state(1)

    acc.async_stop()
    disabled = Light(hass, hk_driver, "Light", "light.demo", 1, None)
    hk_driver.add_accessory(disabled)
    disabled.run()
    await hass.async_block_till_done()

    assert STATE_KEY not in hk_driver.accessory_state(1)

    disabled.async_stop()
    re_enabled = Light(
        hass, hk_driver, "Light", "light.demo", 1, {CONF_ADAPTIVE_LIGHTING: True}
    )
    hk_driver.add_accessory(re_enabled)
    re_enabled.run()
    await hass.async_block_till_done()

    assert _active_transitions(re_enabled) == 0


@pytest.mark.parametrize(
    "group_attribute",
    [
        pytest.param({ATTR_ENTITY_ID: ["light.kitchen"]}, id="entity-members"),
        pytest.param({ATTR_GROUP_ENTITIES: ["light.kitchen"]}, id="group-members"),
        pytest.param({"is_hue_group": True}, id="hue-v1"),
    ],
)
async def test_adaptive_lighting_is_not_offered_on_a_group(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    caplog: pytest.LogCaptureFixture,
    group_attribute: dict[str, Any],
) -> None:
    """The group stays an ordinary light, and the log says what to do instead."""
    await _setup_light(hass, hk_driver)
    assert "not supported on groups" not in caplog.text
    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {
            **hass.states.get("light.demo").attributes,
            **group_attribute,
        },
    )

    group = Light(
        hass, hk_driver, "Light", "light.demo", 2, {CONF_ADAPTIVE_LIGHTING: True}
    )

    assert group.adaptive_lighting is None
    assert not set(ADAPTIVE_LIGHTING_CHARS) & set(group.chars)
    assert "light.demo: ignoring adaptive_lighting" in caplog.text


async def test_stopping_the_accessory_cancels_the_updates(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A bridge reload tears the accessory down; the old controller goes quiet."""
    acc = await _setup_light(hass, hk_driver)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    assert len(call_turn_on) == 1

    acc.async_stop()
    # A stopped controller ignores evaluations, like the cancelled timer.
    _let_time_pass(hass, 60)
    await hass.async_block_till_done()
    await _wait_for_light_coalesce(hass)

    assert len(call_turn_on) == 1
    # The schedule is kept for the accessory that replaces this one.
    assert STATE_KEY in hk_driver.accessory_state(1)


async def _send_chars(
    hk_driver: HomeDriver, acc: Light, writes: dict[str, int]
) -> None:
    """Send light characteristic writes as the Home app would, without waiting."""
    names = {
        "on": CHAR_ON,
        "brightness": CHAR_BRIGHTNESS,
        "color_temp": CHAR_COLOR_TEMPERATURE,
        "hue": CHAR_HUE,
    }
    service = acc.get_service(SERV_LIGHTBULB)
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: service.get_characteristic(names[name]).to_HAP()[
                        HAP_REPR_IID
                    ],
                    HAP_REPR_VALUE: value,
                }
                for name, value in writes.items()
            ]
        },
        "mock_addr",
    )


async def _write_chars(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    acc: Light,
    writes: dict[str, int],
) -> None:
    """Write light characteristics as the Home app would."""
    await _send_chars(hk_driver, acc, writes)
    await _wait_for_light_coalesce(hass)


@pytest.mark.usefixtures("mock_async_zeroconf")
async def test_unpairing_disarms_adaptive_lighting(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """The unpair service drops the schedule like the controller unpair."""
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_NAME: "mock_name", CONF_PORT: 12345}
    )
    entity_id = "light.demo"
    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP
            ],
            LightEntityStateAttribute.BRIGHTNESS: 255,
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 4000,
        },
    )
    homekit = _mock_homekit(hass, entry, HOMEKIT_MODE_BRIDGE)

    with (
        patch(f"{PATH_HOMEKIT}.HomeKit", return_value=homekit),
        patch("pyhap.accessory_driver.AccessoryDriver.async_start"),
        patch("pyhap.accessory_driver.AccessoryDriver.persist"),
        patch("pyhap.util.get_local_address", return_value="10.10.10.10"),
    ):
        await async_init_entry(hass, entry)

        aid = homekit.aid_storage.get_or_allocate_aid_for_entity_id(entity_id)
        acc = Light(
            hass,
            homekit.driver,
            "Light",
            entity_id,
            aid,
            {CONF_ADAPTIVE_LIGHTING: True},
        )
        homekit.bridge.accessories = {aid: acc}
        acc.run()
        await hass.async_block_till_done()

        async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
        await _write_control(acc, TRANSITION_CONTROL_WRITE)
        await _wait_for_light_coalesce(hass)
        assert _active_transitions(acc) == 1
        assert STATE_KEY in homekit.driver.accessory_state(aid)

        state = homekit.driver.state
        state.add_paired_client(str(uuid4()).encode(), "any", b"1")
        homekit.status = STATUS_RUNNING
        homekit.driver.aio_stop_event = MagicMock()

        formatted_mac = dr.format_mac(state.mac)
        hk_bridge_dev = device_registry.async_get_device_by_connection(
            (dr.CONNECTION_NETWORK_MAC, formatted_mac), entry.entry_id
        )

        await hass.services.async_call(
            DOMAIN,
            HomeKitService.UNPAIR,
            {CommonServiceArgument.DEVICE_ID: hk_bridge_dev.id},
            blocking=True,
        )
        await hass.async_block_till_done()

        assert state.paired_clients == {}
        assert _active_transitions(acc) == 0
        assert STATE_KEY not in homekit.driver.accessory_state(aid)
        homekit.status = STATUS_STOPPED


async def test_driver_unpair_disarms_adaptive_lighting(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Removing the last client through the driver also disarms."""
    acc = await _setup_light(hass, hk_driver)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    assert _active_transitions(acc) == 1
    assert STATE_KEY in hk_driver.accessory_state(1)

    client_uuid = uuid4()
    hk_driver.state.add_paired_client(str(client_uuid).encode(), b"public", b"1")
    hk_driver.advertise = False
    with patch("homeassistant.components.homekit.accessories.async_show_setup_message"):
        hk_driver.unpair(client_uuid)

    assert hk_driver.state.paired_clients == {}
    assert _active_transitions(acc) == 0
    assert STATE_KEY not in hk_driver.accessory_state(1)


@pytest.mark.usefixtures("freezer")
async def test_a_point_the_light_rejected_is_sent_again_by_the_next_update(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The retry reaches the light as a service call, whatever the controller keeps."""
    acc = await _setup_light(hass, hk_driver)
    rejected: list[ServiceCall] = []

    async def unreachable_turn_on(call: ServiceCall) -> None:
        rejected.append(call)
        raise HomeAssistantError("The bulb is unreachable")

    hass.services.async_register(LIGHT_DOMAIN, "turn_on", unreachable_turn_on)
    await _write_control(acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    assert len(rejected) == 1

    landed = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    _let_time_pass(hass, 60)
    await _wait_for_light_coalesce(hass)

    assert len(landed) == 1
    assert landed[0].data == rejected[0].data


def _let_time_pass(hass: HomeAssistant, seconds: int) -> None:
    """Fire the timers that fall due after the given time."""
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))


async def test_homekit_brightness_adjusts_schedule(
    hass: HomeAssistant, hk_driver: HomeDriver, events: list[Event]
) -> None:
    """A HomeKit brightness write reaches the light and changes the scheduled colour."""
    acc = await _setup_light(hass, hk_driver)
    writes: list[ServiceCall] = []

    async def turn_on(call: ServiceCall) -> None:
        writes.append(call)
        state = hass.states.get(acc.entity_id)
        assert state is not None
        if LightServiceArgument.BRIGHTNESS_PCT in call.data:
            hass.states.async_set(
                acc.entity_id,
                STATE_ON,
                {**state.attributes, LightEntityStateAttribute.BRIGHTNESS: 26},
                context=call.context,
            )

    hass.services.async_register(LIGHT_DOMAIN, "turn_on", turn_on)
    assert await _write_control(acc, TRANSITION_CONTROL_WRITE)
    assert await _read_control(acc)
    await _write_chars(hass, hk_driver, acc, {"brightness": 10})

    first, brightness, adjusted = writes
    assert first.data[LightServiceArgument.COLOR_TEMP_KELVIN] == 2314
    assert brightness.data[LightServiceArgument.BRIGHTNESS_PCT] == 10
    assert adjusted.data[LightServiceArgument.COLOR_TEMP_KELVIN] == 2000
    assert _active_transitions(acc) == 1
    assert [event.data[ATTR_SERVICE] for event in events] == ["turn_on"]


@pytest.mark.parametrize(
    "off",
    [
        pytest.param({"on": 0}, id="on-characteristic"),
        pytest.param({"brightness": 0}, id="zero-brightness"),
        pytest.param({"on": 1, "brightness": 0}, id="on-with-zero-brightness"),
    ],
)
async def test_schedule_follows_light_power(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    freezer: FrozenDateTimeFactory,
    off: dict[str, int],
) -> None:
    """An armed schedule applies only while the entity is on."""
    acc = await _setup_light(hass, hk_driver, state=STATE_OFF)
    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    off_calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_off")
    await _write_control(acc, TRANSITION_CONTROL_WRITE)
    assert _active_transitions(acc) == 1
    assert not calls

    state = hass.states.get(acc.entity_id)
    assert state is not None
    hass.states.async_set(acc.entity_id, STATE_ON, state.attributes)
    await hass.async_block_till_done()
    assert calls[0].data[LightServiceArgument.COLOR_TEMP_KELVIN] == 2314
    assert acc.char_color_temp.value == 432
    assert not off_calls

    await _write_chars(hass, hk_driver, acc, off)
    freezer.tick(timedelta(minutes=2))
    _let_time_pass(hass, 0)
    await hass.async_block_till_done()
    assert len(off_calls) == len(calls) == 1
    assert _active_transitions(acc) == 1


@pytest.mark.parametrize(
    ("writes", "service_arg", "expected"),
    [
        pytest.param(
            {"color_temp": 250},
            LightServiceArgument.COLOR_TEMP_KELVIN,
            4000,
            id="temperature",
        ),
        pytest.param({"hue": 60}, LightServiceArgument.HS_COLOR, (60, 75), id="hue"),
    ],
)
async def test_manual_homekit_colour_ends_schedule(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    writes: dict[str, int],
    service_arg: LightServiceArgument,
    expected: int | tuple[int, int],
) -> None:
    """Choosing a colour on the accessory disables the active transition."""
    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP,
                ColorMode.HS,
            ],
            LightEntityStateAttribute.BRIGHTNESS: 255,
        },
    )
    acc = Light(
        hass, hk_driver, "Light", "light.demo", 1, {CONF_ADAPTIVE_LIGHTING: True}
    )
    hk_driver.add_accessory(acc)
    acc.run()
    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(acc, TRANSITION_CONTROL_WRITE)
    await hass.async_block_till_done()
    assert _active_transitions(acc) == 1
    await _write_chars(hass, hk_driver, acc, writes)

    assert _active_transitions(acc) == 0
    assert await _read_control(acc) == ""
    assert STATE_KEY not in hk_driver.accessory_state(1)
    _, manual = calls
    assert manual.data[service_arg] == expected


async def test_disabling_transition_preserves_power(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A transition control write is consumed by the protocol controller."""
    acc = await _setup_light(hass, hk_driver)
    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    off_calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_off")
    await _write_control(acc, TRANSITION_CONTROL_WRITE)
    await hass.async_block_till_done()
    await _write_control(acc, "")
    await _wait_for_light_coalesce(hass)

    assert _active_transitions(acc) == 0
    assert not off_calls
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("writes", "expected"),
    [
        pytest.param({"on": 0}, ("turn_off", None), id="off"),
        pytest.param({"color_temp": 250}, ("turn_on", 4000), id="manual-colour"),
    ],
)
async def test_manual_write_follows_in_flight_adaptive_write(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    writes: dict[str, int],
    expected: tuple[str, int | None],
) -> None:
    """An older scheduled write cannot finish after a manual command on its accessory."""
    acc = await _setup_light(hass, hk_driver)
    started = asyncio.Event()
    release = asyncio.Event()
    completed: list[tuple[str, int | None]] = []

    async def service(call: ServiceCall) -> None:
        temperature = call.data.get(LightServiceArgument.COLOR_TEMP_KELVIN)
        if temperature == 2314:
            started.set()
            await release.wait()
        completed.append((call.service, temperature))

    hass.services.async_register(LIGHT_DOMAIN, "turn_on", service)
    hass.services.async_register(LIGHT_DOMAIN, "turn_off", service)
    await _write_control(acc, TRANSITION_CONTROL_WRITE)
    await asyncio.sleep(0)
    try:
        assert started.is_set()
        await _send_chars(hk_driver, acc, writes)
        _fire_light_coalesce(hass)
        await asyncio.sleep(0)
        assert not completed
    finally:
        release.set()
    await hass.async_block_till_done()

    assert completed == [("turn_on", 2314), expected]


@pytest.mark.parametrize(
    ("first", "latest", "brightness"),
    [
        pytest.param({"brightness": 0}, {"on": 1}, None, id="on-after-zero"),
        pytest.param({"on": 0}, {"brightness": 37}, 37, id="brightness-after-off"),
    ],
)
async def test_latest_power_write_wins_across_batches(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    first: dict[str, int],
    latest: dict[str, int],
    brightness: int | None,
) -> None:
    """A queued Off from an earlier batch cannot override a newer On."""
    acc = await _setup_light(hass, hk_driver)
    entered = asyncio.Event()
    release = asyncio.Event()
    calls: list[ServiceCall] = []

    async def turn_on(call: ServiceCall) -> None:
        calls.append(call)
        entered.set()
        await release.wait()

    hass.services.async_register(LIGHT_DOMAIN, "turn_on", turn_on)
    off_calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_off")
    await _write_control(acc, TRANSITION_CONTROL_WRITE)
    await asyncio.sleep(0)
    try:
        assert entered.is_set()
        await _send_chars(hk_driver, acc, first)
        _fire_light_coalesce(hass)
        await asyncio.sleep(0)
        await _send_chars(hk_driver, acc, latest)
        _fire_light_coalesce(hass)
        await asyncio.sleep(0)
        assert len(calls) == 1
        assert not off_calls
    finally:
        release.set()
    await hass.async_block_till_done()

    _, manual = calls
    assert manual.data.get(LightServiceArgument.BRIGHTNESS_PCT) == brightness
    assert not off_calls


async def _setup_reload(
    hass: HomeAssistant, hk_driver: HomeDriver, homekit_mode: str
) -> HomeKit:
    """Set up an adaptive light for accessory replacement."""
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    entity_id = "light.demo"
    config = {CONF_ADAPTIVE_LIGHTING: True}
    homekit = HomeKit(
        hass,
        name="Test HomeKit",
        port=12345,
        ip_address=None,
        entity_filter=generate_filter([], [], [entity_id], []),
        exclude_accessory_mode=False,
        entity_config={entity_id: config},
        homekit_mode=homekit_mode,
        advertise_ips=[],
        entry_id=entry.entry_id,
        entry_title=entry.title,
    )
    homekit.driver = hk_driver
    homekit.aid_storage = AccessoryAidStorage(hass, entry)
    await homekit.aid_storage.async_initialize()
    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP
            ],
            LightEntityStateAttribute.BRIGHTNESS: 255,
        },
    )
    return homekit


async def test_bridge_reload_preserves_write_order(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A bridged replacement retains the schedule and the pending Off."""
    homekit = await _setup_reload(hass, hk_driver, HOMEKIT_MODE_BRIDGE)
    homekit.bridge = HomeBridge(hass, hk_driver, "Test HomeKit")
    hk_driver.add_accessory(homekit.bridge)
    state = hass.states.get("light.demo")
    assert state is not None
    acc = homekit.add_bridge_accessory(state)
    assert isinstance(acc, Light)
    await _reload_with_pending_off(
        hass, hk_driver, homekit, acc, {"on": 0}, ColorMode.COLOR_TEMP
    )
    assert homekit.bridge.accessories[acc.aid] is not acc
    assert STATE_KEY in hk_driver.accessory_state(acc.aid)


async def test_accessory_reload_loses_dimming(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Losing dimming preserves a pending Off but clears the schedule."""
    homekit = await _setup_reload(hass, hk_driver, HOMEKIT_MODE_ACCESSORY)
    acc = Light(
        hass, hk_driver, "Light", "light.demo", 1, {CONF_ADAPTIVE_LIGHTING: True}
    )
    hk_driver.add_accessory(acc)
    await _reload_with_pending_off(
        hass, hk_driver, homekit, acc, {"brightness": 0}, ColorMode.ONOFF
    )
    assert hk_driver.accessory is not acc
    assert STATE_KEY not in hk_driver.accessory_state(acc.aid)


async def _reload_with_pending_off(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    homekit: HomeKit,
    acc: Light,
    off: dict[str, int],
    new_mode: ColorMode,
) -> None:
    """Replace the light while a scheduled write blocks a subsequent Off."""
    entity_id = acc.entity_id
    state = hass.states.get(entity_id)
    assert state is not None
    acc.run()
    release = asyncio.Event()
    started = asyncio.Event()
    completed: list[str] = []

    async def turn_on(call: ServiceCall) -> None:
        started.set()
        await release.wait()
        completed.append(call.service)

    async def turn_off(call: ServiceCall) -> None:
        hass.states.async_set(entity_id, STATE_OFF)
        completed.append(call.service)

    hass.services.async_register(LIGHT_DOMAIN, "turn_on", turn_on)
    hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)
    await _write_control(acc, TRANSITION_CONTROL_WRITE)
    await asyncio.sleep(0)
    try:
        assert started.is_set()
        assert STATE_KEY in hk_driver.accessory_state(acc.aid)
        await _send_chars(hk_driver, acc, off)
        _fire_light_coalesce(hass)
        await asyncio.sleep(0)
        hass.states.async_set(
            entity_id,
            STATE_ON,
            {
                **state.attributes,
                LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [new_mode],
            },
        )
        with patch.object(hk_driver, "async_update_advertisement"):
            await homekit.async_reload_accessories([entity_id])
        await asyncio.sleep(0)
        assert not completed
    finally:
        release.set()
    await hass.async_block_till_done()
    assert completed == ["turn_on", "turn_off"]


@pytest.mark.usefixtures("mock_hass_config")
@pytest.mark.parametrize("brightness", [1, 255])
async def test_mqtt_rgbww_schedule_preserves_brightness(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    brightness: int,
) -> None:
    """Echo an RGBWW update on a light that reports brightness in its channels."""
    mqtt = await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        "homeassistant/light/adaptive/config",
        json.dumps(
            {
                "name": "Adaptive MQTT",
                "state_topic": "test/rgbww/power",
                "command_topic": "test/rgbww/set",
                "rgbww_state_topic": "test/rgbww/colour",
                "rgbww_command_topic": "test/rgbww/colour/set",
                "min_kelvin": 1500,
            }
        ),
    )
    await hass.async_block_till_done()
    entity_id = "light.adaptive_mqtt"
    async_fire_mqtt_message(hass, "test/rgbww/power", "ON")
    async_fire_mqtt_message(hass, "test/rgbww/colour", f"0,0,0,0,{brightness}")
    acc = Light(hass, hk_driver, "Light", entity_id, 1, {CONF_ADAPTIVE_LIGHTING: True})
    hk_driver.add_accessory(acc)
    acc.run()
    mqtt.async_publish.reset_mock()

    await _write_control(acc, TRANSITION_CONTROL_WRITE)
    await hass.async_block_till_done()
    (mix,) = [
        sent.args[1]
        for sent in mqtt.async_publish.call_args_list
        if sent.args[0] == "test/rgbww/colour/set"
    ]
    async_fire_mqtt_message(hass, "test/rgbww/colour", mix)
    await hass.async_block_till_done()

    assert (
        hass.states.get(entity_id).attributes[LightEntityStateAttribute.BRIGHTNESS]
        == brightness
    )


@pytest.mark.usefixtures("freezer")
async def test_external_color_change_allows_same_schedule_point(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A changed entity colour invalidates the schedule's previous applied value."""
    acc = await _setup_light(hass, hk_driver)
    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(acc, TRANSITION_CONTROL_WRITE)
    await hass.async_block_till_done()
    (scheduled,) = calls

    state = hass.states.get(acc.entity_id)
    assert state is not None
    hass.states.async_set(
        acc.entity_id,
        STATE_ON,
        {
            **state.attributes,
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 3000,
        },
    )
    await hass.async_block_till_done()
    assert len(calls) == 1
    _let_time_pass(hass, 60)
    await hass.async_block_till_done()

    _, reapplied = calls
    assert reapplied.data == scheduled.data
