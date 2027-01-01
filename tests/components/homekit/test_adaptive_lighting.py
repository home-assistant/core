"""Test the adaptive lighting transition protocol of the HomeKit bridge."""

import asyncio
import base64
from collections.abc import Callable, Coroutine
from datetime import timedelta
import gc
import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from freezegun.api import FrozenDateTimeFactory
from pyhap.adaptive_lighting import (
    ADAPTIVE_LIGHTING_CHARS,
    CHAR_ACTIVE_TRANSITION_COUNT,
    CHAR_SUPPORTED_TRANSITION_CONFIGURATION,
    CHAR_TRANSITION_CONTROL,
    STATE_KEY,
    TAG_CFG_CURVE,
    TAG_CFG_IID,
    TAG_CFG_NOTIFY_THRESHOLD,
    TAG_CFG_PARAMETERS,
    TAG_CFG_UPDATE_INTERVAL,
    TAG_CHARACTERISTIC_IID,
    TAG_READ_CURRENT_TRANSITION,
    TAG_RESPONSE_STATUS,
    TAG_STATUS_TIME_SINCE_START,
    TAG_UPDATE_TRANSITION,
    ActiveTransition,
    decode_variable_uint as read_variable_uint_le,
    encode_tlv as tlv_encode,
    encode_variable_uint as write_variable_uint_le,
    parse_transition_control,
)
from pyhap.const import (
    HAP_REPR_AID,
    HAP_REPR_CHARS,
    HAP_REPR_IID,
    HAP_REPR_VALUE,
    HAP_REPR_WRITE_RESPONSE,
)
from pyhap.tlv import decode_ordered as tlv_decode
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
    setup_test_component_platform,
)

from homeassistant.components.homekit import STATUS_RUNNING, STATUS_STOPPED
from homeassistant.components.homekit.accessories import HomeDriver
from homeassistant.components.homekit.const import (
    CHAR_BRIGHTNESS,
    CHAR_COLOR_TEMPERATURE,
    CHAR_HUE,
    CHAR_ON,
    CONF_ADAPTIVE_LIGHTING,
    CONF_MAX_COLOR_TEMP_KELVIN,
    CONF_MIN_COLOR_TEMP_KELVIN,
    CONF_RGB_BELOW_KELVIN,
    CONF_WARM_RGB_COLOR,
    DOMAIN,
    HOMEKIT_MODE_BRIDGE,
    SERV_LIGHTBULB,
    SIGNAL_RELOAD_ENTITIES,
)
from homeassistant.components.homekit.light_commands import (
    CURVE_HOLD_AFTER_OFF,
    CURVE_RETRY_DELAY,
    DATA_LIGHT_COMMANDS,
    LIGHT_CALL_ABANDON_TIMEOUT,
    LIGHT_COMMAND_WAIT_TIMEOUT,
    MAX_ABANDONED_CALLS,
    POWER_CONFIRM_TIMEOUT,
    UNLOADED_QUEUE_LIFETIME,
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
    ATTR_FRIENDLY_NAME,
    ATTR_GROUP_ENTITIES,
    ATTR_SERVICE,
    CONF_NAME,
    CONF_PORT,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    CommonServiceArgument,
)
from homeassistant.core import Event, HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.setup import async_setup_component
from homeassistant.util import color as color_util, dt as dt_util
from homeassistant.util.color import (
    color_temperature_mired_to_kelvin,
    color_temperature_to_rgbww,
)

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


def _transition_as_dict(transition: ActiveTransition) -> dict[str, Any]:
    """Serialise a transition the way the library persists it."""
    return transition.to_dict()


@pytest.mark.usefixtures("mock_async_zeroconf")
async def test_an_off_after_an_entry_reload_waits_for_the_write_still_coalescing(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A write the reload catches before it is sent keeps its place in the queue."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "mock bridge", CONF_PORT: 12345},
        options={},
    )
    entry.add_to_hass(hass)
    hk_driver.entry_id = entry.entry_id
    turn_on_gate = asyncio.Event()
    landed: list[ServiceCall] = []
    landed_before_off: list[int] = []

    async def turn_on(call: ServiceCall) -> None:
        await turn_on_gate.wait()
        landed.append(call)

    async def turn_off(call: ServiceCall) -> None:
        landed_before_off.append(len(landed))

    with (
        patch(f"{PATH_HOMEKIT}.HomeKit") as mock_homekit,
        patch(
            "homeassistant.components.network.async_get_source_ip",
            return_value="1.2.3.4",
        ),
        patch(
            "homeassistant.components.homekit.async_port_is_available",
            return_value=True,
        ),
    ):
        mock_homekit.return_value = homekit = MagicMock()
        homekit.async_start = AsyncMock()
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        old = await _setup_light(hass, hk_driver)
        hass.services.async_register(LIGHT_DOMAIN, "turn_on", turn_on)
        hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)
        homekit.async_stop = AsyncMock(side_effect=old.async_stop)

        await _send_chars(hk_driver, old, {"brightness": 30})
        assert await hass.config_entries.async_reload(entry.entry_id)
        new = Light(
            hass,
            hk_driver,
            "Light",
            old.entity_id,
            old.aid,
            {CONF_ADAPTIVE_LIGHTING: True},
        )
        hk_driver.add_accessory(new)
        new.run()
        await _submit_write(hass, new, {"on": 0})
        turn_on_gate.set()
        await hass.async_block_till_done()

    assert landed_before_off == [1]
    assert landed[0].data[LightServiceArgument.BRIGHTNESS_PCT] == 30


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


async def _write_control(hass: HomeAssistant, acc: Light, value: str) -> str | None:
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
    await hass.async_block_till_done()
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


def _control_elapsed(value: str) -> int:
    """Extract the elapsed-time field from a control characteristic read."""
    response = tlv_decode(base64.b64decode(value))
    assert response[0][0] == TAG_RESPONSE_STATUS
    status = dict(tlv_decode(response[0][1]))
    return read_variable_uint_le(status[TAG_STATUS_TIME_SINCE_START])


async def test_the_accessory_advertises_adaptive_lighting(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A light configured for adaptive lighting exposes the three characteristics."""
    acc = await _setup_light(hass, hk_driver)

    assert acc.adaptive_lighting is not None
    assert _active_transitions(acc) == 0
    supported = acc.get_service(SERV_LIGHTBULB).get_characteristic(
        CHAR_SUPPORTED_TRANSITION_CONFIGURATION
    )
    assert base64.b64decode(supported.value)


async def test_adaptive_lighting_is_off_without_the_option(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A default light exposes no adaptive lighting characteristics."""
    acc = await _setup_plain_light(hass, hk_driver)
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

    assert (acc.adaptive_lighting is not None) is adaptive_offered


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


async def test_an_rgbww_light_is_offered_the_range_of_its_white_channels(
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

    await _write_chars(hass, hk_driver, acc, {"color_temp": 370})

    assert acc.char_color_temp.properties["minValue"] == 153
    assert acc.char_color_temp.properties["maxValue"] == 370
    _, data = light.last_call("turn_on")
    assert data[LightServiceArgument.RGBWW_COLOR] == color_temperature_to_rgbww(
        2702, 255, 2700, 6500
    )


@pytest.mark.parametrize(
    ("config", "advertised", "mixed_from"),
    [
        pytest.param(
            {CONF_MIN_COLOR_TEMP_KELVIN: 3000}, (153, 333), 2700, id="warm limit"
        ),
        pytest.param(
            {CONF_MAX_COLOR_TEMP_KELVIN: 5000}, (200, 370), 2700, id="cold limit"
        ),
        pytest.param({}, (153, 500), 2000, id="as before without any option"),
    ],
)
async def test_a_temperature_limit_alone_mixes_the_range_of_the_white_channels(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    config: dict[str, int],
    advertised: tuple[int, int],
    mixed_from: int,
) -> None:
    """The limits are set for the real light, with or without adaptive lighting."""
    light = _NarrowRgbwwLight("demo", STATE_ON, {ColorMode.RGBWW})
    setup_test_component_platform(hass, LIGHT_DOMAIN, [light])
    assert await async_setup_component(
        hass, LIGHT_DOMAIN, {LIGHT_DOMAIN: {"platform": "test"}}
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", light.entity_id, 1, config)
    hk_driver.add_accessory(acc)

    await _write_chars(hass, hk_driver, acc, {"color_temp": 300})

    properties = acc.char_color_temp.properties
    assert (properties["minValue"], properties["maxValue"]) == advertised
    _, data = light.last_call("turn_on")
    assert data[LightServiceArgument.RGBWW_COLOR] == color_temperature_to_rgbww(
        3333, 255, mixed_from, 6500
    )


async def test_a_schedule_applies_a_colour_temperature(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A schedule from the Home app drives the light on the next update."""
    acc = await _setup_light(hass, hk_driver)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)

    assert acc.adaptive_lighting is not None
    assert _active_transitions(acc) == 1
    assert len(call_turn_on) == 1
    assert LightServiceArgument.COLOR_TEMP_KELVIN in call_turn_on[0].data
    # The schedule is stored in the driver state so it survives a restart.
    assert STATE_KEY in hk_driver.accessory_state(1)


async def test_a_manual_colour_change_stops_adaptive_lighting(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """HomeKit expects a manual colour change to disarm adaptive lighting."""
    acc = await _setup_light(hass, hk_driver)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    assert acc.adaptive_lighting is not None
    assert _active_transitions(acc) == 1

    await _write_chars(hass, hk_driver, acc, {"color_temp": 300})

    assert _active_transitions(acc) == 0
    assert await _read_control(acc) == ""


async def test_clearing_the_control_stops_adaptive_lighting(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The Home app disables adaptive lighting with an empty write."""
    acc = await _setup_light(hass, hk_driver)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)

    await _write_control(hass, acc, "")

    assert acc.adaptive_lighting is not None
    assert _active_transitions(acc) == 0


async def test_a_write_without_a_configuration_stops_adaptive_lighting(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """An update carrying only the characteristic IID disables adaptive lighting."""
    acc = await _setup_light(hass, hk_driver)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)

    iid = acc.char_color_temp.to_HAP()[HAP_REPR_IID]
    disable_write = base64.b64encode(
        tlv_encode(
            TAG_UPDATE_TRANSITION,
            tlv_encode(0x01, tlv_encode(TAG_CFG_IID, write_variable_uint_le(iid))),
        )
    ).decode()
    await _write_control(hass, acc, disable_write)

    assert acc.adaptive_lighting is not None
    assert _active_transitions(acc) == 0


async def test_a_read_request_answers_without_disarming(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Tag 0x01 asks for the running transition's status, it is not a disable."""
    acc = await _setup_light(hass, hk_driver)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    assert _active_transitions(acc) == 1

    iid = acc.char_color_temp.to_HAP()[HAP_REPR_IID]
    read_write = base64.b64encode(
        tlv_encode(
            TAG_READ_CURRENT_TRANSITION,
            tlv_encode(TAG_CHARACTERISTIC_IID, write_variable_uint_le(iid)),
        )
    ).decode()

    response = await _write_control(hass, acc, read_write)

    # The schedule keeps running and the stored copy is untouched.
    assert _active_transitions(acc) == 1
    assert STATE_KEY in hk_driver.accessory_state(1)

    # The response echoes the configuration back under the read tag.
    assert response is not None
    answer = tlv_decode(base64.b64decode(response))
    assert [tag for tag, _ in answer] == [TAG_READ_CURRENT_TRANSITION]
    configuration = tlv_decode(answer[0][1])
    config_tags = {tag for tag, _ in configuration}
    assert {
        TAG_CFG_IID,
        TAG_CFG_PARAMETERS,
        TAG_CFG_CURVE,
        TAG_CFG_UPDATE_INTERVAL,
        TAG_CFG_NOTIFY_THRESHOLD,
    } <= config_tags


async def test_a_read_request_for_an_unknown_iid_is_ignored(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A read for a different characteristic does not disturb the schedule."""
    acc = await _setup_light(hass, hk_driver)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)

    read_write = base64.b64encode(
        tlv_encode(
            TAG_READ_CURRENT_TRANSITION,
            tlv_encode(TAG_CHARACTERISTIC_IID, write_variable_uint_le(0x7FFF)),
        )
    ).decode()

    response = await _write_control(hass, acc, read_write)

    assert _active_transitions(acc) == 1
    assert response is None


async def test_an_update_write_is_acknowledged(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A schedule write answers with the running transition's status."""
    acc = await _setup_light(hass, hk_driver)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    controller = acc.adaptive_lighting
    assert controller is not None
    response = await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)

    assert response is not None
    answer = tlv_decode(base64.b64decode(response))
    assert [tag for tag, _ in answer] == [TAG_UPDATE_TRANSITION]
    status = tlv_decode(answer[0][1])
    assert [tag for tag, _ in status] == [TAG_RESPONSE_STATUS]


async def test_a_control_read_reports_fresh_elapsed_time(
    hass: HomeAssistant, hk_driver: HomeDriver, freezer: FrozenDateTimeFactory
) -> None:
    """Each read rebuilds the status instead of reporting the arm time."""
    acc = await _setup_light(hass, hk_driver)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)

    first = _control_elapsed(await _read_control(acc))
    freezer.tick(timedelta(seconds=30))
    second = _control_elapsed(await _read_control(acc))

    assert second - first == 30_000


async def test_an_unparsable_write_is_rejected(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A malformed schedule does not arm the light and answers no ack."""
    acc = await _setup_light(hass, hk_driver)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    truncated = tlv_encode(
        0x02,
        tlv_encode(
            0x01,
            tlv_encode(
                0x02,
                tlv_encode(0x01, b"\x01" * 16, 0x02, b"\x00\x00"),
                0x03,
                b"\x01",
                0x05,
                tlv_encode(0x01, b"\x00"),
            ),
        ),
    )
    controller = acc.adaptive_lighting
    assert controller is not None
    response = await _write_control(hass, acc, base64.b64encode(truncated).decode())

    assert response is None
    assert _active_transitions(acc) == 0


@pytest.mark.parametrize(
    ("state", "expected_writes"),
    [pytest.param(STATE_OFF, 0, id="off"), pytest.param(STATE_ON, 1, id="on")],
)
async def test_schedule_preserves_power_state(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    events: list[Event],
    state: str,
    expected_writes: int,
) -> None:
    """Arming a schedule applies the first point only to a lit light."""
    acc = await _setup_light(hass, hk_driver, state=state)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    call_turn_off = async_mock_service(hass, LIGHT_DOMAIN, "turn_off")

    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)

    assert _active_transitions(acc) == 1
    assert len(call_turn_on) == expected_writes
    assert not call_turn_off
    assert not events
    assert hass.states.get("light.demo").state == state


@pytest.mark.usefixtures("freezer")
async def test_the_same_value_is_not_sent_twice(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Only a changed colour temperature reaches the light."""
    acc = await _setup_light(hass, hk_driver)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    assert len(call_turn_on) == 1

    # A second update at the same moment computes the same value again.
    assert acc.adaptive_lighting is not None
    _let_time_pass(hass, 60)
    await hass.async_block_till_done()
    await _wait_for_light_coalesce(hass)

    assert len(call_turn_on) == 1


async def test_the_end_of_the_curve_stops_adaptive_lighting(
    hass: HomeAssistant, hk_driver: HomeDriver, freezer: FrozenDateTimeFactory
) -> None:
    """After 24 hours the schedule is spent and the Home app sends a new one."""
    acc = await _setup_light(hass, hk_driver)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    assert acc.adaptive_lighting is not None
    assert _active_transitions(acc) == 1

    freezer.tick(timedelta(hours=25))
    _let_time_pass(hass, 60)
    await hass.async_block_till_done()

    assert _active_transitions(acc) == 0


async def test_a_schedule_is_restored_after_a_restart(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The saved schedule is resumed without waiting for the Home app."""
    acc = await _setup_light(hass, hk_driver)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    assert acc.adaptive_lighting is not None
    assert STATE_KEY in hk_driver.accessory_state(1)

    # A restart builds a new accessory against the same driver state.
    restarted = Light(
        hass, hk_driver, "Light", "light.demo", 1, {CONF_ADAPTIVE_LIGHTING: True}
    )
    hk_driver.add_accessory(restarted)
    restarted.run()
    await hass.async_block_till_done()

    assert restarted.adaptive_lighting is not None
    assert _active_transitions(restarted) == 1


async def test_disabling_adaptive_lighting_drops_the_stored_schedule(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A restart without the option clears the schedule for good."""
    acc = await _setup_light(hass, hk_driver)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    assert STATE_KEY in hk_driver.accessory_state(1)

    # A restart without the option must not keep the old schedule around.
    disabled = Light(hass, hk_driver, "Light", "light.demo", 1, None)
    hk_driver.add_accessory(disabled)
    disabled.run()
    await hass.async_block_till_done()

    assert STATE_KEY not in hk_driver.accessory_state(1)

    # Re-enabling finds nothing to restore.
    re_enabled = Light(
        hass, hk_driver, "Light", "light.demo", 1, {CONF_ADAPTIVE_LIGHTING: True}
    )
    hk_driver.add_accessory(re_enabled)
    re_enabled.run()
    await hass.async_block_till_done()

    assert re_enabled.adaptive_lighting is not None
    assert _active_transitions(re_enabled) == 0


async def test_missing_capability_at_boot_keeps_the_stored_schedule(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """An enabled option without colour capability must not drop the schedule."""
    acc = await _setup_light(hass, hk_driver)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    assert STATE_KEY in hk_driver.accessory_state(1)

    # The entity reports no colour modes yet, so the option cannot arm the
    # controller, but the stored schedule must survive until it can.
    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.BRIGHTNESS
            ],
            LightEntityStateAttribute.BRIGHTNESS: 255,
        },
    )
    await hass.async_block_till_done()
    degraded = Light(
        hass, hk_driver, "Light", "light.demo", 1, {CONF_ADAPTIVE_LIGHTING: True}
    )
    hk_driver.add_accessory(degraded)
    degraded.run()
    await hass.async_block_till_done()

    assert degraded.adaptive_lighting is None
    assert STATE_KEY in hk_driver.accessory_state(1)


async def test_a_light_without_capabilities_at_boot_is_rebuilt_when_they_appear(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The option cannot arm the controller until the light reports its colour modes."""
    hass.states.async_set("light.demo", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    acc = Light(
        hass, hk_driver, "Light", "light.demo", 1, {CONF_ADAPTIVE_LIGHTING: True}
    )
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()
    reloads: list[tuple[str, ...]] = []
    async_dispatcher_connect(
        hass, SIGNAL_RELOAD_ENTITIES.format(hk_driver.entry_id), reloads.append
    )

    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP
            ],
            LightEntityStateAttribute.BRIGHTNESS: 255,
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 4000,
        },
    )
    await hass.async_block_till_done()

    assert reloads == [("light.demo",)]


@pytest.mark.parametrize("members_attribute", [ATTR_ENTITY_ID, ATTR_GROUP_ENTITIES])
async def test_adaptive_lighting_is_not_offered_on_a_group(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    caplog: pytest.LogCaptureFixture,
    members_attribute: str,
) -> None:
    """The group stays an ordinary light, and the log says what to do instead."""
    await _setup_light(hass, hk_driver)
    assert "not supported on groups" not in caplog.text
    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {
            **hass.states.get("light.demo").attributes,
            members_attribute: ["light.kitchen"],
        },
    )

    group = Light(
        hass, hk_driver, "Light", "light.demo", 2, {CONF_ADAPTIVE_LIGHTING: True}
    )

    assert group.adaptive_lighting is None
    assert not set(ADAPTIVE_LIGHTING_CHARS) & set(group.chars)
    assert "light.demo: ignoring adaptive_lighting" in caplog.text


@pytest.mark.parametrize("members_attribute", [ATTR_ENTITY_ID, ATTR_GROUP_ENTITIES])
async def test_a_light_that_turns_out_to_be_a_group_is_rebuilt(
    hass: HomeAssistant, hk_driver: HomeDriver, members_attribute: str
) -> None:
    """An integration may list the members after the accessory was created."""
    await _setup_light(hass, hk_driver)
    reloads: list[tuple[str, ...]] = []
    async_dispatcher_connect(
        hass, SIGNAL_RELOAD_ENTITIES.format(hk_driver.entry_id), reloads.append
    )

    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {
            **hass.states.get("light.demo").attributes,
            members_attribute: ["light.kitchen"],
        },
    )
    await hass.async_block_till_done()

    assert reloads == [("light.demo",)]


@pytest.mark.parametrize(
    ("changed_attributes", "expected_reloads", "expected_writes"),
    [
        pytest.param({}, [], 1, id="the same"),
        pytest.param(
            {
                LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN: 2700,
                LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN: 5000,
            },
            [("light.demo",)],
            0,
            id="another range",
        ),
        pytest.param(
            {
                LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                    ColorMode.BRIGHTNESS
                ]
            },
            [("light.demo",)],
            0,
            id="no colour temperature",
        ),
    ],
)
@pytest.mark.parametrize(
    "make_light_unavailable",
    [
        pytest.param(
            lambda hass: hass.states.async_set("light.demo", STATE_UNAVAILABLE),
            id="unavailable",
        ),
        pytest.param(
            lambda hass: hass.states.async_remove("light.demo"),
            id="removed",
        ),
    ],
)
async def test_a_light_that_comes_back_different_is_rebuilt(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    make_light_unavailable: Callable[[HomeAssistant], None],
    changed_attributes: dict[str, Any],
    expected_reloads: list[tuple[str, ...]],
    expected_writes: int,
) -> None:
    """The old controller does not keep writing to a range that is gone."""
    acc = await _setup_light(hass, hk_driver)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    attributes = dict(hass.states.get("light.demo").attributes)
    reloads: list[tuple[str, ...]] = []

    def reload(entity_ids: tuple[str, ...]) -> None:
        reloads.append(entity_ids)
        acc.async_stop()

    async_dispatcher_connect(
        hass, SIGNAL_RELOAD_ENTITIES.format(hk_driver.entry_id), callback(reload)
    )
    make_light_unavailable(hass)
    await hass.async_block_till_done()
    call_turn_on.clear()

    hass.states.async_set("light.demo", STATE_ON, attributes | changed_attributes)
    await hass.async_block_till_done()
    await _wait_for_light_coalesce(hass)

    assert reloads == expected_reloads
    assert len(call_turn_on) == expected_writes


def _report_another_range(hass: HomeAssistant, brightness: int) -> None:
    """Report limits the accessory was not built with."""
    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {
            **hass.states.get("light.demo").attributes,
            LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN: 4000,
            LightEntityStateAttribute.BRIGHTNESS: brightness,
        },
    )


async def test_the_curve_pauses_while_the_reload_waits(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Another accessory may hold up the reload, and the range is already old."""
    acc = await _setup_light(hass, hk_driver)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    call_turn_on.clear()

    # A new brightness moves the curve too.
    _report_another_range(hass, 100)
    await _wait_for_light_coalesce(hass)
    await _curve_tick(hass, acc)
    await _wait_for_light_coalesce(hass)
    assert not call_turn_on

    await _write_chars(hass, hk_driver, acc, {"brightness": 40})
    assert len(call_turn_on) == 1
    assert LightServiceArgument.COLOR_TEMP_KELVIN not in call_turn_on[0].data


async def test_a_curve_point_not_sent_yet_is_dropped_when_the_range_changes(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """It was computed for the old range."""
    acc = await _setup_light(hass, hk_driver)
    held = asyncio.Event()
    landed = await _start_a_slow_curve_write(hass, acc, [held, held])
    acc.async_set_adaptive_color_temperature(400)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)

    _report_another_range(hass, 255)
    await asyncio.sleep(0)
    held.set()
    await hass.async_block_till_done()

    assert len(landed) == 1


async def test_the_curve_resumes_when_the_old_range_is_back(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Without a reload in between, the accessory fits the light again."""
    acc = await _setup_light(hass, hk_driver)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    attributes = hass.states.get("light.demo").attributes
    _report_another_range(hass, 100)
    await _wait_for_light_coalesce(hass)
    call_turn_on.clear()

    hass.states.async_set("light.demo", STATE_ON, attributes)
    await _wait_for_light_coalesce(hass)

    assert len(call_turn_on) == 1


async def test_a_light_without_the_option_is_not_rebuilt_when_capabilities_appear(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Only an opted-in light has anything to recover."""
    hass.states.async_set("light.demo", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", "light.demo", 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()
    reloads: list[tuple[str, ...]] = []
    async_dispatcher_connect(
        hass, SIGNAL_RELOAD_ENTITIES.format(hk_driver.entry_id), reloads.append
    )

    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP
            ],
            LightEntityStateAttribute.BRIGHTNESS: 255,
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 4000,
        },
    )
    await hass.async_block_till_done()

    assert not reloads


async def test_an_adaptive_point_is_published_once_to_the_subscribers(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A changed colour temperature reaches the Home app as a single event."""
    acc = await _setup_light(hass, hk_driver)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    color_temp_iid = acc.char_color_temp.to_HAP()[HAP_REPR_IID]

    with patch.object(hk_driver, "publish") as publish:
        await _write_a_curve_point(hass, acc, 300)

    published = [
        call.args[0]
        for call in publish.call_args_list
        if call.args[0][HAP_REPR_IID] == color_temp_iid
    ]
    assert [event[HAP_REPR_VALUE] for event in published] == [300]


async def test_a_curve_point_waiting_behind_a_slow_write_is_dropped_when_the_accessory_stops(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A reload does not let the old accessory's next point arrive late."""
    acc = await _setup_light(hass, hk_driver)
    slow_gate = asyncio.Event()
    next_gate = asyncio.Event()
    next_gate.set()
    landed = await _start_a_slow_curve_write(hass, acc, [slow_gate, next_gate])

    acc.async_set_adaptive_color_temperature(250)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)
    acc.async_stop()
    slow_gate.set()
    await hass.async_block_till_done()

    # The call in flight cannot be taken back, the point behind it is.
    assert [call.data[LightServiceArgument.COLOR_TEMP_KELVIN] for call in landed] == [
        3333
    ]


async def test_a_slow_write_from_the_home_app_still_lands_after_the_accessory_stops(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Only the adaptive writes are cancelled: a person's request is kept."""
    acc = await _setup_light(hass, hk_driver)
    release = asyncio.Event()
    landed: list[ServiceCall] = []

    async def slow_turn_on(call: ServiceCall) -> None:
        await release.wait()
        landed.append(call)

    hass.services.async_register(LIGHT_DOMAIN, "turn_on", slow_turn_on)
    await _submit_write(hass, acc, {"color_temp": 300})

    acc.async_stop()
    release.set()
    await hass.async_block_till_done()

    (call,) = landed
    assert call.data[LightServiceArgument.COLOR_TEMP_KELVIN] == 3333


@pytest.mark.parametrize(
    ("color_modes", "color_key", "expected_colour"),
    [
        pytest.param(
            [ColorMode.RGBWW],
            LightServiceArgument.RGBWW_COLOR,
            (255, 124, 7, 0, 0),
            id="rgbww",
        ),
        pytest.param(
            [ColorMode.COLOR_TEMP, ColorMode.RGBW],
            LightServiceArgument.RGBW_COLOR,
            (255, 124, 7, 0),
            id="rgbw",
        ),
        pytest.param(
            [ColorMode.COLOR_TEMP, ColorMode.RGB],
            LightServiceArgument.RGB_COLOR,
            (255, 124, 7),
            id="rgb",
        ),
        pytest.param(
            [ColorMode.COLOR_TEMP, ColorMode.HS],
            LightServiceArgument.RGB_COLOR,
            (255, 124, 7),
            id="hs",
        ),
    ],
)
async def test_a_warm_adaptive_point_keeps_the_brightness_of_the_light(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    color_modes: list[ColorMode],
    color_key: str,
    expected_colour: tuple[int, ...],
) -> None:
    """A warm colour carries no brightness, so the current one goes with it."""
    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: color_modes,
            LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN: 2000,
            LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN: 6500,
            LightEntityStateAttribute.BRIGHTNESS: 128,
        },
    )
    await hass.async_block_till_done()
    config = {
        CONF_ADAPTIVE_LIGHTING: True,
        CONF_RGB_BELOW_KELVIN: 2700,
        CONF_WARM_RGB_COLOR: (255, 124, 7),
    }
    acc = Light(hass, hk_driver, "Light", "light.demo", 1, config)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    acc.async_set_adaptive_color_temperature(500)
    await _wait_for_light_coalesce(hass)

    assert call_turn_on[-1].data[color_key] == expected_colour
    assert call_turn_on[-1].data[LightServiceArgument.BRIGHTNESS_PCT] == 50


async def test_a_manual_write_batched_with_the_curve_still_lands_after_the_accessory_stops(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A person's brightness that shares a call with the curve is not cancelled."""
    acc = await _setup_light(hass, hk_driver)
    release = asyncio.Event()
    landed: list[ServiceCall] = []

    async def slow_turn_on(call: ServiceCall) -> None:
        await release.wait()
        landed.append(call)

    hass.services.async_register(LIGHT_DOMAIN, "turn_on", slow_turn_on)
    await _send_chars(hk_driver, acc, {"brightness": 50})
    acc.async_set_adaptive_color_temperature(300)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)

    acc.async_stop()
    release.set()
    await hass.async_block_till_done()

    (call,) = landed
    assert call.data[LightServiceArgument.COLOR_TEMP_KELVIN] == 3333
    assert call.data[LightServiceArgument.BRIGHTNESS_PCT] == 50


async def test_a_manual_request_still_waiting_to_be_sent_survives_the_accessory_stopping(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A reload inside the coalescing window must not drop the person's request."""
    acc = await _setup_light(hass, hk_driver)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _send_chars(hk_driver, acc, {"brightness": 50})

    acc.async_stop()
    await _wait_for_light_coalesce(hass)

    assert len(call_turn_on) == 1
    assert call_turn_on[0].data[LightServiceArgument.BRIGHTNESS_PCT] == 50


async def test_a_curve_write_still_waiting_to_be_sent_is_dropped_when_the_accessory_stops(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Only the curve's own pending write goes: the replacement writes its own."""
    acc = await _setup_light(hass, hk_driver)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    acc.async_set_adaptive_color_temperature(300)

    acc.async_stop()
    await _wait_for_light_coalesce(hass)

    assert not call_turn_on


async def _start_a_slow_curve_write(
    hass: HomeAssistant, acc: Light, gates: list[asyncio.Event]
) -> list[ServiceCall]:
    """Leave one write from the curve waiting in light.turn_on.

    Each call to the service takes the next gate and finishes when it opens, so
    the call that comes first can be held back while later ones go through.
    """
    landed: list[ServiceCall] = []

    async def turn_on(call: ServiceCall) -> None:
        await gates.pop(0).wait()
        landed.append(call)

    hass.services.async_register(LIGHT_DOMAIN, "turn_on", turn_on)
    acc.async_set_adaptive_color_temperature(300)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)
    return landed


async def test_a_slow_curve_write_does_not_overwrite_a_newer_colour_from_the_home_app(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The colour a person picks is the last one the light receives."""
    acc = await _setup_light(hass, hk_driver)
    curve_gate = asyncio.Event()
    person_gate = asyncio.Event()
    person_gate.set()
    landed = await _start_a_slow_curve_write(hass, acc, [curve_gate, person_gate])

    await _submit_write(hass, acc, {"color_temp": 400})
    curve_gate.set()
    await hass.async_block_till_done()

    assert [call.data[LightServiceArgument.COLOR_TEMP_KELVIN] for call in landed] == [
        3333,
        2500,
    ]


async def test_an_off_is_sent_after_the_curve_write_in_flight(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """An Off from the Home app is the last thing the light is asked."""
    acc = await _setup_light(hass, hk_driver)
    curve_gate = asyncio.Event()
    landed = await _start_a_slow_curve_write(hass, acc, [curve_gate])
    landed_before_off: list[int] = []

    async def turn_off(call: ServiceCall) -> None:
        landed_before_off.append(len(landed))

    hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)

    await _submit_write(hass, acc, {"on": 0})
    curve_gate.set()
    await hass.async_block_till_done()

    assert len(landed) == 1
    assert landed_before_off == [1]


async def test_a_curve_point_waiting_when_the_light_goes_off_is_dropped(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A light that reports off is not switched on by the next point."""
    acc = await _setup_light(hass, hk_driver)
    curve_gate = asyncio.Event()
    next_gate = asyncio.Event()
    next_gate.set()
    landed = await _start_a_slow_curve_write(hass, acc, [curve_gate, next_gate])

    acc.async_set_adaptive_color_temperature(250)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)
    hass.states.async_set(
        "light.demo",
        STATE_OFF,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP
            ],
            LightEntityStateAttribute.BRIGHTNESS: 255,
        },
    )
    await asyncio.sleep(0)
    curve_gate.set()
    await hass.async_block_till_done()

    assert [call.data[LightServiceArgument.COLOR_TEMP_KELVIN] for call in landed] == [
        3333
    ]


async def test_stopping_keeps_the_brightness_but_not_the_curve_it_was_batched_with(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The person's brightness is sent without the colour of the old accessory."""
    acc = await _setup_light(hass, hk_driver)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _send_chars(hk_driver, acc, {"brightness": 50})
    acc.async_set_adaptive_color_temperature(300)

    acc.async_stop()
    await _wait_for_light_coalesce(hass)

    assert len(call_turn_on) == 1
    assert call_turn_on[0].data[LightServiceArgument.BRIGHTNESS_PCT] == 50
    assert LightServiceArgument.COLOR_TEMP_KELVIN not in call_turn_on[0].data


async def test_stopping_keeps_the_brightness_when_the_curve_was_written_first(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The order in which the curve and the person write does not matter."""
    acc = await _setup_light(hass, hk_driver)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    acc.async_set_adaptive_color_temperature(300)
    await _send_chars(hk_driver, acc, {"brightness": 50})

    acc.async_stop()
    await _wait_for_light_coalesce(hass)

    assert len(call_turn_on) == 1
    assert call_turn_on[0].data[LightServiceArgument.BRIGHTNESS_PCT] == 50
    assert LightServiceArgument.COLOR_TEMP_KELVIN not in call_turn_on[0].data


async def test_stopping_keeps_a_colour_temperature_the_person_chose_after_the_curve(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Only the curve's temperature is dropped: the person's own one is kept."""
    acc = await _setup_light(hass, hk_driver)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    acc.async_set_adaptive_color_temperature(300)
    await _send_chars(hk_driver, acc, {"color_temp": 400})

    acc.async_stop()
    await _wait_for_light_coalesce(hass)

    assert len(call_turn_on) == 1
    assert call_turn_on[0].data[LightServiceArgument.COLOR_TEMP_KELVIN] == 2500


async def test_a_slow_curve_write_does_not_restore_an_older_temperature(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The light ends on the newer point even when the older write is slow."""
    acc = await _setup_light(hass, hk_driver)
    older_gate = asyncio.Event()
    newer_gate = asyncio.Event()
    newer_gate.set()
    landed = await _start_a_slow_curve_write(hass, acc, [older_gate, newer_gate])

    acc.async_set_adaptive_color_temperature(250)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)
    older_gate.set()
    await hass.async_block_till_done()

    assert [call.data[LightServiceArgument.COLOR_TEMP_KELVIN] for call in landed] == [
        3333,
        4000,
    ]


async def test_a_slow_curve_write_does_not_restore_an_older_brightness(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A brightness the person asked for reaches the light after the older write."""
    acc = await _setup_light(hass, hk_driver)
    curve_gate = asyncio.Event()
    person_gate = asyncio.Event()
    person_gate.set()
    landed = await _start_a_slow_curve_write(hass, acc, [curve_gate, person_gate])

    await _submit_write(hass, acc, {"brightness": 40})
    curve_gate.set()
    await hass.async_block_till_done()

    assert len(landed) == 2
    assert LightServiceArgument.COLOR_TEMP_KELVIN in landed[0].data
    assert landed[1].data[LightServiceArgument.BRIGHTNESS_PCT] == 40
    assert LightServiceArgument.COLOR_TEMP_KELVIN not in landed[1].data


async def test_curve_points_still_land_when_the_light_answers_slower_than_they_come(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A newer point only replaces an older one once it has reached the light."""
    acc = await _setup_light(hass, hk_driver)
    first_gate = asyncio.Event()
    second_gate = asyncio.Event()
    landed = await _start_a_slow_curve_write(hass, acc, [first_gate, second_gate])

    acc.async_set_adaptive_color_temperature(250)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)
    first_gate.set()
    await asyncio.sleep(0)
    second_gate.set()
    await hass.async_block_till_done()

    assert [call.data[LightServiceArgument.COLOR_TEMP_KELVIN] for call in landed] == [
        3333,
        4000,
    ]


async def test_an_off_followed_by_an_on_while_a_curve_write_is_in_flight_sends_only_the_on(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The person's last word is the On, so the Off in between never goes out."""
    acc = await _setup_light(hass, hk_driver, state=STATE_ON)
    curve_gate = asyncio.Event()
    on_gate = asyncio.Event()
    on_gate.set()
    landed = await _start_a_slow_curve_write(hass, acc, [curve_gate, on_gate])
    call_turn_off = async_mock_service(hass, LIGHT_DOMAIN, "turn_off")

    await _submit_write(hass, acc, {"on": 0})
    await _submit_write(hass, acc, {"on": 1})
    curve_gate.set()
    await hass.async_block_till_done()

    assert not call_turn_off
    assert len(landed) == 2
    assert LightServiceArgument.COLOR_TEMP_KELVIN in landed[0].data
    assert LightServiceArgument.COLOR_TEMP_KELVIN not in landed[1].data


async def test_stopping_the_accessory_cancels_the_updates(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A bridge reload tears the accessory down; the old controller goes quiet."""
    acc = await _setup_light(hass, hk_driver)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    assert len(call_turn_on) == 1

    acc.async_stop()
    assert acc.adaptive_lighting is not None
    # A stopped controller ignores evaluations, like the cancelled timer.
    _let_time_pass(hass, 60)
    await hass.async_block_till_done()
    await _wait_for_light_coalesce(hass)

    assert len(call_turn_on) == 1
    # The schedule is kept for the accessory that replaces this one.
    assert STATE_KEY in hk_driver.accessory_state(1)


async def test_an_expired_schedule_is_dropped_on_restart(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A schedule that no longer covers the current time is not resumed."""
    transition = parse_transition_control(TRANSITION_CONTROL_WRITE)
    assert transition is not None
    expired = _transition_as_dict(transition)
    expired["time_millis_offset"] = int(time.time() * 1000)

    acc = await _setup_light(hass, hk_driver, schedule=expired)

    assert acc.adaptive_lighting is not None
    assert _active_transitions(acc) == 0
    # The library drops the expired schedule from the driver state.
    assert STATE_KEY not in hk_driver.accessory_state(1)


async def test_an_unreadable_stored_schedule_is_dropped(
    hass: HomeAssistant, hk_driver: HomeDriver, caplog: pytest.LogCaptureFixture
) -> None:
    """A stored schedule from an older version does not break the accessory."""
    acc = await _setup_light(
        hass, hk_driver, schedule={"transition_id": "not a schedule"}
    )

    assert acc.adaptive_lighting is not None
    assert _active_transitions(acc) == 0
    assert "transition is unreadable" in caplog.text
    assert STATE_KEY not in hk_driver.accessory_state(1)


async def test_switching_the_light_on_applies_the_curve_at_once(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A light coming on gets its colour now, not at the next update."""
    acc = await _setup_light(hass, hk_driver, state=STATE_OFF)
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP
            ],
            LightEntityStateAttribute.BRIGHTNESS: 255,
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 4000,
        },
    )
    await hass.async_block_till_done()
    await _wait_for_light_coalesce(hass)

    assert len(call_turn_on) == 1
    assert LightServiceArgument.COLOR_TEMP_KELVIN in call_turn_on[0].data


async def test_a_brightness_change_applies_the_curve_at_once(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Apple shifts the colour with brightness, so a new level is a new colour."""
    acc = await _setup_light(hass, hk_driver)
    assert acc.adaptive_lighting is not None
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    assert len(call_turn_on) == 1
    at_full = call_turn_on[0].data[LightServiceArgument.COLOR_TEMP_KELVIN]

    # Dimming lands on another point of the curve, with no update in between.
    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP
            ],
            LightEntityStateAttribute.BRIGHTNESS: 26,
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 4000,
        },
    )
    await hass.async_block_till_done()
    await _wait_for_light_coalesce(hass)

    assert len(call_turn_on) == 2
    assert call_turn_on[1].data[LightServiceArgument.COLOR_TEMP_KELVIN] != at_full


async def test_a_new_schedule_replaces_the_running_one(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The Home app renews the schedule roughly daily."""
    acc = await _setup_light(hass, hk_driver)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    assert acc.adaptive_lighting is not None
    first = parse_transition_control(TRANSITION_CONTROL_WRITE)
    assert first is not None
    replacement_id = uuid4().bytes
    renewed = base64.b64decode(TRANSITION_CONTROL_WRITE).replace(
        first.transition_id, replacement_id
    )
    await _write_control(hass, acc, base64.b64encode(renewed).decode())

    assert replacement_id in base64.b64decode(await _read_control(acc))
    assert _active_transitions(acc) == 1


async def test_the_controller_does_nothing_while_disarmed(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Without a schedule there is nothing to answer, apply or stop."""
    acc = await _setup_light(hass, hk_driver)
    controller = acc.adaptive_lighting
    assert controller is not None

    assert await _read_control(acc) == ""
    _let_time_pass(hass, 60)
    controller.notify_manual_change()

    assert _active_transitions(acc) == 0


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


async def _submit_write(
    hass: HomeAssistant, acc: Light, writes: dict[str, int]
) -> None:
    """Flush one HomeKit write while earlier service calls are still running."""
    await _send_chars(acc.driver, acc, writes)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)


async def _write_chars(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    acc: Light,
    writes: dict[str, int],
) -> None:
    """Write light characteristics as the Home app would."""
    await _send_chars(hk_driver, acc, writes)
    await _wait_for_light_coalesce(hass)


async def test_on_with_zero_brightness_does_not_arm_the_turn_on_guard(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """On=1 coalesced with brightness 0 resolves to TURN_OFF, not a pending on."""
    acc = await _setup_light(hass, hk_driver, state=STATE_OFF)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    call_turn_off = async_mock_service(hass, LIGHT_DOMAIN, "turn_off")

    await _write_chars(hass, hk_driver, acc, {"on": 1, "brightness": 0})

    assert len(call_turn_off) == 1
    assert not call_turn_on

    # A colour-only write while the light is off must not turn it on.
    await _write_chars(hass, hk_driver, acc, {"color_temp": 300})

    assert not call_turn_on


async def test_a_failed_turn_on_does_not_arm_the_turn_on_guard(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A turn_on that fails leaves no pending intent for colour writes."""
    acc = await _setup_light(hass, hk_driver, state=STATE_OFF)
    calls = []

    async def failing_turn_on(call: ServiceCall) -> None:
        calls.append(call)
        raise HomeAssistantError("The bulb is unreachable")

    hass.services.async_register(LIGHT_DOMAIN, "turn_on", failing_turn_on)

    await _write_chars(hass, hk_driver, acc, {"on": 1})

    assert len(calls) == 1

    # The failed On=1 must not let a colour-only write turn the light on.
    await _write_chars(hass, hk_driver, acc, {"color_temp": 300})

    assert len(calls) == 1


async def test_a_pending_turn_off_is_not_undone_by_adaptive_lighting(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """While the entity still reports on after Off, the curve must not switch it back on."""
    acc = await _setup_light(hass, hk_driver, state=STATE_ON)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    call_turn_off = async_mock_service(hass, LIGHT_DOMAIN, "turn_off")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    assert len(call_turn_on) == 1

    # The mocked turn_off leaves the state on, like a slow entity that has
    # not caught up with the request yet.
    await _write_chars(hass, hk_driver, acc, {"on": 0})
    await _wait_for_light_coalesce(hass)
    assert len(call_turn_off) == 1

    assert acc.adaptive_lighting is not None
    acc.adaptive_lighting.discard_applied()
    _let_time_pass(hass, 60)
    await _wait_for_light_coalesce(hass)

    assert len(call_turn_on) == 1


async def test_a_turn_on_after_a_turn_off_unblocks_adaptive_lighting(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """An On that follows an Off before the entity reports off must not block the curve."""
    acc = await _setup_light(hass, hk_driver, state=STATE_ON)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    async_mock_service(hass, LIGHT_DOMAIN, "turn_off")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)

    # The mocked services leave the state on, like an entity that has not
    # caught up with either request.
    await _write_chars(hass, hk_driver, acc, {"on": 0})
    await _write_chars(hass, hk_driver, acc, {"on": 1})
    turn_ons_before = len(call_turn_on)

    assert acc.adaptive_lighting is not None
    acc.adaptive_lighting.discard_applied()
    _let_time_pass(hass, 60)
    await _wait_for_light_coalesce(hass)

    assert len(call_turn_on) == turn_ons_before + 1


async def test_an_older_failing_turn_off_does_not_clear_a_newer_one(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The curve stays blocked while the newest Off waits, whichever Off fails."""
    acc = await _setup_light(hass, hk_driver, state=STATE_ON)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    assert len(call_turn_on) == 1

    # Two Off requests run at once; the first one fails later, after the
    # second has been accepted. The entity keeps reporting on throughout.
    older_off = hass.loop.create_future()
    newer_off = hass.loop.create_future()
    newer_off.set_result(None)
    turn_off_outcomes = [older_off, newer_off]

    async def turn_off(call: ServiceCall) -> None:
        await turn_off_outcomes.pop(0)

    hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)

    await _submit_write(hass, acc, {"on": 0})
    await _submit_write(hass, acc, {"brightness": 0})

    older_off.set_exception(HomeAssistantError("The bulb is unreachable"))
    await hass.async_block_till_done()

    assert acc.adaptive_lighting is not None
    acc.adaptive_lighting.discard_applied()
    _let_time_pass(hass, 60)
    await _wait_for_light_coalesce(hass)

    assert len(call_turn_on) == 1


async def test_a_redundant_on_write_does_not_leave_a_pending_turn_on(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """On=1 for a light that is already on must not let a later colour write turn it on."""
    acc = await _setup_light(hass, hk_driver, state=STATE_ON)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    await _write_chars(hass, hk_driver, acc, {"on": 1})
    assert len(call_turn_on) == 1

    # The light goes off on its own, so no state event ever confirmed the On=1.
    hass.states.async_set(
        "light.demo",
        STATE_OFF,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP
            ],
            LightEntityStateAttribute.BRIGHTNESS: 255,
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 4000,
        },
    )
    await hass.async_block_till_done()

    await _write_chars(hass, hk_driver, acc, {"color_temp": 300})

    assert len(call_turn_on) == 1


async def test_a_brightness_turn_on_keeps_the_colour_write_that_follows(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A turn-on written as brightness alone is a pending on, like On=1."""
    acc = await _setup_light(hass, hk_driver, state=STATE_OFF)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    await _write_chars(hass, hk_driver, acc, {"brightness": 50})
    assert len(call_turn_on) == 1

    # The mocked turn_on leaves the state off, like an entity that has not
    # caught up with the request yet.
    await _write_chars(hass, hk_driver, acc, {"color_temp": 300})

    _, colour = call_turn_on
    assert colour.data[LightServiceArgument.COLOR_TEMP_KELVIN] == 3333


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

        assert acc.adaptive_lighting is not None
        async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
        await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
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
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    assert acc.adaptive_lighting is not None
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


async def test_a_light_without_colour_temperature_gets_no_adaptive_lighting(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The option alone does not add the characteristics to a brightness-only light."""
    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.BRIGHTNESS
            ],
            LightEntityStateAttribute.BRIGHTNESS: 255,
        },
    )
    await hass.async_block_till_done()
    acc = Light(
        hass, hk_driver, "Light", "light.demo", 1, {CONF_ADAPTIVE_LIGHTING: True}
    )
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    exposed = {
        characteristic.display_name
        for service in acc.services
        for characteristic in service.characteristics
    }
    await _write_chars(hass, hk_driver, acc, {"brightness": 50})

    assert not set(ADAPTIVE_LIGHTING_CHARS) & exposed
    assert len(call_turn_on) == 1
    assert call_turn_on[0].data[LightServiceArgument.BRIGHTNESS_PCT] == 50


async def test_a_point_the_light_rejected_is_sent_again_by_the_next_update(
    hass: HomeAssistant, hk_driver: HomeDriver, freezer: FrozenDateTimeFactory
) -> None:
    """The retry reaches the light as a service call, whatever the controller keeps."""
    acc = await _setup_light(hass, hk_driver)
    assert acc.adaptive_lighting is not None
    rejected: list[ServiceCall] = []

    async def unreachable_turn_on(call: ServiceCall) -> None:
        rejected.append(call)
        raise HomeAssistantError("The bulb is unreachable")

    hass.services.async_register(LIGHT_DOMAIN, "turn_on", unreachable_turn_on)
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    assert len(rejected) == 1

    landed = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    _let_time_pass(hass, 60)
    await _wait_for_light_coalesce(hass)

    assert len(landed) == 1
    assert landed[0].data == rejected[0].data


async def test_an_off_waits_for_a_batch_that_mixes_the_curve_and_a_brightness(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A slow batch of a person's brightness and a curve point cannot outlive an Off."""
    acc = await _setup_light(hass, hk_driver)
    batch_gate = asyncio.Event()
    landed: list[ServiceCall] = []
    landed_before_off: list[int] = []

    async def turn_on(call: ServiceCall) -> None:
        await batch_gate.wait()
        landed.append(call)

    async def turn_off(call: ServiceCall) -> None:
        landed_before_off.append(len(landed))

    hass.services.async_register(LIGHT_DOMAIN, "turn_on", turn_on)
    hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)
    acc.async_set_adaptive_color_temperature(250)
    await _submit_write(hass, acc, {"brightness": 60})

    await _submit_write(hass, acc, {"on": 0})
    batch_gate.set()
    await hass.async_block_till_done()

    assert landed[0].data[LightServiceArgument.BRIGHTNESS_PCT] == 60
    assert LightServiceArgument.COLOR_TEMP_KELVIN in landed[0].data
    assert landed_before_off == [1]


async def test_an_off_is_not_overtaken_by_a_device_command_still_running(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A device command that outlives its service call still finishes before the Off."""
    acc = await _setup_light(hass, hk_driver)
    device_gate = asyncio.Event()
    device: list[str] = []

    async def send_to_the_device() -> None:
        await device_gate.wait()
        device.append("on")

    async def turn_on(call: ServiceCall) -> None:
        # Like an integration that hands the command to an executor job.
        await asyncio.shield(asyncio.ensure_future(send_to_the_device()))

    async def turn_off(call: ServiceCall) -> None:
        device.append("off")

    hass.services.async_register(LIGHT_DOMAIN, "turn_on", turn_on)
    hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)
    acc.async_set_adaptive_color_temperature(300)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)

    await _submit_write(hass, acc, {"on": 0})
    device_gate.set()
    await hass.async_block_till_done()

    assert device == ["on", "off"]


async def test_the_commands_waiting_for_a_slow_write_are_sent_as_one(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The newest brightness and colour of the person go out in a single call."""
    acc = await _setup_light(hass, hk_driver)
    slow_gate = asyncio.Event()
    merged_gate = asyncio.Event()
    merged_gate.set()
    landed = await _start_a_slow_curve_write(hass, acc, [slow_gate, merged_gate])

    for writes in ({"brightness": 30}, {"brightness": 60}, {"color_temp": 400}):
        await _submit_write(hass, acc, writes)
    slow_gate.set()
    await hass.async_block_till_done()

    assert len(landed) == 2
    assert landed[1].data[LightServiceArgument.BRIGHTNESS_PCT] == 60
    assert landed[1].data[LightServiceArgument.COLOR_TEMP_KELVIN] == 2500


async def test_an_on_waits_for_the_off_in_flight(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A light is not asked to turn on while it is still being turned off."""
    acc = await _setup_light(hass, hk_driver)
    off_gate = asyncio.Event()
    asked: list[str] = []

    async def turn_off(call: ServiceCall) -> None:
        await off_gate.wait()
        asked.append("off")

    async def turn_on(call: ServiceCall) -> None:
        asked.append("on")

    hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)
    hass.services.async_register(LIGHT_DOMAIN, "turn_on", turn_on)

    await _submit_write(hass, acc, {"on": 0})
    await _submit_write(hass, acc, {"brightness": 50})
    off_gate.set()
    await hass.async_block_till_done()

    assert asked == ["off", "on"]


async def test_a_person_brightness_replaces_the_curve_point_waiting(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A point computed for the old brightness does not go out with the new one."""
    acc = await _setup_light(hass, hk_driver)
    slow_gate = asyncio.Event()
    next_gate = asyncio.Event()
    next_gate.set()
    landed = await _start_a_slow_curve_write(hass, acc, [slow_gate, next_gate])

    acc.async_set_adaptive_color_temperature(250)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)
    await _submit_write(hass, acc, {"brightness": 40})
    slow_gate.set()
    await hass.async_block_till_done()

    assert len(landed) == 2
    assert landed[1].data[LightServiceArgument.BRIGHTNESS_PCT] == 40
    assert LightServiceArgument.COLOR_TEMP_KELVIN not in landed[1].data


async def test_the_newest_curve_point_replaces_the_one_waiting(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A light that answers slowly is not sent points it has no time to show."""
    acc = await _setup_light(hass, hk_driver)
    slow_gate = asyncio.Event()
    next_gate = asyncio.Event()
    next_gate.set()
    landed = await _start_a_slow_curve_write(hass, acc, [slow_gate, next_gate])

    for mireds in (250, 200):
        acc.async_set_adaptive_color_temperature(mireds)
        _fire_light_coalesce(hass)
        await asyncio.sleep(0)
    slow_gate.set()
    await hass.async_block_till_done()

    assert [call.data[LightServiceArgument.COLOR_TEMP_KELVIN] for call in landed] == [
        3333,
        5000,
    ]


async def test_a_curve_point_dropped_for_an_off_that_fails_is_sent_again(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The controller does not remember a point the light never received."""
    acc = await _setup_light(hass, hk_driver, state=STATE_ON)
    assert acc.adaptive_lighting is not None
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)

    first_gate = asyncio.Event()
    resent_gate = asyncio.Event()
    resent_gate.set()
    landed: list[ServiceCall] = []
    gates = [first_gate, resent_gate]

    async def turn_on(call: ServiceCall) -> None:
        await gates.pop(0).wait()
        landed.append(call)

    async def failing_turn_off(call: ServiceCall) -> None:
        raise HomeAssistantError("The bulb is unreachable")

    hass.services.async_register(LIGHT_DOMAIN, "turn_on", turn_on)
    hass.services.async_register(LIGHT_DOMAIN, "turn_off", failing_turn_off)
    acc.adaptive_lighting.discard_applied()
    _let_time_pass(hass, 60)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)

    # A dimmer light moves the curve to another point, which has to wait.
    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP
            ],
            LightEntityStateAttribute.BRIGHTNESS: 128,
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 4000,
        },
    )
    await asyncio.sleep(0)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)
    await _submit_write(hass, acc, {"on": 0})
    first_gate.set()
    await hass.async_block_till_done()
    assert len(landed) == 1

    _let_time_pass(hass, 60)
    await _wait_for_light_coalesce(hass)

    assert len(landed) == 2


async def test_the_command_waiting_is_sent_when_the_one_in_flight_fails(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A light that rejected a command is still sent the next one."""
    acc = await _setup_light(hass, hk_driver)
    fail_gate = asyncio.Event()
    landed: list[ServiceCall] = []

    async def failing(call: ServiceCall) -> None:
        await fail_gate.wait()
        raise HomeAssistantError("The bulb is unreachable")

    async def working(call: ServiceCall) -> None:
        landed.append(call)

    outcomes = [failing, working]

    async def turn_on(call: ServiceCall) -> None:
        await outcomes.pop(0)(call)

    hass.services.async_register(LIGHT_DOMAIN, "turn_on", turn_on)
    await _submit_write(hass, acc, {"brightness": 30})
    await _submit_write(hass, acc, {"brightness": 60})
    fail_gate.set()
    await hass.async_block_till_done()

    assert [call.data[LightServiceArgument.BRIGHTNESS_PCT] for call in landed] == [60]


async def test_a_curve_point_joins_the_brightness_of_the_person_waiting(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The brightness and the point that follows it reach the light together."""
    acc = await _setup_light(hass, hk_driver)
    slow_gate = asyncio.Event()
    next_gate = asyncio.Event()
    next_gate.set()
    landed = await _start_a_slow_curve_write(hass, acc, [slow_gate, next_gate])

    await _submit_write(hass, acc, {"brightness": 40})
    acc.async_set_adaptive_color_temperature(250)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)
    slow_gate.set()
    await hass.async_block_till_done()

    assert len(landed) == 2
    assert landed[1].data[LightServiceArgument.BRIGHTNESS_PCT] == 40
    assert landed[1].data[LightServiceArgument.COLOR_TEMP_KELVIN] == 4000


async def test_a_curve_point_does_not_replace_the_colour_of_the_person_waiting(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A colour a person picked while the light was busy is the one it gets."""
    acc = await _setup_light(hass, hk_driver)
    slow_gate = asyncio.Event()
    next_gate = asyncio.Event()
    next_gate.set()
    landed = await _start_a_slow_curve_write(hass, acc, [slow_gate, next_gate])

    await _submit_write(hass, acc, {"color_temp": 400})
    acc.async_set_adaptive_color_temperature(250)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)
    slow_gate.set()
    await hass.async_block_till_done()

    assert [call.data[LightServiceArgument.COLOR_TEMP_KELVIN] for call in landed] == [
        3333,
        2500,
    ]


async def test_a_curve_point_does_not_undo_an_off_waiting_for_a_light_switched_on_elsewhere(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The Off the person asked for still goes out after something else lit the light."""
    acc = await _setup_light(hass, hk_driver, state=STATE_OFF)
    first_off_gate = asyncio.Event()
    second_off_gate = asyncio.Event()
    second_off_gate.set()
    gates = [first_off_gate, second_off_gate]
    off_calls: list[ServiceCall] = []

    async def turn_off(call: ServiceCall) -> None:
        await gates.pop(0).wait()
        off_calls.append(call)

    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)

    # The light is already off, so no turn-off is left pending for the curve.
    await _submit_write(hass, acc, {"on": 0})
    await _submit_write(hass, acc, {"on": 0})
    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP
            ],
            LightEntityStateAttribute.BRIGHTNESS: 255,
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 4000,
        },
    )
    await asyncio.sleep(0)
    acc.async_set_adaptive_color_temperature(250)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)
    first_off_gate.set()
    await hass.async_block_till_done()

    assert len(off_calls) == 2
    assert not call_turn_on


async def test_a_brightness_of_the_person_takes_the_curve_out_of_a_mixed_batch_waiting(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The point was computed for a brightness the person has since replaced."""
    acc = await _setup_light(hass, hk_driver)
    slow_gate = asyncio.Event()
    next_gate = asyncio.Event()
    next_gate.set()
    landed = await _start_a_slow_curve_write(hass, acc, [slow_gate, next_gate])

    acc.async_set_adaptive_color_temperature(250)
    await _submit_write(hass, acc, {"brightness": 60})
    await _submit_write(hass, acc, {"brightness": 30})
    slow_gate.set()
    await hass.async_block_till_done()

    assert len(landed) == 2
    assert landed[1].data[LightServiceArgument.BRIGHTNESS_PCT] == 30
    assert LightServiceArgument.COLOR_TEMP_KELVIN not in landed[1].data


async def _reload_light(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    old: Light,
    config: dict[str, Any] | None = None,
) -> Light:
    """Replace a light accessory the way a bridge reload does."""
    old.async_stop()
    new = Light(
        hass,
        hk_driver,
        "Light",
        old.entity_id,
        old.aid,
        config or {CONF_ADAPTIVE_LIGHTING: True},
    )
    hk_driver.add_accessory(new)
    new.run()
    # Not block_till_done: a call of the old accessory may still be in flight.
    await asyncio.sleep(0)
    return new


async def test_an_off_after_a_reload_waits_for_the_call_the_old_accessory_left_in_flight(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A reload does not let the new accessory overtake what is still running."""
    old = await _setup_light(hass, hk_driver)
    curve_gate = asyncio.Event()
    landed = await _start_a_slow_curve_write(hass, old, [curve_gate])
    landed_before_off: list[int] = []

    async def turn_off(call: ServiceCall) -> None:
        landed_before_off.append(len(landed))

    hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)
    new = await _reload_light(hass, hk_driver, old)

    await _submit_write(hass, new, {"on": 0})
    curve_gate.set()
    await hass.async_block_till_done()

    assert landed_before_off == [1]


async def test_a_command_waiting_in_the_old_accessory_is_sent_by_the_new_one(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """What a person asked before the reload reaches the light, as the new one builds it."""
    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP,
                ColorMode.RGB,
            ],
            LightEntityStateAttribute.BRIGHTNESS: 255,
        },
    )
    await hass.async_block_till_done()
    old = Light(
        hass, hk_driver, "Light", "light.demo", 1, {CONF_ADAPTIVE_LIGHTING: True}
    )
    hk_driver.add_accessory(old)
    old.run()
    await hass.async_block_till_done()
    curve_gate = asyncio.Event()
    next_gate = asyncio.Event()
    next_gate.set()
    landed = await _start_a_slow_curve_write(hass, old, [curve_gate, next_gate])

    await _submit_write(hass, old, {"color_temp": 400})
    # The reload brings a warm colour for the temperatures below the floor.
    await _reload_light(
        hass,
        hk_driver,
        old,
        {
            CONF_ADAPTIVE_LIGHTING: True,
            CONF_RGB_BELOW_KELVIN: 3000,
            CONF_WARM_RGB_COLOR: (255, 130, 30),
        },
    )
    curve_gate.set()
    await hass.async_block_till_done()

    assert len(landed) == 2
    assert LightServiceArgument.COLOR_TEMP_KELVIN in landed[0].data
    assert LightServiceArgument.RGB_COLOR in landed[1].data
    assert LightServiceArgument.COLOR_TEMP_KELVIN not in landed[1].data


async def _add_to_a_bridge(
    hass: HomeAssistant, driver: HomeDriver, config: dict[str, Any]
) -> Light:
    """Expose the light, as it is reported now, through one more bridge."""
    acc = Light(hass, driver, "Light", "light.demo", 1, config)
    driver.add_accessory(acc)
    acc.run()
    await asyncio.sleep(0)
    return acc


@pytest.mark.parametrize(
    "config",
    [
        pytest.param({CONF_ADAPTIVE_LIGHTING: True}, id="adaptive"),
        pytest.param({}, id="plain"),
    ],
)
async def test_an_off_waits_for_the_call_another_bridge_has_in_flight(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    run_driver: HomeDriver,
    config: dict[str, Any],
) -> None:
    """The commands of a light are ordered whichever bridge they come from."""
    first = await _setup_light(hass, hk_driver)
    curve_gate = asyncio.Event()
    landed = await _start_a_slow_curve_write(hass, first, [curve_gate])
    landed_before_off: list[int] = []

    async def turn_off(call: ServiceCall) -> None:
        landed_before_off.append(len(landed))

    hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)
    second = await _add_to_a_bridge(hass, run_driver, config)

    await _submit_write(hass, second, {"on": 0})
    curve_gate.set()
    await hass.async_block_till_done()

    assert landed_before_off == [1]


@pytest.mark.parametrize(
    "config",
    [
        pytest.param({CONF_ADAPTIVE_LIGHTING: True}, id="adaptive"),
        pytest.param({}, id="plain"),
    ],
)
async def test_an_off_of_another_bridge_holds_the_curve(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    run_driver: HomeDriver,
    config: dict[str, Any],
) -> None:
    """The curve of one bridge does not undo the Off sent through the other."""
    first = await _setup_light(hass, hk_driver)
    second = await _add_to_a_bridge(hass, run_driver, config)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    async_mock_service(hass, LIGHT_DOMAIN, "turn_off")
    await _write_chars(hass, run_driver, second, {"on": 0})

    first.async_set_adaptive_color_temperature(400)
    await _wait_for_light_coalesce(hass)

    assert not call_turn_on


async def test_each_bridge_sends_its_command_with_its_own_settings(
    hass: HomeAssistant, hk_driver: HomeDriver, run_driver: HomeDriver
) -> None:
    """A colour that waited for another bridge keeps the calibration of its own."""
    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP,
                ColorMode.RGB,
            ],
            LightEntityStateAttribute.BRIGHTNESS: 255,
        },
    )
    first = await _add_to_a_bridge(hass, hk_driver, {CONF_ADAPTIVE_LIGHTING: True})
    first_gate = asyncio.Event()
    second_gate = asyncio.Event()
    second_gate.set()
    landed = await _start_a_slow_curve_write(hass, first, [first_gate, second_gate])
    second = await _add_to_a_bridge(
        hass,
        run_driver,
        {
            CONF_ADAPTIVE_LIGHTING: True,
            CONF_RGB_BELOW_KELVIN: 3000,
            CONF_WARM_RGB_COLOR: (255, 130, 30),
        },
    )

    await _submit_write(hass, second, {"color_temp": 500})
    first_gate.set()
    await hass.async_block_till_done()

    assert LightServiceArgument.COLOR_TEMP_KELVIN in landed[0].data
    assert LightServiceArgument.RGB_COLOR in landed[1].data


async def test_an_off_waits_for_the_calls_sent_before_the_option_was_on(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A reload that enables the option does not lose sight of an older call."""
    old = await _setup_plain_light(hass, hk_driver)
    gate = asyncio.Event()
    landed: list[ServiceCall] = []
    landed_before_off: list[int] = []

    async def turn_on(call: ServiceCall) -> None:
        await gate.wait()
        landed.append(call)

    async def turn_off(call: ServiceCall) -> None:
        landed_before_off.append(len(landed))

    hass.services.async_register(LIGHT_DOMAIN, "turn_on", turn_on)
    hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)
    await _submit_write(hass, old, {"brightness": 30})
    new = await _reload_light(hass, hk_driver, old)

    await _submit_write(hass, new, {"on": 0})
    gate.set()
    await hass.async_block_till_done()

    assert landed_before_off == [1]


async def test_a_command_of_the_person_keeps_waiting_past_the_timeout(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A turn-off is not forgotten because the call in flight is slow."""
    acc = await _setup_light(hass, hk_driver)
    curve_gate = asyncio.Event()
    await _start_a_slow_curve_write(hass, acc, [curve_gate])
    turned_off: list[ServiceCall] = []

    async def turn_off(call: ServiceCall) -> None:
        turned_off.append(call)

    hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)
    await _submit_write(hass, acc, {"on": 0})

    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=LIGHT_COMMAND_WAIT_TIMEOUT)
    )
    await asyncio.sleep(0)
    assert turned_off == []
    assert acc.turn_off_pending

    curve_gate.set()
    await hass.async_block_till_done()

    assert len(turned_off) == 1


@pytest.mark.parametrize(
    ("seconds", "temperatures"),
    [
        pytest.param(LIGHT_COMMAND_WAIT_TIMEOUT - 1, [3333, 2500], id="before-expiry"),
        pytest.param(LIGHT_COMMAND_WAIT_TIMEOUT, [3333], id="at-expiry"),
    ],
)
async def test_queued_curve_expiry(
    hass: HomeAssistant, hk_driver: HomeDriver, seconds: int, temperatures: list[int]
) -> None:
    """The queued temperature expires exactly at the wait timeout."""
    acc = await _setup_light(hass, hk_driver)
    curve_gate = asyncio.Event()
    next_gate = asyncio.Event()
    next_gate.set()
    landed = await _start_a_slow_curve_write(hass, acc, [curve_gate, next_gate])
    acc.async_set_adaptive_color_temperature(400)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)

    _let_time_pass(hass, seconds)
    await asyncio.sleep(0)
    curve_gate.set()
    await hass.async_block_till_done()

    assert [
        call.data[LightServiceArgument.COLOR_TEMP_KELVIN] for call in landed
    ] == temperatures


async def test_only_the_curve_leaves_a_batch_that_waits_past_the_timeout(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The brightness of the person goes out; the curve's temperature does not."""
    acc = await _setup_light(hass, hk_driver)
    curve_gate = asyncio.Event()
    next_gate = asyncio.Event()
    next_gate.set()
    landed = await _start_a_slow_curve_write(hass, acc, [curve_gate, next_gate])
    await _submit_write(hass, acc, {"brightness": 30})
    acc.async_set_adaptive_color_temperature(400)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)

    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=LIGHT_COMMAND_WAIT_TIMEOUT)
    )
    await asyncio.sleep(0)
    curve_gate.set()
    await hass.async_block_till_done()

    assert len(landed) == 2
    assert landed[1].data[LightServiceArgument.BRIGHTNESS_PCT] == 30
    assert LightServiceArgument.COLOR_TEMP_KELVIN not in landed[1].data


async def test_an_on_that_supersedes_a_pending_off_keeps_the_colour_write_that_follows(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Off and On before the entity reports either must not drop the next colour."""
    acc = await _setup_light(hass, hk_driver, state=STATE_ON)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    async_mock_service(hass, LIGHT_DOMAIN, "turn_off")

    # The mocked services leave the state on, like an entity that has not
    # caught up with either request.
    await _write_chars(hass, hk_driver, acc, {"on": 0})
    await _write_chars(hass, hk_driver, acc, {"on": 1})
    assert len(call_turn_on) == 1

    # The off arrives late, after both requests were sent.
    hass.states.async_set(
        "light.demo",
        STATE_OFF,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP
            ],
            LightEntityStateAttribute.BRIGHTNESS: 255,
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 4000,
        },
    )
    await hass.async_block_till_done()
    await _write_chars(hass, hk_driver, acc, {"color_temp": 300})

    _, colour = call_turn_on
    assert colour.data[LightServiceArgument.COLOR_TEMP_KELVIN] == 3333


async def test_a_curve_point_after_a_reload_does_not_undo_an_off_still_in_flight(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The replacement accessory knows the Off its predecessor sent."""
    old = await _setup_light(hass, hk_driver, state=STATE_ON)
    off_gate = asyncio.Event()
    turned_on: list[ServiceCall] = []

    async def turn_off(call: ServiceCall) -> None:
        await off_gate.wait()

    async def turn_on(call: ServiceCall) -> None:
        turned_on.append(call)

    hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)
    hass.services.async_register(LIGHT_DOMAIN, "turn_on", turn_on)
    await _submit_write(hass, old, {"on": 0})

    # The entity still reports on, as it does until the Off has taken effect.
    new = await _reload_light(hass, hk_driver, old)
    assert new.turn_off_pending
    new.async_set_adaptive_color_temperature(300)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)
    off_gate.set()
    await hass.async_block_till_done()

    assert turned_on == []


async def test_a_colour_write_after_a_reload_keeps_the_turn_on_of_the_old_accessory(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A turn-on the entity has not confirmed yet survives the reload."""
    old = await _setup_light(hass, hk_driver, state=STATE_OFF)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_chars(hass, hk_driver, old, {"on": 1})
    assert len(call_turn_on) == 1

    new = await _reload_light(hass, hk_driver, old)
    await _write_chars(hass, hk_driver, new, {"color_temp": 300})

    _, colour = call_turn_on
    assert colour.data[LightServiceArgument.COLOR_TEMP_KELVIN] == 3333


async def test_a_manual_temperature_kept_across_a_reload_is_held_to_the_new_range(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A write queued before the reload does not go beyond the override that follows."""
    old = await _setup_light(hass, hk_driver)
    curve_gate = asyncio.Event()
    next_gate = asyncio.Event()
    next_gate.set()
    landed = await _start_a_slow_curve_write(hass, old, [curve_gate, next_gate])
    # 500 mireds (2000 K) is inside the range the old accessory advertises.
    await _submit_write(hass, old, {"color_temp": 500})

    await _reload_light(
        hass,
        hk_driver,
        old,
        {CONF_ADAPTIVE_LIGHTING: True, CONF_MIN_COLOR_TEMP_KELVIN: 2700},
    )
    curve_gate.set()
    await hass.async_block_till_done()

    assert len(landed) == 2
    assert landed[1].data[LightServiceArgument.COLOR_TEMP_KELVIN] == (
        color_temperature_mired_to_kelvin(370)
    )


@pytest.mark.parametrize(
    ("new_color_mode", "writes", "sent_after_the_reload"),
    [
        pytest.param(
            ColorMode.COLOR_TEMP,
            {"hue": 120},
            [],
            id="hue for a light that lost colour",
        ),
        pytest.param(
            ColorMode.COLOR_TEMP,
            {"hue": 120, "brightness": 30},
            [
                {
                    CommonServiceArgument.ENTITY_ID: "light.demo",
                    LightServiceArgument.BRIGHTNESS_PCT: 30,
                }
            ],
            id="hue and brightness for a light that lost colour",
        ),
        pytest.param(
            ColorMode.BRIGHTNESS,
            {"color_temp": 400},
            [],
            id="temperature for a light that only dims now",
        ),
    ],
)
async def test_what_the_replacement_cannot_show_is_left_out_of_the_queued_write(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    new_color_mode: ColorMode,
    writes: dict[str, int],
    sent_after_the_reload: list[dict[str, Any]],
) -> None:
    """A light that lost a capability still gets the rest of the request."""
    attributes = {
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
            ColorMode.COLOR_TEMP,
            ColorMode.RGB,
        ],
        LightEntityStateAttribute.BRIGHTNESS: 255,
    }
    hass.states.async_set("light.demo", STATE_ON, attributes)
    await hass.async_block_till_done()
    old = Light(
        hass, hk_driver, "Light", "light.demo", 1, {CONF_ADAPTIVE_LIGHTING: True}
    )
    hk_driver.add_accessory(old)
    old.run()
    await hass.async_block_till_done()
    curve_gate = asyncio.Event()
    next_gate = asyncio.Event()
    next_gate.set()
    landed = await _start_a_slow_curve_write(hass, old, [curve_gate, next_gate])
    await _submit_write(hass, old, writes)

    old.async_stop()
    hass.states.async_set(
        "light.demo",
        STATE_ON,
        attributes
        | {LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [new_color_mode]},
    )
    await _reload_light(hass, hk_driver, old)
    curve_gate.set()
    await hass.async_block_till_done()

    assert [call.data for call in landed[1:]] == sent_after_the_reload


async def _report_dimming(hass: HomeAssistant, acc: Light) -> None:
    """Trigger a new point without advancing the command timers."""
    state = hass.states.get(acc.entity_id)
    hass.states.async_set(
        acc.entity_id,
        STATE_ON,
        {**state.attributes, LightEntityStateAttribute.BRIGHTNESS: 50},
    )
    await asyncio.sleep(0)


async def _curve_tick(hass: HomeAssistant, acc: Light) -> None:
    """Let the running schedule write its next point, as its timer would."""
    assert acc.adaptive_lighting is not None
    acc.adaptive_lighting.discard_applied()
    _let_time_pass(hass, 60)


async def test_a_point_of_the_curve_is_not_reported_as_a_command(
    hass: HomeAssistant, hk_driver: HomeDriver, events: list[Event]
) -> None:
    """The curve writes every minute, which is no request from the person."""
    acc = await _setup_light(hass, hk_driver)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    await _curve_tick(hass, acc)
    await _wait_for_light_coalesce(hass)

    assert len(call_turn_on) == 2
    assert not events


@pytest.mark.parametrize(
    "updates",
    [
        pytest.param((), id="manual"),
        pytest.param((_report_dimming,), id="batched-with-curve"),
    ],
)
async def test_manual_brightness_emits_one_event(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    events: list[Event],
    updates: tuple[Callable[[HomeAssistant, Light], Coroutine[Any, Any, None]], ...],
) -> None:
    """A brightness write emits one event even when batched with a curve point."""
    acc = await _setup_light(hass, hk_driver)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    call_turn_on.clear()

    await _send_chars(hk_driver, acc, {"brightness": 30})
    for update in updates:
        await update(hass, acc)
    await _wait_for_light_coalesce(hass)

    (call,) = call_turn_on
    assert call.data[LightServiceArgument.BRIGHTNESS_PCT] == 30
    assert (LightServiceArgument.COLOR_TEMP_KELVIN in call.data) is bool(updates)
    assert [event.data[ATTR_SERVICE] for event in events] == ["turn_on"]


async def _start_a_schedule_with_a_slow_write(
    hass: HomeAssistant, acc: Light, gates: list[asyncio.Event]
) -> list[ServiceCall]:
    """Start a schedule and leave the first write of the curve in flight."""
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    landed: list[ServiceCall] = []

    async def turn_on(call: ServiceCall) -> None:
        await gates.pop(0).wait()
        landed.append(call)

    hass.services.async_register(LIGHT_DOMAIN, "turn_on", turn_on)
    await _curve_tick(hass, acc)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)
    return landed


async def test_a_curve_point_waiting_is_not_sent_once_the_transition_is_disabled(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Switching adaptive lighting off must not be followed by one more point."""
    acc = await _setup_light(hass, hk_driver)
    curve_gate = asyncio.Event()
    next_gate = asyncio.Event()
    next_gate.set()
    landed = await _start_a_schedule_with_a_slow_write(
        hass, acc, [curve_gate, next_gate]
    )
    await _curve_tick(hass, acc)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)

    assert acc.adaptive_lighting is not None
    acc.adaptive_lighting.disable("test")
    curve_gate.set()
    await hass.async_block_till_done()

    assert len(landed) == 1


async def test_a_curve_point_in_the_coalescing_window_is_not_sent_once_disabled(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A point written just before the transition ends does not go out."""
    acc = await _setup_light(hass, hk_driver)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    turn_ons_before = len(call_turn_on)

    await _curve_tick(hass, acc)
    assert acc.adaptive_lighting is not None
    acc.adaptive_lighting.disable("test")
    await _wait_for_light_coalesce(hass)

    assert len(call_turn_on) == turn_ons_before


async def test_the_write_flushed_on_stop_does_not_start_another_curve_point(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A light that reports at once does not wake the accessory being stopped."""
    acc = await _setup_light(hass, hk_driver)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    landed: list[ServiceCall] = []

    async def turn_on(call: ServiceCall) -> None:
        landed.append(call)
        state = hass.states.get("light.demo")
        hass.states.async_set(
            "light.demo",
            STATE_ON,
            {**state.attributes, LightEntityStateAttribute.BRIGHTNESS: 77},
        )

    hass.services.async_register(LIGHT_DOMAIN, "turn_on", turn_on)
    await _send_chars(hk_driver, acc, {"brightness": 30})
    acc.async_stop()
    await _wait_for_light_coalesce(hass)

    assert len(landed) == 1
    assert landed[0].data[LightServiceArgument.BRIGHTNESS_PCT] == 30


async def test_the_brightness_of_the_person_still_goes_out_when_the_transition_ends(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Only the curve's temperature leaves a command that mixes both."""
    acc = await _setup_light(hass, hk_driver)
    curve_gate = asyncio.Event()
    next_gate = asyncio.Event()
    next_gate.set()
    landed = await _start_a_schedule_with_a_slow_write(
        hass, acc, [curve_gate, next_gate]
    )
    await _submit_write(hass, acc, {"brightness": 30})
    await _report_dimming(hass, acc)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)

    assert acc.adaptive_lighting is not None
    acc.adaptive_lighting.disable("test")
    curve_gate.set()
    await hass.async_block_till_done()

    assert len(landed) == 2
    assert landed[1].data[LightServiceArgument.BRIGHTNESS_PCT] == 30
    assert LightServiceArgument.COLOR_TEMP_KELVIN not in landed[1].data


async def test_a_reload_keeps_the_turn_on_the_entity_has_not_confirmed_yet(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The state the new accessory loads is not the entity's answer to the On."""
    old = await _setup_light(hass, hk_driver, state=STATE_ON)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    async_mock_service(hass, LIGHT_DOMAIN, "turn_off")

    # The mocked services leave the state on, like an entity that has not
    # caught up with either request.
    await _write_chars(hass, hk_driver, old, {"on": 0})
    await _write_chars(hass, hk_driver, old, {"on": 1})
    assert len(call_turn_on) == 1

    new = await _reload_light(hass, hk_driver, old)

    # The off arrives late, after the reload.
    hass.states.async_set(
        "light.demo",
        STATE_OFF,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP
            ],
            LightEntityStateAttribute.BRIGHTNESS: 255,
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 4000,
        },
    )
    await hass.async_block_till_done()
    await _write_chars(hass, hk_driver, new, {"color_temp": 300})

    _, colour = call_turn_on
    assert colour.data[LightServiceArgument.COLOR_TEMP_KELVIN] == 3333


async def test_the_state_the_entity_reports_confirms_the_pending_requests(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A state change after the request is what clears the pending flags."""
    acc = await _setup_light(hass, hk_driver, state=STATE_ON)
    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    async_mock_service(hass, LIGHT_DOMAIN, "turn_off")
    attributes: dict[str, Any] = {
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.COLOR_TEMP],
        LightEntityStateAttribute.BRIGHTNESS: 255,
        LightEntityStateAttribute.COLOR_TEMP_KELVIN: 4000,
    }

    await _write_chars(hass, hk_driver, acc, {"on": 0})
    assert acc.turn_off_pending
    hass.states.async_set("light.demo", STATE_OFF, attributes)
    await hass.async_block_till_done()
    assert not acc.turn_off_pending

    await _write_chars(hass, hk_driver, acc, {"on": 1})
    hass.states.async_set("light.demo", STATE_ON, attributes)
    await hass.async_block_till_done()
    calls.clear()
    await _switch_the_light_off_elsewhere(hass)
    await _write_chars(hass, hk_driver, acc, {"color_temp": 300})
    assert not calls


async def _setup_plain_light(hass: HomeAssistant, hk_driver: HomeDriver) -> Light:
    """Create a light accessory that did not opt in to adaptive lighting."""
    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP
            ],
            LightEntityStateAttribute.BRIGHTNESS: 255,
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 4000,
        },
    )
    await hass.async_block_till_done()
    acc = Light(hass, hk_driver, "Light", "light.demo", 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()
    return acc


async def _write_two_brightnesses_behind_a_held_call(
    hass: HomeAssistant, hk_driver: HomeDriver, acc: Light
) -> tuple[list[ServiceCall], asyncio.Event]:
    """Write two brightnesses while the call of the first is held back."""
    release = asyncio.Event()
    started: list[ServiceCall] = []

    async def turn_on(call: ServiceCall) -> None:
        started.append(call)
        await release.wait()

    hass.services.async_register(LIGHT_DOMAIN, "turn_on", turn_on)
    for brightness in (30, 60):
        await _submit_write(hass, acc, {"brightness": brightness})
    return started, release


@pytest.mark.parametrize(
    ("setup_light", "before_release"),
    [
        pytest.param(_setup_plain_light, [30, 60], id="plain"),
        pytest.param(_setup_light, [30], id="adaptive"),
    ],
)
async def test_brightness_write_order(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    setup_light: Callable[[HomeAssistant, HomeDriver], Coroutine[Any, Any, Light]],
    before_release: list[int],
) -> None:
    """Only adaptive lights serialize independent brightness writes."""
    acc = await setup_light(hass, hk_driver)
    started, release = await _write_two_brightnesses_behind_a_held_call(
        hass, hk_driver, acc
    )
    assert _brightnesses(started) == before_release
    release.set()
    await hass.async_block_till_done()
    assert _brightnesses(started) == [30, 60]


async def _leave_adaptive_lighting_behind_a_held_call(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    config: dict[str, Any] | None = None,
) -> tuple[Light, list[ServiceCall], asyncio.Event]:
    """Turn the option off while one call is in flight and another one waits."""
    old = await _setup_light(hass, hk_driver)
    started, release = await _write_two_brightnesses_behind_a_held_call(
        hass, hk_driver, old
    )
    new = await _reload_light(
        hass, hk_driver, old, {CONF_ADAPTIVE_LIGHTING: False, **(config or {})}
    )
    return new, started, release


def _brightnesses(calls: list[ServiceCall]) -> list[int]:
    """Return the brightness of each light.turn_on call."""
    return [call.data[LightServiceArgument.BRIGHTNESS_PCT] for call in calls]


async def test_a_replacement_without_adaptive_lighting_waits_for_the_old_queue(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The newer brightness lands after the call in flight, not ahead of it."""
    new, started, release = await _leave_adaptive_lighting_behind_a_held_call(
        hass, hk_driver
    )

    await _submit_write(hass, new, {"brightness": 90})
    assert _brightnesses(started) == [30]

    release.set()
    await hass.async_block_till_done()
    assert _brightnesses(started) == [30, 90]


async def test_an_off_of_the_replacement_does_not_overtake_the_call_in_flight(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """An older turn-on of the old accessory cannot land after the Off."""
    new, started, release = await _leave_adaptive_lighting_behind_a_held_call(
        hass, hk_driver
    )
    turned_off: list[ServiceCall] = []

    async def turn_off(call: ServiceCall) -> None:
        turned_off.append(call)

    hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)
    await _submit_write(hass, new, {"on": 0})
    assert not turned_off

    release.set()
    await hass.async_block_till_done()
    assert len(turned_off) == 1
    assert _brightnesses(started) == [30]


async def test_the_replacement_sends_what_waited_with_its_own_settings(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A queued colour is held to the range of the accessory that sends it."""
    old = await _setup_light(hass, hk_driver)
    started, release = await _write_two_brightnesses_behind_a_held_call(
        hass, hk_driver, old
    )
    await _submit_write(hass, old, {"color_temp": 500})

    await _reload_light(
        hass,
        hk_driver,
        old,
        {CONF_ADAPTIVE_LIGHTING: False, CONF_MIN_COLOR_TEMP_KELVIN: 3000},
    )
    release.set()
    await hass.async_block_till_done()

    assert started[1].data[LightServiceArgument.COLOR_TEMP_KELVIN] >= 3000


async def test_a_new_colour_keeps_the_brightness_that_waited(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A colour does not replace the brightness asked for before the reload."""
    new, started, release = await _leave_adaptive_lighting_behind_a_held_call(
        hass, hk_driver
    )

    await _submit_write(hass, new, {"color_temp": 250})
    release.set()
    await hass.async_block_till_done()

    assert _brightnesses(started) == [30, 60]
    assert started[1].data[LightServiceArgument.COLOR_TEMP_KELVIN] == 4000


async def test_the_replacement_sends_at_once_after_the_old_queue_drained(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The queue is only kept until what it inherited is gone."""
    new, started, release = await _leave_adaptive_lighting_behind_a_held_call(
        hass, hk_driver
    )
    release.set()
    await hass.async_block_till_done()
    started.clear()
    release.clear()

    for brightness in (70, 80):
        await _submit_write(hass, new, {"brightness": brightness})

    assert _brightnesses(started) == [70, 80]
    release.set()
    await hass.async_block_till_done()


async def test_a_curve_point_left_waiting_is_not_sent_by_a_plain_replacement(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A bridge reload may not stop the old accessory, so the new one drops it."""
    old = await _setup_light(hass, hk_driver)
    curve_gate = asyncio.Event()
    next_gate = asyncio.Event()
    next_gate.set()
    landed = await _start_a_slow_curve_write(hass, old, [curve_gate, next_gate])
    await _submit_write(hass, old, {"brightness": 30})
    old.async_set_adaptive_color_temperature(400)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)

    new = Light(
        hass,
        hk_driver,
        "Light",
        "light.demo",
        old.aid,
        {CONF_ADAPTIVE_LIGHTING: False},
    )
    hk_driver.add_accessory(new)
    new.run()
    curve_gate.set()
    await hass.async_block_till_done()

    assert landed[1].data[LightServiceArgument.BRIGHTNESS_PCT] == 30
    assert LightServiceArgument.COLOR_TEMP_KELVIN not in landed[1].data
    old.async_stop()


async def test_a_brightness_update_of_a_light_already_on_does_not_confirm_a_turn_on(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Only the light coming on confirms the On, not a change while it stays on."""
    acc = await _setup_light(hass, hk_driver, state=STATE_ON)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    async_mock_service(hass, LIGHT_DOMAIN, "turn_off")
    attributes: dict[str, Any] = {
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.COLOR_TEMP],
        LightEntityStateAttribute.BRIGHTNESS: 255,
        LightEntityStateAttribute.COLOR_TEMP_KELVIN: 4000,
    }

    # The mocked services leave the state on, like an entity that has not
    # caught up with either request.
    await _write_chars(hass, hk_driver, acc, {"on": 0})
    await _write_chars(hass, hk_driver, acc, {"on": 1})
    assert len(call_turn_on) == 1

    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {**attributes, LightEntityStateAttribute.BRIGHTNESS: 128},
    )
    await hass.async_block_till_done()

    # The off arrives late, and the colour write that follows is still wanted.
    hass.states.async_set("light.demo", STATE_OFF, attributes)
    await hass.async_block_till_done()
    await _write_chars(hass, hk_driver, acc, {"color_temp": 300})

    _, colour = call_turn_on
    assert colour.data[LightServiceArgument.COLOR_TEMP_KELVIN] == 3333


async def test_a_light_coming_on_confirms_the_turn_on_even_from_an_unavailable_state(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A state that was not on, whatever it was, is the light answering the On."""
    acc = await _setup_light(hass, hk_driver, state=STATE_OFF)
    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    attributes: dict[str, Any] = {
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.COLOR_TEMP],
        LightEntityStateAttribute.BRIGHTNESS: 255,
        LightEntityStateAttribute.COLOR_TEMP_KELVIN: 4000,
    }

    await _write_chars(hass, hk_driver, acc, {"on": 1})
    hass.states.async_set("light.demo", STATE_UNAVAILABLE, attributes)
    await hass.async_block_till_done()
    hass.states.async_set("light.demo", STATE_ON, attributes)
    await hass.async_block_till_done()

    calls.clear()
    await _switch_the_light_off_elsewhere(hass)
    await _write_chars(hass, hk_driver, acc, {"color_temp": 300})
    assert not calls


async def _switch_the_light_off_elsewhere(hass: HomeAssistant) -> None:
    """Report the light off, as if another source had switched it off."""
    hass.states.async_set(
        "light.demo",
        STATE_OFF,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP
            ],
            LightEntityStateAttribute.BRIGHTNESS: 255,
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 4000,
        },
    )
    await asyncio.sleep(0)


async def test_a_colour_write_waiting_does_not_switch_on_a_light_turned_off_meanwhile(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A colour on its own is never a request to turn the light back on."""
    acc = await _setup_light(hass, hk_driver)
    curve_gate = asyncio.Event()
    next_gate = asyncio.Event()
    next_gate.set()
    landed = await _start_a_slow_curve_write(hass, acc, [curve_gate, next_gate])
    await _submit_write(hass, acc, {"color_temp": 400})

    await _switch_the_light_off_elsewhere(hass)
    curve_gate.set()
    await hass.async_block_till_done()

    assert len(landed) == 1


async def test_a_brightness_waiting_is_still_sent_to_a_light_turned_off_meanwhile(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A brightness is a request to turn the light on, and goes out."""
    acc = await _setup_light(hass, hk_driver)
    curve_gate = asyncio.Event()
    next_gate = asyncio.Event()
    next_gate.set()
    landed = await _start_a_slow_curve_write(hass, acc, [curve_gate, next_gate])
    await _submit_write(hass, acc, {"brightness": 40, "color_temp": 400})

    await _switch_the_light_off_elsewhere(hass)
    curve_gate.set()
    await hass.async_block_till_done()

    assert len(landed) == 2
    assert landed[1].data[LightServiceArgument.BRIGHTNESS_PCT] == 40


def _let_time_pass(hass: HomeAssistant, seconds: int) -> None:
    """Fire the timers that fall due after the given time."""
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))


async def test_an_off_goes_out_when_the_call_in_flight_never_returns(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A handler that hangs does not hold back the Off of the person for ever."""
    acc = await _setup_light(hass, hk_driver)
    hung_call = asyncio.Event()
    await _start_a_slow_curve_write(hass, acc, [hung_call])
    turned_off: list[ServiceCall] = []

    async def turn_off(call: ServiceCall) -> None:
        turned_off.append(call)

    hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)
    await _submit_write(hass, acc, {"on": 0})
    assert turned_off == []

    _let_time_pass(hass, LIGHT_CALL_ABANDON_TIMEOUT)
    await asyncio.sleep(0)

    assert len(turned_off) == 1
    hung_call.set()
    await hass.async_block_till_done()


async def test_a_slow_call_that_returns_in_time_still_holds_the_next_command_back(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The queue only gives up on a call after the whole timeout."""
    acc = await _setup_light(hass, hk_driver)
    slow_call = asyncio.Event()
    await _start_a_slow_curve_write(hass, acc, [slow_call])
    turned_off: list[ServiceCall] = []

    async def turn_off(call: ServiceCall) -> None:
        turned_off.append(call)

    hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)
    await _submit_write(hass, acc, {"on": 0})

    _let_time_pass(hass, LIGHT_CALL_ABANDON_TIMEOUT - 1)
    await asyncio.sleep(0)
    assert turned_off == []

    slow_call.set()
    await hass.async_block_till_done()
    assert len(turned_off) == 1


async def test_a_call_given_up_on_that_ends_late_does_not_release_the_slot_again(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """What the abandoned call leaves behind does not undo the Off that followed."""
    acc = await _setup_light(hass, hk_driver)
    hung_call = asyncio.Event()
    next_gate = asyncio.Event()
    next_gate.set()
    landed = await _start_a_slow_curve_write(hass, acc, [hung_call, next_gate])
    off_gate = asyncio.Event()
    turned_off: list[ServiceCall] = []

    async def turn_off(call: ServiceCall) -> None:
        turned_off.append(call)
        await off_gate.wait()

    hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)
    await _submit_write(hass, acc, {"on": 0})
    _let_time_pass(hass, LIGHT_CALL_ABANDON_TIMEOUT)
    await asyncio.sleep(0)
    assert len(turned_off) == 1
    assert acc.turn_off_pending

    # The call that was given up on ends now, while the Off is in flight.
    hung_call.set()
    await asyncio.sleep(0)
    await _submit_write(hass, acc, {"brightness": 50})

    # The brightness waits for the Off, as if the old call had never ended.
    assert len(landed) == 1
    off_gate.set()
    await hass.async_block_till_done()
    assert len(landed) == 2
    assert landed[1].data[LightServiceArgument.BRIGHTNESS_PCT] == 50


@pytest.mark.parametrize(
    "make_light_unavailable",
    [
        pytest.param(
            lambda hass: hass.states.async_set("light.demo", STATE_UNAVAILABLE),
            id="unavailable",
        ),
        pytest.param(
            lambda hass: hass.states.async_remove("light.demo"),
            id="removed",
        ),
    ],
)
async def test_a_queued_curve_point_is_dropped_when_the_light_stops_being_available(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    make_light_unavailable: Callable[[HomeAssistant], None],
) -> None:
    """The brightness of the person still goes out, without the curve's temperature."""
    acc = await _setup_light(hass, hk_driver)
    curve_gate = asyncio.Event()
    next_gate = asyncio.Event()
    next_gate.set()
    landed = await _start_a_slow_curve_write(hass, acc, [curve_gate, next_gate])
    await _submit_write(hass, acc, {"brightness": 30})
    acc.async_set_adaptive_color_temperature(400)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)

    make_light_unavailable(hass)
    await asyncio.sleep(0)
    curve_gate.set()
    await hass.async_block_till_done()

    assert len(landed) == 2
    assert landed[1].data[LightServiceArgument.BRIGHTNESS_PCT] == 30
    assert LightServiceArgument.COLOR_TEMP_KELVIN not in landed[1].data


async def test_a_new_write_that_joins_a_repeated_command_is_reported(
    hass: HomeAssistant, hk_driver: HomeDriver, events: list[Event]
) -> None:
    """Only what the person already asked for goes unreported."""
    acc = await _setup_light(hass, hk_driver)
    hung_call = asyncio.Event()
    next_gate = asyncio.Event()
    next_gate.set()
    landed = await _start_a_slow_curve_write(hass, acc, [hung_call, next_gate])
    off_gate = asyncio.Event()

    async def turn_off(call: ServiceCall) -> None:
        await off_gate.wait()

    hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)
    await _submit_write(hass, acc, {"on": 0})
    _let_time_pass(hass, LIGHT_CALL_ABANDON_TIMEOUT)
    await asyncio.sleep(0)
    # The Off is to be repeated once the first one returns.
    hung_call.set()
    await asyncio.sleep(0)

    await _submit_write(hass, acc, {"brightness": 50})
    off_gate.set()
    await hass.async_block_till_done()

    assert landed[1].data[LightServiceArgument.BRIGHTNESS_PCT] == 50
    assert [event.data[ATTR_SERVICE] for event in events] == ["turn_off", "turn_on"]


async def test_a_curve_point_still_coalescing_is_dropped_when_the_light_goes_off(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A point not sent yet does not ride along with a brightness of the person."""
    acc = await _setup_light(hass, hk_driver)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _send_chars(hk_driver, acc, {"brightness": 30})
    acc.async_set_adaptive_color_temperature(400)

    await _switch_the_light_off_elsewhere(hass)
    await _wait_for_light_coalesce(hass)

    assert len(call_turn_on) == 1
    assert call_turn_on[0].data[LightServiceArgument.BRIGHTNESS_PCT] == 30
    assert LightServiceArgument.COLOR_TEMP_KELVIN not in call_turn_on[0].data


async def _switch_off_and_collect_the_accessory(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Send an Off the light does not report, then drop the accessory for good."""
    acc = await _setup_light(hass, hk_driver)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_off")
    await _send_chars(hk_driver, acc, {"on": 0})
    await _wait_for_light_coalesce(hass)
    acc.async_stop()
    hk_driver.accessory = None
    del acc
    gc.collect()


async def test_the_replacement_inherits_an_unconfirmed_off_after_garbage_collection(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The slot does not die with the accessory that was torn down."""
    await _switch_off_and_collect_the_accessory(hass, hk_driver)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    new = Light(
        hass,
        hk_driver,
        "Light",
        "light.demo",
        1,
        {CONF_ADAPTIVE_LIGHTING: True},
    )
    hk_driver.add_accessory(new)
    new.run()
    await _send_chars(hk_driver, new, {"color_temp": 300})
    await _wait_for_light_coalesce(hass)

    assert new.turn_off_pending
    assert not call_turn_on


async def _setup_and_unload_bridge_entry(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    use_the_bridge: Callable[[], Coroutine[Any, Any, None]],
) -> MockConfigEntry:
    """Use the bridge of a config entry and unload the entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "mock bridge", CONF_PORT: 12345},
        options={},
    )
    entry.add_to_hass(hass)
    hk_driver.entry_id = entry.entry_id
    with (
        patch(f"{PATH_HOMEKIT}.HomeKit") as mock_homekit,
        patch(
            "homeassistant.components.network.async_get_source_ip",
            return_value="1.2.3.4",
        ),
        patch(
            "homeassistant.components.homekit.async_port_is_available",
            return_value=True,
        ),
    ):
        mock_homekit.return_value = homekit = MagicMock()
        homekit.async_start = AsyncMock()
        homekit.async_stop = AsyncMock()
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await use_the_bridge()
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    return entry


@pytest.mark.usefixtures("mock_async_zeroconf")
async def test_unloading_the_entry_drops_the_slots_with_nothing_to_carry(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """An idle slot does not stay in memory after the bridge is unloaded."""

    async def add_light() -> None:
        await _setup_light(hass, hk_driver)

    await _setup_and_unload_bridge_entry(hass, hk_driver, add_light)

    assert "light.demo" not in hass.data[DATA_LIGHT_COMMANDS]


@pytest.mark.usefixtures("mock_async_zeroconf")
async def test_unloading_keeps_an_unconfirmed_off_until_the_entry_is_removed(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A bridge reload is an unload, so the request on its way is carried over."""

    async def switch_off() -> None:
        await _switch_off_and_collect_the_accessory(hass, hk_driver)

    entry = await _setup_and_unload_bridge_entry(hass, hk_driver, switch_off)
    assert hass.data[DATA_LIGHT_COMMANDS]["light.demo"].pending_turn_off

    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert "light.demo" not in hass.data[DATA_LIGHT_COMMANDS]


async def _abandon_a_hung_turn_on(
    hass: HomeAssistant, acc: Light
) -> tuple[list[ServiceCall], list[ServiceCall], asyncio.Event]:
    """Leave a turn-on hanging and collect the turn-offs that are sent."""
    hung_call = asyncio.Event()
    next_gate = asyncio.Event()
    next_gate.set()
    landed = await _start_a_slow_curve_write(
        hass, acc, [hung_call, next_gate, next_gate, next_gate]
    )
    turned_off: list[ServiceCall] = []

    async def turn_off(call: ServiceCall) -> None:
        turned_off.append(call)

    hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)
    return landed, turned_off, hung_call


async def _submit_and_timeout(
    hass: HomeAssistant,
    acc: Light,
    writes: dict[str, int],
) -> None:
    """Queue a write and advance past the blocked service timeout."""
    await _submit_write(hass, acc, writes)
    _let_time_pass(hass, LIGHT_CALL_ABANDON_TIMEOUT)
    await asyncio.sleep(0)


async def test_replayed_turn_off_emits_one_event(
    hass: HomeAssistant, hk_driver: HomeDriver, events: list[Event]
) -> None:
    """Correct a late turn-on without reporting a second HomeKit command."""
    acc = await _setup_light(hass, hk_driver)
    _, turned_off, hung_call = await _abandon_a_hung_turn_on(hass, acc)
    await _submit_and_timeout(hass, acc, {"on": 0})
    assert len(turned_off) == 1
    assert [event.data[ATTR_SERVICE] for event in events] == ["turn_off"]

    hung_call.set()
    await hass.async_block_till_done()

    assert len(turned_off) == 2
    assert [event.data[ATTR_SERVICE] for event in events] == ["turn_off"]


async def test_bridge_brightness_report_preserves_replay(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A brightness confirmation must not cancel correction of a late curve write."""
    acc = await _setup_light(hass, hk_driver)
    landed, _, hung_call = await _abandon_a_hung_turn_on(hass, acc)
    await _submit_and_timeout(hass, acc, {"brightness": 50})
    (manual,) = landed
    hass.states.async_set(
        acc.entity_id,
        STATE_ON,
        {
            **hass.states.get(acc.entity_id).attributes,
            LightEntityStateAttribute.BRIGHTNESS: 128,
        },
        context=manual.context,
    )
    await asyncio.sleep(0)

    hung_call.set()
    await hass.async_block_till_done()

    first, delayed, replay = landed
    assert first.data[LightServiceArgument.BRIGHTNESS_PCT] == 50
    assert delayed.data[LightServiceArgument.COLOR_TEMP_KELVIN] == 3333
    assert replay.data == first.data


async def test_an_abandoned_call_with_nothing_newer_sends_nothing_again(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The hung call was the latest request, so it is left to land."""
    acc = await _setup_light(hass, hk_driver)
    landed, turned_off, hung_call = await _abandon_a_hung_turn_on(hass, acc)
    _let_time_pass(hass, LIGHT_CALL_ABANDON_TIMEOUT)
    await asyncio.sleep(0)

    hung_call.set()
    await hass.async_block_till_done()

    assert len(landed) == 1
    assert not turned_off


async def test_a_brightness_goes_out_without_the_curve_while_a_call_is_abandoned(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Only what the person asked for is sent behind the abandoned call."""
    acc = await _setup_light(hass, hk_driver)
    landed, _, hung_call = await _abandon_a_hung_turn_on(hass, acc)
    _let_time_pass(hass, LIGHT_CALL_ABANDON_TIMEOUT)
    await asyncio.sleep(0)

    await _send_chars(hk_driver, acc, {"brightness": 50})
    await _write_a_curve_point(hass, acc)

    assert landed[-1].data[LightServiceArgument.BRIGHTNESS_PCT] == 50
    assert LightServiceArgument.COLOR_TEMP_KELVIN not in landed[-1].data
    hung_call.set()
    await hass.async_block_till_done()


async def test_a_command_that_waits_stays_newer_than_the_one_sent_again(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """What waits behind a slow Off is not overridden by repeating that Off."""
    acc = await _setup_light(hass, hk_driver)
    landed, _, hung_call = await _abandon_a_hung_turn_on(hass, acc)
    off_gate = asyncio.Event()
    turned_off: list[ServiceCall] = []

    async def turn_off(call: ServiceCall) -> None:
        turned_off.append(call)
        await off_gate.wait()

    hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)
    await _submit_and_timeout(hass, acc, {"on": 0})
    await _submit_write(hass, acc, {"brightness": 70})

    hung_call.set()
    await asyncio.sleep(0)
    off_gate.set()
    await hass.async_block_till_done()

    assert len(turned_off) == 1
    assert landed[-1].data[LightServiceArgument.BRIGHTNESS_PCT] == 70


async def test_a_plain_replacement_keeps_track_of_what_it_sent_after_giving_up(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Turning the option off does not lose the request to send again."""
    old = await _setup_light(hass, hk_driver)
    _, turned_off, hung_call = await _abandon_a_hung_turn_on(hass, old)
    _let_time_pass(hass, LIGHT_CALL_ABANDON_TIMEOUT)
    await asyncio.sleep(0)
    new = await _reload_light(hass, hk_driver, old, {CONF_ADAPTIVE_LIGHTING: False})
    await _submit_write(hass, new, {"on": 0})
    assert len(turned_off) == 1

    hung_call.set()
    await hass.async_block_till_done()

    assert len(turned_off) == 2


def _report_the_light(hass: HomeAssistant, state: str) -> None:
    """Report a new state of the light, with its capabilities."""
    hass.states.async_set(
        "light.demo",
        state,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP
            ],
            LightEntityStateAttribute.BRIGHTNESS: 255,
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 4000,
        },
    )


async def _switch_off_a_light_that_keeps_reporting_on(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> tuple[Light, list[ServiceCall]]:
    """Send an Off to a light with a schedule whose state does not change."""
    acc = await _setup_light(hass, hk_driver, state=STATE_ON)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    async_mock_service(hass, LIGHT_DOMAIN, "turn_off")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    await _write_chars(hass, hk_driver, acc, {"on": 0})
    call_turn_on.clear()
    return acc, call_turn_on


async def _tick_after(hass: HomeAssistant, acc: Light, seconds: int) -> None:
    """Let the given time pass and the schedule write its next point."""
    _let_time_pass(hass, seconds)
    await asyncio.sleep(0)
    await _curve_tick(hass, acc)
    await _wait_for_light_coalesce(hass)


@pytest.mark.parametrize("seconds", [16, 59, 61, 600])
async def test_the_curve_waits_for_a_late_confirmation_of_an_off(
    hass: HomeAssistant, hk_driver: HomeDriver, seconds: int
) -> None:
    """A light that confirms after the other flags expired is not switched back on."""
    acc, call_turn_on = await _switch_off_a_light_that_keeps_reporting_on(
        hass, hk_driver
    )

    await _tick_after(hass, acc, seconds)

    assert not call_turn_on


async def test_a_colour_of_the_person_goes_out_once_an_off_is_old(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The unconfirmed Off does not swallow colours for more than 15 seconds."""
    acc, call_turn_on = await _switch_off_a_light_that_keeps_reporting_on(
        hass, hk_driver
    )

    _let_time_pass(hass, 16)
    await asyncio.sleep(0)
    await _write_chars(hass, hk_driver, acc, {"color_temp": 300})

    assert len(call_turn_on) == 1
    assert not acc.turn_off_pending
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    assert len(call_turn_on) == 2


async def test_a_turn_on_nobody_confirms_stops_counting_after_a_while(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A later colour write does not switch on a light that stayed off."""
    acc = await _setup_light(hass, hk_driver, state=STATE_OFF)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_chars(hass, hk_driver, acc, {"on": 1})
    call_turn_on.clear()

    _let_time_pass(hass, 16)
    await asyncio.sleep(0)
    await _write_chars(hass, hk_driver, acc, {"color_temp": 300})

    assert not call_turn_on


async def test_an_off_in_flight_holds_the_curve_after_the_light_reported_off(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A light that flips back on before the Off returns gets no curve point."""
    acc = await _setup_light(hass, hk_driver, state=STATE_ON)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    call_turn_on.clear()
    off_returns = asyncio.Event()

    async def turn_off(call: ServiceCall) -> None:
        await off_returns.wait()

    hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)
    await _submit_write(hass, acc, {"on": 0})
    await _switch_the_light_off_elsewhere(hass)
    _report_the_light(hass, STATE_ON)
    await asyncio.sleep(0)
    await _curve_tick(hass, acc)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)
    off_returns.set()
    await hass.async_block_till_done()

    assert not call_turn_on


async def test_a_slow_off_holds_back_colours_from_the_end_of_its_call(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """An Off that takes longer than its guard is not undone by a colour."""
    acc = await _setup_light(hass, hk_driver, state=STATE_ON)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    off_returns = asyncio.Event()

    async def turn_off(call: ServiceCall) -> None:
        await off_returns.wait()

    hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)
    await _submit_write(hass, acc, {"on": 0})
    _let_time_pass(hass, POWER_CONFIRM_TIMEOUT + 1)
    await asyncio.sleep(0)
    off_returns.set()
    await hass.async_block_till_done()

    await _write_chars(hass, hk_driver, acc, {"color_temp": 300})
    assert not call_turn_on

    _let_time_pass(hass, POWER_CONFIRM_TIMEOUT + 1)
    await asyncio.sleep(0)
    await _write_chars(hass, hk_driver, acc, {"color_temp": 310})
    assert len(call_turn_on) == 1


async def test_a_slow_off_the_light_confirmed_holds_nothing_back(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The end of the call does not bring back a guard that is no longer needed."""
    acc = await _setup_light(hass, hk_driver, state=STATE_ON)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    off_returns = asyncio.Event()

    async def turn_off(call: ServiceCall) -> None:
        await off_returns.wait()

    hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)
    await _submit_write(hass, acc, {"on": 0})
    _let_time_pass(hass, POWER_CONFIRM_TIMEOUT + 1)
    await asyncio.sleep(0)
    _report_the_light(hass, STATE_OFF)
    await asyncio.sleep(0)
    off_returns.set()
    await hass.async_block_till_done()

    _report_the_light(hass, STATE_ON)
    await asyncio.sleep(0)
    await _write_chars(hass, hk_driver, acc, {"color_temp": 300})

    assert len(call_turn_on) == 1


async def test_an_update_of_a_light_that_stays_off_does_not_confirm_an_off(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The On sent before the Off may still be reported."""
    acc = await _setup_light(hass, hk_driver, state=STATE_OFF)
    on_returns = asyncio.Event()
    landed = await _start_a_held_turn_on(hass, hk_driver, acc, on_returns)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_off")
    await _submit_write(hass, acc, {"on": 0})

    state = hass.states.get("light.demo")
    assert state is not None
    hass.states.async_set(
        "light.demo", STATE_OFF, {**state.attributes, ATTR_FRIENDLY_NAME: "Renamed"}
    )
    await asyncio.sleep(0)
    on_returns.set()
    await hass.async_block_till_done()
    _report_the_light(hass, STATE_ON)
    await asyncio.sleep(0)
    await _write_a_curve_point(hass, acc)

    assert len(landed) == 1


async def test_a_repeated_off_holds_the_curve_back_again(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The light confirmed the first Off, then the late turn-on was reported."""
    acc = await _setup_light(hass, hk_driver, state=STATE_ON)
    landed, turned_off, hung_call = await _abandon_a_hung_turn_on(hass, acc)
    await _submit_and_timeout(hass, acc, {"on": 0})
    _report_the_light(hass, STATE_OFF)
    await asyncio.sleep(0)
    assert not acc.turn_off_pending

    hung_call.set()
    await hass.async_block_till_done()
    assert len(turned_off) == 2
    _report_the_light(hass, STATE_ON)
    await asyncio.sleep(0)
    await _write_a_curve_point(hass, acc)
    assert len(landed) == 1

    _report_the_light(hass, STATE_OFF)
    await asyncio.sleep(0)
    assert not acc.turn_off_pending


async def test_an_on_waiting_behind_a_late_call_is_not_held_back_by_an_old_off(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Only the Off that is really repeated gets its guards back."""
    acc = await _setup_light(hass, hk_driver, state=STATE_ON)
    _, _, hung_call = await _abandon_a_hung_turn_on(hass, acc)
    off_gate = asyncio.Event()

    async def turn_off(call: ServiceCall) -> None:
        await off_gate.wait()

    hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)
    await _submit_and_timeout(hass, acc, {"on": 0})
    await _submit_write(hass, acc, {"on": 1})

    hung_call.set()
    await asyncio.sleep(0)
    off_gate.set()
    await hass.async_block_till_done()

    assert not acc.turn_off_pending
    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _switch_the_light_off_elsewhere(hass)
    await _write_chars(hass, hk_driver, acc, {"color_temp": 300})
    assert len(calls) == 1


async def _start_a_held_turn_on(
    hass: HomeAssistant, hk_driver: HomeDriver, acc: Light, returns: asyncio.Event
) -> list[ServiceCall]:
    """Switch the light on with a call that returns when told to."""
    started: list[ServiceCall] = []

    async def turn_on(call: ServiceCall) -> None:
        started.append(call)
        await returns.wait()

    hass.services.async_register(LIGHT_DOMAIN, "turn_on", turn_on)
    await _submit_write(hass, acc, {"on": 1})
    return started


async def test_repeating_on_keeps_a_turn_on_that_is_not_confirmed(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A second tap does not forget that the light is on its way back on."""
    acc = await _setup_light(hass, hk_driver, state=STATE_ON)
    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    async_mock_service(hass, LIGHT_DOMAIN, "turn_off")
    await _write_chars(hass, hk_driver, acc, {"on": 0})
    await _write_chars(hass, hk_driver, acc, {"on": 1})

    await _write_chars(hass, hk_driver, acc, {"on": 1})

    calls.clear()
    await _switch_the_light_off_elsewhere(hass)
    await _write_chars(hass, hk_driver, acc, {"color_temp": 300})
    assert len(calls) == 1


async def test_an_on_that_replaces_an_unsent_off_leaves_nothing_pending(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The light never left on, so there is no turn-on to wait for."""
    acc = await _setup_light(hass, hk_driver, state=STATE_ON)
    held = asyncio.Event()
    await _start_a_slow_curve_write(hass, acc, [held, held])
    await _submit_write(hass, acc, {"on": 0})

    await _submit_write(hass, acc, {"on": 1})

    held.set()
    await hass.async_block_till_done()
    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _switch_the_light_off_elsewhere(hass)
    await _write_chars(hass, hk_driver, acc, {"color_temp": 300})
    assert not calls


@pytest.mark.parametrize("reported", [STATE_OFF, STATE_UNKNOWN])
async def test_an_off_behind_a_slow_on_holds_back_later_colours(
    hass: HomeAssistant, hk_driver: HomeDriver, reported: str
) -> None:
    """The late on report of the older On does not let a colour switch it on."""
    acc = await _setup_light(hass, hk_driver, state=STATE_OFF)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    async_mock_service(hass, LIGHT_DOMAIN, "turn_off")
    await _write_chars(hass, hk_driver, acc, {"on": 1})
    _report_the_light(hass, reported)
    await _write_chars(hass, hk_driver, acc, {"on": 0})
    call_turn_on.clear()

    _report_the_light(hass, STATE_ON)
    await asyncio.sleep(0)
    await _write_chars(hass, hk_driver, acc, {"color_temp": 300})

    assert not call_turn_on


async def test_a_replacement_that_starts_off_does_not_stay_blocked_by_an_old_off(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A light switched on by hand later follows the curve again."""
    old, call_turn_on = await _switch_off_a_light_that_keeps_reporting_on(
        hass, hk_driver
    )
    old.async_stop()
    _report_the_light(hass, STATE_OFF)
    new = await _reload_light(hass, hk_driver, old)
    _let_time_pass(hass, 61)
    await asyncio.sleep(0)

    _report_the_light(hass, STATE_ON)
    await asyncio.sleep(0)
    await _curve_tick(hass, new)
    await _wait_for_light_coalesce(hass)

    assert call_turn_on


async def _queue_an_on_behind_a_slow_off(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> tuple[Light, list[ServiceCall], asyncio.Event]:
    """Ask for On while an Off is in flight, then let its first 16 s pass."""
    acc = await _setup_light(hass, hk_driver, state=STATE_ON)
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    off_returns = asyncio.Event()

    async def turn_off(call: ServiceCall) -> None:
        await off_returns.wait()

    hass.services.async_register(LIGHT_DOMAIN, "turn_off", turn_off)
    await _submit_write(hass, acc, {"on": 0})
    _report_the_light(hass, STATE_OFF)
    await asyncio.sleep(0)
    await _submit_write(hass, acc, {"on": 1})
    _let_time_pass(hass, 16)
    await asyncio.sleep(0)
    return acc, call_turn_on, off_returns


async def test_an_on_waiting_behind_a_slow_off_keeps_a_later_colour(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A colour written long after an On that waits for its turn is kept."""
    acc, call_turn_on, off_returns = await _queue_an_on_behind_a_slow_off(
        hass, hk_driver
    )

    await _submit_write(hass, acc, {"color_temp": 300})
    off_returns.set()
    await hass.async_block_till_done()

    assert call_turn_on[-1].data[
        LightServiceArgument.COLOR_TEMP_KELVIN
    ] == color_temperature_mired_to_kelvin(300)


async def test_an_on_sent_late_stays_pending_after_its_call_returns(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The wait for the confirmation counts from the end of the queued On."""
    acc, call_turn_on, off_returns = await _queue_an_on_behind_a_slow_off(
        hass, hk_driver
    )
    off_returns.set()
    await hass.async_block_till_done()
    _let_time_pass(hass, 10)
    await asyncio.sleep(0)

    await _write_chars(hass, hk_driver, acc, {"color_temp": 300})

    assert call_turn_on[-1].data[
        LightServiceArgument.COLOR_TEMP_KELVIN
    ] == color_temperature_mired_to_kelvin(300)


async def _hang_every_turn_on(
    hass: HomeAssistant, acc: Light
) -> tuple[list[ServiceCall], asyncio.Event]:
    """Send a curve point to a service that holds every call until released."""
    started: list[ServiceCall] = []
    release = asyncio.Event()

    async def turn_on(call: ServiceCall) -> None:
        started.append(call)
        await release.wait()

    hass.services.async_register(LIGHT_DOMAIN, "turn_on", turn_on)
    acc.async_set_adaptive_color_temperature(300)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)
    return started, release


async def _write_a_curve_point(
    hass: HomeAssistant, acc: Light, mireds: int = 400
) -> None:
    """Let the curve write one point and the batch go out."""
    acc.async_set_adaptive_color_temperature(mireds)
    _fire_light_coalesce(hass)
    await asyncio.sleep(0)


async def test_curve_points_do_not_pile_up_behind_an_abandoned_call(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A light that never answers gets no new call for each point of the curve."""
    acc = await _setup_light(hass, hk_driver)
    started, release = await _hang_every_turn_on(hass, acc)
    _let_time_pass(hass, LIGHT_CALL_ABANDON_TIMEOUT)
    await asyncio.sleep(0)

    for mireds in (310, 320, 330):
        await _write_a_curve_point(hass, acc, mireds)
        _let_time_pass(hass, LIGHT_CALL_ABANDON_TIMEOUT)
        await asyncio.sleep(0)

    assert len(started) == 1
    release.set()
    await hass.async_block_till_done()


async def test_a_curve_point_waiting_when_the_call_is_given_up_on_is_not_sent(
    hass: HomeAssistant, hk_driver: HomeDriver, freezer: FrozenDateTimeFactory
) -> None:
    """The point that waited does not become a second call that hangs."""
    acc = await _setup_light(hass, hk_driver)
    started, release = await _hang_every_turn_on(hass, acc)
    freezer.tick(LIGHT_CALL_ABANDON_TIMEOUT - 5)
    async_fire_time_changed(hass)
    await asyncio.sleep(0)
    await _write_a_curve_point(hass, acc)

    # The call is given up on before the point is old enough to expire.
    freezer.tick(6)
    async_fire_time_changed(hass)
    await asyncio.sleep(0)

    assert len(started) == 1
    release.set()
    await hass.async_block_till_done()


async def test_the_curve_is_written_again_once_the_abandoned_call_returns(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Points are only held back while the old call is outstanding."""
    acc = await _setup_light(hass, hk_driver)
    started, release = await _hang_every_turn_on(hass, acc)
    _let_time_pass(hass, LIGHT_CALL_ABANDON_TIMEOUT)
    await asyncio.sleep(0)
    release.set()
    await hass.async_block_till_done()

    await _write_a_curve_point(hass, acc)

    assert len(started) == 2


@pytest.mark.parametrize(
    "config",
    [
        pytest.param({CONF_ADAPTIVE_LIGHTING: True}, id="adaptive"),
        pytest.param({}, id="plain"),
    ],
)
async def test_a_colour_written_on_a_bridge_stops_the_curve_of_the_other(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    run_driver: HomeDriver,
    config: dict[str, Any],
) -> None:
    """The next point of the curve would replace the colour that was chosen."""
    first = await _setup_light(hass, hk_driver)
    second = await _add_to_a_bridge(hass, run_driver, config)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, first, TRANSITION_CONTROL_WRITE)
    assert await _read_control(first)

    await _write_chars(hass, run_driver, second, {"color_temp": 300})

    assert await _read_control(first) == ""


async def test_the_curve_of_a_bridge_does_not_stop_that_of_the_other(
    hass: HomeAssistant, hk_driver: HomeDriver, run_driver: HomeDriver
) -> None:
    """Only a person's colour ends adaptive lighting."""
    first = await _setup_light(hass, hk_driver)
    second = await _add_to_a_bridge(hass, run_driver, {CONF_ADAPTIVE_LIGHTING: True})
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, first, TRANSITION_CONTROL_WRITE)

    await _write_control(hass, second, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)

    assert await _read_control(first)
    assert await _read_control(second)


@pytest.mark.parametrize(
    ("writes", "brightness_pct"),
    [
        pytest.param([{"brightness": 40}], 40, id="dimmed by a person"),
        pytest.param([], 50, id="curve alone"),
    ],
)
async def test_an_rgbww_light_gets_its_brightness_apart_from_the_curve(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    writes: list[dict[str, int]],
    brightness_pct: int,
) -> None:
    """A light that dims apart from its channels would miss it, or dim twice."""
    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.RGBWW],
            LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN: 2000,
            LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN: 6500,
            LightEntityStateAttribute.COLOR_MODE: ColorMode.RGBWW,
            LightEntityStateAttribute.RGBWW_COLOR: (0, 0, 0, 255, 255),
            LightEntityStateAttribute.BRIGHTNESS: 128,
        },
    )
    acc = await _add_to_a_bridge(hass, hk_driver, {CONF_ADAPTIVE_LIGHTING: True})
    call_turn_on = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")

    acc.async_set_adaptive_color_temperature(250)
    for chars in writes:
        await _send_chars(hk_driver, acc, chars)
    await _wait_for_light_coalesce(hass)

    assert len(call_turn_on) == 1
    assert call_turn_on[0].data == {
        "entity_id": "light.demo",
        LightServiceArgument.RGBWW_COLOR: color_temperature_to_rgbww(
            4000, 255, 2000, 6500
        ),
        LightServiceArgument.BRIGHTNESS_PCT: brightness_pct,
    }


def _fail_every_turn_on(hass: HomeAssistant) -> asyncio.Event:
    """Let light.turn_on fail once the returned event is set."""
    fails = asyncio.Event()

    async def turn_on(call: ServiceCall) -> None:
        await fails.wait()
        raise HomeAssistantError("The bulb is unreachable")

    hass.services.async_register(LIGHT_DOMAIN, "turn_on", turn_on)
    return fails


async def _add_a_light_that_reports_no_temperature(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> Light:
    """Add an RGBWW light, whose tile shows 250 mireds after a curve point."""
    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.RGBWW],
            LightEntityStateAttribute.COLOR_MODE: ColorMode.RGBWW,
            LightEntityStateAttribute.BRIGHTNESS: 128,
        },
    )
    acc = await _add_to_a_bridge(hass, hk_driver, {CONF_ADAPTIVE_LIGHTING: True})
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_a_curve_point(hass, acc, 250)
    await hass.async_block_till_done()
    assert acc.char_color_temp.value == 250
    return acc


async def test_the_tile_gets_its_temperature_back_when_the_point_fails(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """HomeKit does not report a temperature the light never took."""
    acc = await _add_a_light_that_reports_no_temperature(hass, hk_driver)
    _fail_every_turn_on(hass).set()

    await _write_a_curve_point(hass, acc, 400)
    await hass.async_block_till_done()

    assert acc.char_color_temp.value == 250


async def test_a_point_that_fails_leaves_a_newer_temperature_on_the_tile(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The person chose another one while the point was on its way."""
    acc = await _add_a_light_that_reports_no_temperature(hass, hk_driver)
    fails = _fail_every_turn_on(hass)
    await _write_a_curve_point(hass, acc, 400)

    await _send_chars(hk_driver, acc, {"color_temp": 300})
    fails.set()
    await hass.async_block_till_done()

    assert acc.char_color_temp.value == 300


async def test_a_point_that_fails_leaves_the_temperature_the_light_reports(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The light took the point although the call failed."""
    acc = await _setup_light(hass, hk_driver)
    fails = _fail_every_turn_on(hass)
    await _write_a_curve_point(hass, acc, 400)

    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
                ColorMode.COLOR_TEMP
            ],
            LightEntityStateAttribute.BRIGHTNESS: 255,
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: 2500,
        },
    )
    fails.set()
    await hass.async_block_till_done()

    assert acc.char_color_temp.value == 400


async def test_the_tile_keeps_its_temperature_when_the_point_is_not_sent(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """The Home app is only shown a temperature that goes to the light."""
    acc = await _setup_light(hass, hk_driver)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_off")
    await _write_chars(hass, hk_driver, acc, {"on": 0})
    shown = acc.char_color_temp.value

    await _write_a_curve_point(hass, acc)

    assert acc.char_color_temp.value == shown


async def test_the_tile_keeps_its_temperature_when_a_waiting_point_is_dropped(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A point that waits behind a call is shown only if it is sent."""
    acc = await _setup_light(hass, hk_driver)
    _, release = await _hang_every_turn_on(hass, acc)
    shown = acc.char_color_temp.value
    await _write_a_curve_point(hass, acc)

    hass.states.async_set("light.demo", STATE_OFF)
    release.set()
    await hass.async_block_till_done()

    assert acc.char_color_temp.value == shown


async def test_scene_colour_before_on(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """HomeKit may write a scene's colour and power in separate batches."""
    acc = await _setup_light(hass, hk_driver, state=STATE_OFF)
    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_chars(hass, hk_driver, acc, {"color_temp": 400})
    assert not calls
    await _write_chars(hass, hk_driver, acc, {"on": 1})
    assert len(calls) == 1
    assert calls[0].data[LightServiceArgument.COLOR_TEMP_KELVIN] == 2500


async def test_external_off_supersedes_replay(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """An external Off supersedes a brightness correction."""
    acc = await _setup_light(hass, hk_driver)
    landed, _, hung_call = await _abandon_a_hung_turn_on(hass, acc)
    await _submit_and_timeout(hass, acc, {"brightness": 50})
    await _switch_the_light_off_elsewhere(hass)
    hung_call.set()
    await hass.async_block_till_done()
    manual, delayed = landed
    assert manual.data[LightServiceArgument.BRIGHTNESS_PCT] == 50
    assert delayed.data[LightServiceArgument.COLOR_TEMP_KELVIN] == 3333


@pytest.mark.parametrize("members_attribute", [ATTR_ENTITY_ID, ATTR_GROUP_ENTITIES])
async def test_group_off_waits_for_member_and_blocks_curve(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    run_driver: HomeDriver,
    members_attribute: str,
) -> None:
    """A late curve cannot undo a group Off before its member confirms."""
    acc = await _setup_light(hass, hk_driver)
    hass.states.async_set(
        "light.group",
        STATE_ON,
        {**hass.states.get("light.demo").attributes, members_attribute: ["light.demo"]},
    )
    group = Light(hass, run_driver, "Group", "light.group", 1, {})
    run_driver.add_accessory(group)
    gate = asyncio.Event()
    landed = await _start_a_slow_curve_write(hass, acc, [gate, gate])
    off = async_mock_service(hass, LIGHT_DOMAIN, "turn_off")
    await _submit_write(hass, group, {"on": 0})
    assert not off
    gate.set()
    await hass.async_block_till_done()
    assert len(off) == 1
    assert acc.turn_off_pending
    await _write_a_curve_point(hass, acc)
    assert len(landed) == 1
    _report_the_light(hass, STATE_OFF)
    await asyncio.sleep(0)
    assert not acc.turn_off_pending


def _add_group(hass: HomeAssistant, driver: HomeDriver) -> Light:
    """Expose a group with one bridged and one unbridged member."""
    hass.states.async_set(
        "light.group",
        STATE_ON,
        {
            **hass.states.get("light.demo").attributes,
            ATTR_ENTITY_ID: ["light.demo", "light.hidden"],
        },
    )
    group = Light(hass, driver, "Group", "light.group", 1, {})
    driver.add_accessory(group)
    return group


@pytest.mark.parametrize(
    ("order", "held", "expected"),
    [
        pytest.param(
            ("member", "group"),
            {10},
            [
                ("light.demo", 40),
                ("light.group", 60),
                ("light.group", 10),
                ("light.group", 60),
            ],
            id="group-last",
        ),
        pytest.param(
            ("group", "member"),
            {10},
            [
                ("light.group", 60),
                ("light.demo", 40),
                ("light.group", 10),
                ("light.group", 60),
                ("light.demo", 40),
            ],
            id="member-last",
        ),
        pytest.param(
            ("group", "member"),
            {10, 40},
            [
                ("light.group", 60),
                ("light.group", 10),
                ("light.demo", 40),
                ("light.group", 60),
                ("light.demo", 40),
            ],
            id="member-still-running",
        ),
    ],
)
async def test_group_replay_preserves_write_order(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    run_driver: HomeDriver,
    order: tuple[str, str],
    held: set[int],
    expected: list[tuple[str, int]],
) -> None:
    """Correct every member of a group, preserving any subsequent overrides."""
    acc = await _setup_light(hass, hk_driver)
    group = _add_group(hass, run_driver)
    gates = {level: asyncio.Event() for level in held}
    landed: list[ServiceCall] = []

    async def turn_on(call: ServiceCall) -> None:
        if gate := gates.get(call.data[LightServiceArgument.BRIGHTNESS_PCT]):
            await gate.wait()
        landed.append(call)

    hass.services.async_register(LIGHT_DOMAIN, "turn_on", turn_on)
    await _submit_write(hass, group, {"brightness": 10})
    _let_time_pass(hass, LIGHT_CALL_ABANDON_TIMEOUT)
    await asyncio.sleep(0)
    writes = {"member": (acc, 40), "group": (group, 60)}
    for name in order:
        target, level = writes[name]
        await _submit_write(hass, target, {"brightness": level})
        await asyncio.sleep(0)
    for level in sorted(held):
        gates[level].set()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    await hass.async_block_till_done()
    assert [
        (call.data[ATTR_ENTITY_ID], call.data[LightServiceArgument.BRIGHTNESS_PCT])
        for call in landed
    ] == expected


async def test_group_preserves_intervening_member_brightness(
    hass: HomeAssistant, hk_driver: HomeDriver, run_driver: HomeDriver
) -> None:
    """A later group colour must not overwrite an intervening member brightness."""
    acc = await _setup_light(hass, hk_driver)
    group = _add_group(hass, run_driver)
    calls, release = await _hang_every_turn_on(hass, acc)
    await _submit_write(hass, group, {"brightness": 20})
    await _submit_write(hass, acc, {"brightness": 40})
    await _submit_write(hass, group, {"color_temp": 400})
    release.set()
    await hass.async_block_till_done()
    _, batch, override = calls
    assert batch.data[ATTR_ENTITY_ID] == "light.group"
    assert batch.data[LightServiceArgument.COLOR_TEMP_KELVIN] == 2500
    assert batch.data[LightServiceArgument.BRIGHTNESS_PCT] == 20
    assert override.data[ATTR_ENTITY_ID] == acc.entity_id
    assert override.data[LightServiceArgument.BRIGHTNESS_PCT] == 40


async def test_cancel_group_off_releases_member(
    hass: HomeAssistant, hk_driver: HomeDriver, run_driver: HomeDriver
) -> None:
    """A removed group's unsent Off must not block subsequent schedule writes."""
    acc = await _setup_light(hass, hk_driver)
    group = _add_group(hass, run_driver)
    calls, release = await _hang_every_turn_on(hass, acc)
    off = async_mock_service(hass, LIGHT_DOMAIN, "turn_off")
    await _submit_write(hass, group, {"on": 0})
    group.async_stop()
    release.set()
    await hass.async_block_till_done()
    _let_time_pass(hass, UNLOADED_QUEUE_LIFETIME)
    await hass.async_block_till_done()
    await _write_a_curve_point(hass, acc)
    await hass.async_block_till_done()
    assert not off
    assert [call.data[LightServiceArgument.COLOR_TEMP_KELVIN] for call in calls] == [
        3333,
        2500,
    ]


async def test_external_colour_stops_schedule_but_bridge_report_does_not(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Only a new manual selection should cancel the schedule."""
    acc = await _setup_light(hass, hk_driver)
    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    attrs = dict(hass.states.get("light.demo").attributes)
    attrs[LightEntityStateAttribute.COLOR_TEMP_KELVIN] = calls[0].data[
        LightServiceArgument.COLOR_TEMP_KELVIN
    ]
    hass.states.async_set("light.demo", STATE_ON, attrs, context=calls[0].context)
    await hass.async_block_till_done()
    assert _active_transitions(acc) == 1
    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {**attrs, LightEntityStateAttribute.COLOR_TEMP_KELVIN: 3200},
    )
    await hass.async_block_till_done()
    assert _active_transitions(acc) == 0


@pytest.mark.parametrize(
    ("writes", "active"),
    [
        pytest.param({"color_temp": 350}, 0, id="manual-colour"),
        pytest.param({"brightness": 60}, 1, id="brightness"),
    ],
)
async def test_member_schedule_after_group_write(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    run_driver: HomeDriver,
    writes: dict[str, int],
    active: int,
) -> None:
    """Group colour writes have the same effect as direct writes."""
    acc = await _setup_light(hass, hk_driver)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    hass.states.async_set(
        "light.group",
        STATE_ON,
        {**hass.states.get("light.demo").attributes, ATTR_ENTITY_ID: ["light.demo"]},
    )
    group = Light(hass, run_driver, "Group", "light.group", 1, {})
    run_driver.add_accessory(group)
    await _write_chars(hass, run_driver, group, writes)
    assert _active_transitions(acc) == active


async def test_external_on_discards_deferred_colour(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A later brightness adjustment must not restore a previous scene."""
    acc = await _setup_light(hass, hk_driver, state=STATE_OFF)
    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_chars(hass, hk_driver, acc, {"color_temp": 400})
    _report_the_light(hass, STATE_ON)
    await hass.async_block_till_done()
    await _write_chars(hass, hk_driver, acc, {"brightness": 50})
    assert len(calls) == 1
    assert LightServiceArgument.COLOR_TEMP_KELVIN not in calls[0].data


async def test_plain_bridge_respects_abandoned_call_limit(
    hass: HomeAssistant, hk_driver: HomeDriver, run_driver: HomeDriver
) -> None:
    """A second bridge cannot bypass the shared limit."""
    acc = await _setup_light(hass, hk_driver)
    other = await _add_to_a_bridge(hass, run_driver, {})
    started, release = await _hang_every_turn_on(hass, acc)
    for level in range(MAX_ABANDONED_CALLS - 1):
        await _submit_and_timeout(hass, acc, {"brightness": 40 + level})
    _let_time_pass(hass, LIGHT_CALL_ABANDON_TIMEOUT)
    await asyncio.sleep(0)
    await _submit_write(hass, other, {"brightness": 80})
    outstanding = len(started)
    _let_time_pass(hass, CURVE_RETRY_DELAY)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    recovered = len(started)
    release.set()
    await hass.async_block_till_done()
    assert outstanding == MAX_ABANDONED_CALLS
    assert recovered == MAX_ABANDONED_CALLS + 1
    assert started[-1].data[LightServiceArgument.BRIGHTNESS_PCT] == 80


async def test_late_report_matches_earlier_curve_point(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """An earlier target reported with its original context keeps the schedule active."""
    acc = await _setup_light(hass, hk_driver)
    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    await _report_dimming(hass, acc)
    await _wait_for_light_coalesce(hass)
    first, second = calls
    temperature = first.data[LightServiceArgument.COLOR_TEMP_KELVIN]
    assert temperature != second.data[LightServiceArgument.COLOR_TEMP_KELVIN]

    hass.states.async_set(
        acc.entity_id,
        STATE_ON,
        {
            **hass.states.get(acc.entity_id).attributes,
            LightEntityStateAttribute.COLOR_TEMP_KELVIN: temperature,
        },
        context=first.context,
    )
    await hass.async_block_till_done()
    assert _active_transitions(acc) == 1


async def test_delayed_curve_report_and_reused_context(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A delayed rounded echo is harmless, a physical change is not."""
    acc = await _setup_light(hass, hk_driver)
    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    attrs = dict(hass.states.get("light.demo").attributes)
    reported = calls[0].data[LightServiceArgument.COLOR_TEMP_KELVIN] + 1
    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {**attrs, LightEntityStateAttribute.COLOR_TEMP_KELVIN: reported},
    )
    await hass.async_block_till_done()
    assert _active_transitions(acc) == 1
    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {**attrs, LightEntityStateAttribute.COLOR_TEMP_KELVIN: reported + 300},
        context=calls[0].context,
    )
    await hass.async_block_till_done()
    assert _active_transitions(acc) == 0


@pytest.mark.parametrize(
    ("params", "active"),
    [
        pytest.param(
            {LightServiceArgument.COLOR_TEMP_KELVIN: 3000}, 0, id="explicit-colour"
        ),
        pytest.param({LightServiceArgument.BRIGHTNESS: 90}, 1, id="brightness"),
    ],
)
async def test_external_turn_on_intent(
    hass: HomeAssistant, hk_driver: HomeDriver, params: dict[str, int], active: int
) -> None:
    """Only an explicit colour request overrides the schedule on power-up."""
    acc = await _setup_light(hass, hk_driver, state=STATE_OFF)
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await hass.services.async_call(
        LIGHT_DOMAIN, "turn_on", {ATTR_ENTITY_ID: "light.demo", **params}, blocking=True
    )
    attrs = dict(hass.states.get("light.demo").attributes)
    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {**attrs, LightEntityStateAttribute.COLOR_TEMP_KELVIN: 3000},
        context=calls[0].context,
    )
    await hass.async_block_till_done()
    await _wait_for_light_coalesce(hass)
    assert _active_transitions(acc) == active
    assert len(calls) == 1 + active


@pytest.mark.parametrize(
    ("white_channels", "active", "writes"),
    [
        pytest.param((50, 101), 1, 2, id="dimming-with-rounding"),
        pytest.param((100, 50), 0, 1, id="colour-change"),
        pytest.param((0, 0), 0, 1, id="white-channels-off"),
    ],
)
async def test_rgbww_white_balance(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    white_channels: tuple[int, int],
    active: int,
    writes: int,
) -> None:
    """Only a change in white balance should stop the schedule."""
    attrs = {
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [ColorMode.RGBWW],
        LightEntityStateAttribute.COLOR_MODE: ColorMode.RGBWW,
        LightEntityStateAttribute.RGBWW_COLOR: (0, 0, 0, 100, 200),
        LightEntityStateAttribute.BRIGHTNESS: 255,
    }
    hass.states.async_set("light.demo", STATE_ON, attrs)
    acc = await _add_to_a_bridge(hass, hk_driver, {CONF_ADAPTIVE_LIGHTING: True})
    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    hass.states.async_set(
        "light.demo",
        STATE_ON,
        {
            **attrs,
            LightEntityStateAttribute.RGBWW_COLOR: (0, 0, 0, *white_channels),
            LightEntityStateAttribute.BRIGHTNESS: 128,
        },
    )
    await hass.async_block_till_done()
    await _wait_for_light_coalesce(hass)
    assert _active_transitions(acc) == active
    assert len(calls) == writes


async def test_reset_waits_for_replacement_sender(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A command released in the reset gap uses the replacement's range."""
    acc = await _setup_light(hass, hk_driver)
    gate = asyncio.Event()
    calls = await _start_a_slow_curve_write(hass, acc, [gate, gate])
    await _submit_write(hass, acc, {"color_temp": 450})
    acc.async_stop()
    gate.set()
    await hass.async_block_till_done()
    assert len(calls) == 1
    await _reload_light(
        hass,
        hk_driver,
        acc,
        {CONF_ADAPTIVE_LIGHTING: True, CONF_MIN_COLOR_TEMP_KELVIN: 3000},
    )
    await hass.async_block_till_done()
    assert calls[-1].data[LightServiceArgument.COLOR_TEMP_KELVIN] == 3003


@pytest.mark.parametrize(
    ("service", "state", "params", "active"),
    [
        pytest.param(
            "turn_on", STATE_ON, {"color_temp_kelvin": 4000}, 0, id="unchanged"
        ),
        pytest.param("turn_on", STATE_ON, {"white": True}, 0, id="white"),
        pytest.param(
            "toggle", STATE_OFF, {"color_temp_kelvin": 3000}, 0, id="toggle-on"
        ),
        pytest.param(
            "toggle", STATE_ON, {"color_temp_kelvin": 3000}, 1, id="toggle-off"
        ),
        pytest.param(
            "turn_on",
            STATE_OFF,
            {"entity_id": "all", "color_temp_kelvin": 3000},
            0,
            id="all",
        ),
        pytest.param(
            "turn_on",
            STATE_OFF,
            {
                "entity_id": "all",
                "exclude": {"entity_id": "light.demo"},
                "color_temp_kelvin": 3000,
            },
            1,
            id="excluded",
        ),
    ],
)
async def test_manual_colour_request_without_report(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    service: str,
    state: str,
    params: dict[str, Any],
    active: int,
) -> None:
    """Explicit colour selection can leave the reported state unchanged."""
    acc = await _setup_light(hass, hk_driver, state=state)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    async_mock_service(hass, LIGHT_DOMAIN, "toggle")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    await hass.services.async_call(
        LIGHT_DOMAIN, service, {ATTR_ENTITY_ID: acc.entity_id, **params}, blocking=True
    )
    await hass.async_block_till_done()
    assert _active_transitions(acc) == active


@pytest.mark.parametrize(
    ("mode", "key", "convert"),
    [
        pytest.param(
            ColorMode.HS,
            LightEntityStateAttribute.HS_COLOR,
            color_util.color_RGB_to_hs,
            id="hs",
        ),
        pytest.param(
            ColorMode.XY,
            LightEntityStateAttribute.XY_COLOR,
            color_util.color_RGB_to_xy,
            id="xy",
        ),
    ],
)
async def test_native_warm_colour_report(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    mode: ColorMode,
    key: str,
    convert: Callable[..., tuple[float, float]],
) -> None:
    """A bulb may report a warm RGB request in its native colour space."""
    attrs = {
        LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES: [
            ColorMode.COLOR_TEMP,
            mode,
        ],
        LightEntityStateAttribute.BRIGHTNESS: 128,
        LightEntityStateAttribute.COLOR_TEMP_KELVIN: 4000,
    }
    hass.states.async_set("light.demo", STATE_ON, attrs)
    acc = await _add_to_a_bridge(
        hass,
        hk_driver,
        {
            CONF_ADAPTIVE_LIGHTING: True,
            CONF_RGB_BELOW_KELVIN: 6500,
            CONF_WARM_RGB_COLOR: (255, 124, 7),
        },
    )
    calls = async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    await _wait_for_light_coalesce(hass)
    rgb = calls[-1].data[LightServiceArgument.RGB_COLOR]
    hass.states.async_set(
        acc.entity_id,
        STATE_ON,
        {**attrs, LightEntityStateAttribute.COLOR_MODE: mode, key: convert(*rgb)},
        context=calls[-1].context,
    )
    await hass.async_block_till_done()
    assert _active_transitions(acc) == 1


async def test_reset_without_replacement_expires_writes(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """A later re-add must not replay commands from a failed reset."""
    acc = await _setup_light(hass, hk_driver)
    started, release = await _hang_every_turn_on(hass, acc)
    await _send_chars(hk_driver, acc, {"brightness": 60})
    acc.async_stop()
    release.set()
    await hass.async_block_till_done()
    _let_time_pass(hass, UNLOADED_QUEUE_LIFETIME)
    await hass.async_block_till_done()
    await _reload_light(hass, hk_driver, acc)
    await hass.async_block_till_done()
    assert len(started) == 1


async def test_area_colour_selection(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Resolve indirect colour targets and honour exclusions."""
    area = area_registry.async_create("Living room")
    light = entity_registry.async_get_or_create(
        LIGHT_DOMAIN, "test", "demo", suggested_object_id="demo"
    )
    entity_registry.async_update_entity(light.entity_id, area_id=area.id)
    acc = await _setup_light(hass, hk_driver, state=STATE_OFF)
    async_mock_service(hass, LIGHT_DOMAIN, "turn_on")
    await _write_control(hass, acc, TRANSITION_CONTROL_WRITE)
    params = {"area_id": area.id, LightServiceArgument.COLOR_TEMP_KELVIN: 3000}
    await hass.services.async_call(
        LIGHT_DOMAIN,
        "turn_on",
        {**params, "exclude": {ATTR_ENTITY_ID: acc.entity_id}},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert _active_transitions(acc) == 1
    await hass.services.async_call(LIGHT_DOMAIN, "turn_on", params, blocking=True)
    await hass.async_block_till_done()
    assert _active_transitions(acc) == 0


async def test_delayed_group_on_allows_follow_up_colour(
    hass: HomeAssistant, hk_driver: HomeDriver, run_driver: HomeDriver
) -> None:
    """A group On can wait longer than a member's power confirmation window."""
    acc = await _setup_light(hass, hk_driver, state=STATE_OFF)
    group = _add_group(hass, run_driver)
    gate = asyncio.Event()
    calls: list[ServiceCall] = []

    async def turn_on(call: ServiceCall) -> None:
        calls.append(call)
        await gate.wait()

    hass.services.async_register(LIGHT_DOMAIN, "turn_on", turn_on)
    await _submit_write(hass, acc, {"brightness": 10})
    await _submit_write(hass, group, {"on": 1})
    _let_time_pass(hass, CURVE_HOLD_AFTER_OFF + 1)
    await asyncio.sleep(0)
    await _submit_write(hass, acc, {"color_temp": 400})
    gate.set()
    await hass.async_block_till_done()
    assert calls[1].data[ATTR_ENTITY_ID] == "light.group"
    assert calls[-1].data[ATTR_ENTITY_ID] == acc.entity_id
    assert calls[-1].data[LightServiceArgument.COLOR_TEMP_KELVIN] == 2500
