"""Tests for the ESP-Weaver light platform."""

from datetime import timedelta
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.esp_weaver.const import DOMAIN
from homeassistant.components.esp_weaver.coordinator import (
    AVAILABILITY_GRACE_SECONDS,
    DEFAULT_UPDATE_INTERVAL,
)
from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightEntityCapabilityAttribute,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.const import (
    EVENT_STATE_CHANGED,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

from . import announce, setup_integration
from .conftest import HOST, NODE_CONFIG, NODE_ID, NODE_PARAMS, PORT, node_properties

ENTITY_ID = "light.desk_lamp_lightbulb"

_LIGHT = NODE_CONFIG["devices"][0]


def _with_params(*names: str) -> dict[str, Any]:
    """Return the node config with only the named parameters on the light."""
    params = [param for param in _LIGHT["params"] if param["name"] in names]
    return NODE_CONFIG | {"devices": [_LIGHT | {"params": params}]}


_CCT_PARAM = {
    "name": "CCT",
    "type": "esp.param.cct",
    "data_type": "int",
    "properties": ["read", "write"],
    "ui_type": "esp.ui.slider",
    "bounds": {"min": 2700, "max": 6500, "step": 100},
}
_TUNABLE_WHITE = NODE_CONFIG | {
    "devices": [_LIGHT | {"params": [*_LIGHT["params"][:3], _CCT_PARAM]}]
}


GRACE = timedelta(seconds=AVAILABILITY_GRACE_SECONDS)


async def _pass(hass: HomeAssistant, time: timedelta) -> None:
    """Let what is due within this time happen.

    The clock itself is left running: a reconnection waits on the event loop.
    """
    async_fire_time_changed(hass, dt_util.utcnow() + time)
    await hass.async_block_till_done()


def _state(hass: HomeAssistant) -> str:
    """Return the state of the light."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    return state.state


def _written(mock_client: MagicMock) -> dict[str, Any]:
    """Return the parameters of the one write the node was sent."""
    mock_client.set_property_values.assert_awaited_once()
    (payload,) = mock_client.set_property_values.await_args.args[1]
    written: dict[str, Any] = json.loads(payload)
    return written


@pytest.mark.usefixtures("mock_client")
async def test_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the light a colour lightbulb is set up as."""
    await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("config", "params", "color_modes", "color_mode"),
    [
        (_with_params("Power"), {"Power": True}, [ColorMode.ONOFF], ColorMode.ONOFF),
        (
            _with_params("Power", "Brightness"),
            {"Power": True, "Brightness": 80},
            [ColorMode.BRIGHTNESS],
            ColorMode.BRIGHTNESS,
        ),
        (
            _TUNABLE_WHITE,
            {"Power": True, "Brightness": 80, "CCT": 4000},
            [ColorMode.COLOR_TEMP],
            ColorMode.COLOR_TEMP,
        ),
    ],
)
async def test_color_modes_follow_the_parameters(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    config: dict[str, Any],
    params: dict[str, Any],
    color_modes: list[ColorMode],
    color_mode: ColorMode,
) -> None:
    """Test that a light offers what the node reports it can do."""
    mock_client.get_property_values.return_value = node_properties(
        config, {"Light": params}
    )

    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON
    assert (
        state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES]
        == color_modes
    )
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == color_mode


@pytest.mark.parametrize(
    ("service", "service_data", "written", "state"),
    [
        (LightService.TURN_OFF, {}, {"Power": False}, STATE_OFF),
        (LightService.TURN_ON, {}, {"Power": True}, STATE_ON),
        (
            LightService.TURN_ON,
            {LightServiceArgument.BRIGHTNESS: 255},
            {"Power": True, "Brightness": 100},
            STATE_ON,
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.HS_COLOR: (240, 100)},
            {"Power": True, "Hue": 240, "Saturation": 100},
            STATE_ON,
        ),
    ],
)
async def test_turn_on_and_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    service: str,
    service_data: dict[str, Any],
    written: dict[str, Any],
    state: str,
) -> None:
    """Test that a service call reaches the node as one write."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: ENTITY_ID, **service_data},
        blocking=True,
    )

    assert _written(mock_client) == {"Light": written}
    light = hass.states.get(ENTITY_ID)
    assert light is not None
    assert light.state == state


async def test_color_temperature(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    """Test setting the colour temperature of a tunable white light."""
    mock_client.get_property_values.return_value = node_properties(
        _TUNABLE_WHITE, {"Light": {"Power": True, "Brightness": 80, "CCT": 4000}}
    )
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID, LightServiceArgument.COLOR_TEMP_KELVIN: 3000},
        blocking=True,
    )

    assert _written(mock_client) == {"Light": {"Power": True, "CCT": 3000}}
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes[LightEntityStateAttribute.COLOR_TEMP_KELVIN] == 3000


@pytest.mark.parametrize(
    ("client", "translation_key"),
    [
        ({"set_property_values.return_value": False}, "write_refused"),
        ({"set_property_values.side_effect": OSError}, "write_failed"),
    ],
    ids=["refused", "raised"],
)
async def test_write_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    client: dict[str, Any],
    translation_key: str,
) -> None:
    """Test that a write that fails is an error, and the real state is shown."""
    await setup_integration(hass, mock_config_entry)
    mock_client.configure_mock(**client)

    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_OFF,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    await hass.async_block_till_done()

    assert raised.value.translation_key == translation_key
    assert _state(hass) == STATE_ON


# One attempt to reach the node again, rather than a minute of them.
@patch("aioespweaver.reconnect.RECONNECT_DELAYS", ())
async def test_write_to_a_node_that_is_gone(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
) -> None:
    """Test that a write to a node out of reach is an error.

    The node is shown as gone when the grace is over, not before: a session
    another client took is back a moment later.
    """
    await setup_integration(hass, mock_config_entry)
    mock_client.configure_mock(
        **{
            "set_property_values.return_value": False,
            "is_connected.return_value": False,
            "connect.return_value": False,
        }
    )

    states = async_capture_events(hass, EVENT_STATE_CHANGED)
    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_OFF,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    await hass.async_block_till_done()

    assert raised.value.translation_key == "write_failed"
    assert states == []
    assert _state(hass) == STATE_ON

    await _pass(hass, GRACE)

    assert _state(hass) == STATE_UNAVAILABLE


async def test_light_that_says_which_color_mode_it_is_in(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    """Test a light with both colour and colour temperature."""
    mode_param = {
        "name": "Light Mode",
        "type": "esp.param.light-mode",
        "data_type": "int",
        "properties": ["read", "write"],
        "ui_type": "esp.ui.dropdown",
        "bounds": {"min": 0, "max": 2, "step": 1},
    }
    config = NODE_CONFIG | {
        "devices": [_LIGHT | {"params": [*_LIGHT["params"], _CCT_PARAM, mode_param]}]
    }
    mock_client.get_property_values.return_value = node_properties(
        config, {"Light": NODE_PARAMS["Light"] | {"CCT": 4000, "Light Mode": 2}}
    )
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        ColorMode.COLOR_TEMP,
        ColorMode.HS,
    ]
    assert (
        state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.COLOR_TEMP
    )

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID, LightServiceArgument.HS_COLOR: (240, 100)},
        blocking=True,
    )

    assert _written(mock_client) == {
        "Light": {"Power": True, "Hue": 240, "Saturation": 100, "Light Mode": 1}
    }
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.HS


async def test_state_follows_the_node(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a poll picks up what changed on the node."""
    await setup_integration(hass, mock_config_entry)

    mock_client.get_property_values.return_value = node_properties(
        params={"Light": NODE_PARAMS["Light"] | {"Power": False}}
    )
    freezer.tick(DEFAULT_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_OFF


async def test_light_that_is_off(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    """Test that a light that is off shows no brightness."""
    mock_client.get_property_values.return_value = node_properties(
        params={"Light": NODE_PARAMS["Light"] | {"Power": False}}
    )
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_OFF
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] is None


async def test_light_that_does_not_say_which_color_mode_it_is_in(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    """Test a light with colour and colour temperature and no mode parameter."""
    config = NODE_CONFIG | {
        "devices": [_LIGHT | {"params": [*_LIGHT["params"], _CCT_PARAM]}]
    }
    mock_client.get_property_values.return_value = node_properties(
        config, {"Light": NODE_PARAMS["Light"] | {"CCT": 4000}}
    )
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        ColorMode.COLOR_TEMP,
        ColorMode.HS,
    ]
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] in (
        ColorMode.COLOR_TEMP,
        ColorMode.HS,
    )


@pytest.mark.parametrize(
    ("params", "missing"),
    [
        (
            {"Power": True, "Hue": 120, "Saturation": 50},
            LightEntityStateAttribute.BRIGHTNESS,
        ),
        (
            {"Power": True, "Brightness": 80, "Hue": 120},
            LightEntityStateAttribute.HS_COLOR,
        ),
    ],
    ids=["brightness", "saturation"],
)
async def test_light_that_reports_less_than_it_describes(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    params: dict[str, Any],
    missing: str,
) -> None:
    """Test that a value the node has not reported is unknown, not made up."""
    mock_client.get_property_values.return_value = node_properties(
        params={"Light": params}
    )
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes[missing] is None


@pytest.mark.parametrize(
    "properties",
    [
        node_properties()[:1],
        node_properties(NODE_CONFIG | {"info": {"name": "ESP Node", "model": "*"}}),
    ],
    ids=["no parameters", "no firmware version"],
)
async def test_poll_that_reads_less_than_usual(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    properties: list[dict[str, Any]],
) -> None:
    """Test that a node that answered is available, whatever it left out."""
    await setup_integration(hass, mock_config_entry)

    mock_client.get_property_values.return_value = properties
    await _pass(hass, DEFAULT_UPDATE_INTERVAL)
    await _pass(hass, GRACE)

    assert _state(hass) == STATE_ON


# One attempt to reach the node again, rather than a minute of them.
@patch("aioespweaver.reconnect.RECONNECT_DELAYS", ())
async def test_unavailable_while_the_node_does_not_answer(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
) -> None:
    """Test that the light is unavailable until the node answers again."""
    await setup_integration(hass, mock_config_entry)

    mock_client.is_connected.return_value = False
    mock_client.connect.return_value = False
    await _pass(hass, DEFAULT_UPDATE_INTERVAL)

    # Not at once: a connection that is reopened straight away does not show.
    assert _state(hass) == STATE_ON

    await _pass(hass, GRACE)

    assert _state(hass) == STATE_UNAVAILABLE

    mock_client.is_connected.return_value = True
    mock_client.connect.return_value = True
    await _pass(hass, 2 * DEFAULT_UPDATE_INTERVAL)

    assert _state(hass) == STATE_ON


@patch("aioespweaver.reconnect.RECONNECT_DELAYS", ())
async def test_reconnects_once_the_node_answers_for_its_record(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    mock_mdns_available: AsyncMock,
) -> None:
    """Test that a lost connection is opened again when the node is back."""
    await setup_integration(hass, mock_config_entry)
    connection_lost = mock_client.set_connection_error_callback.call_args.args[0]

    mock_client.is_connected.return_value = False
    mock_client.connect.return_value = False
    mock_mdns_available.return_value = True
    connection_lost(NODE_ID)
    await hass.async_block_till_done(wait_background_tasks=True)
    await _pass(hass, GRACE)

    assert _state(hass) == STATE_UNAVAILABLE

    mock_client.is_connected.return_value = True
    mock_client.connect.return_value = True
    await _pass(hass, 2 * DEFAULT_UPDATE_INTERVAL)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _state(hass) == STATE_ON


@patch("aioespweaver.reconnect.RECONNECT_DELAYS", ())
async def test_available_as_soon_as_the_node_announces_itself(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    mock_browser: MagicMock,
) -> None:
    """Test that a node switched off and on again does not wait for a poll."""
    await setup_integration(hass, mock_config_entry)
    connection_lost = mock_client.set_connection_error_callback.call_args.args[0]

    mock_client.is_connected.return_value = False
    mock_client.connect.return_value = False
    connection_lost(NODE_ID)
    await hass.async_block_till_done()
    await _pass(hass, GRACE)

    assert _state(hass) == STATE_UNAVAILABLE

    def answers() -> bool:
        mock_client.is_connected.return_value = True
        return True

    mock_client.connect.side_effect = answers
    await announce(hass, mock_browser, NODE_ID, HOST, PORT)

    assert _state(hass) == STATE_ON


@patch("aioespweaver.reconnect.RECONNECT_DELAYS", ())
async def test_command_while_the_connection_is_reopened(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
) -> None:
    """Test that a connection the node closed costs neither a command nor a state.

    The node keeps one session, and closes this one when another client
    opens its own. The write that finds it gone opens it again.
    """
    await setup_integration(hass, mock_config_entry)
    connection_lost = mock_client.set_connection_error_callback.call_args.args[0]
    session = {"up": False}

    def reconnect() -> bool:
        session["up"] = True
        return True

    mock_client.is_connected.side_effect = lambda: session["up"]
    mock_client.set_property_values.side_effect = lambda *_: session["up"]
    mock_client.connect.side_effect = reconnect
    states = async_capture_events(hass, EVENT_STATE_CHANGED)
    connection_lost(NODE_ID)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert mock_client.set_property_values.await_count == 2
    assert STATE_UNAVAILABLE not in [event.data["new_state"].state for event in states]
    assert _state(hass) == STATE_OFF


async def test_connection_reported_lost_that_still_works(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
) -> None:
    """Test that a loss the session has got over is not shown."""
    await setup_integration(hass, mock_config_entry)
    connection_lost = mock_client.set_connection_error_callback.call_args.args[0]
    states = async_capture_events(hass, EVENT_STATE_CHANGED)

    connection_lost(NODE_ID)
    # Said again while the first is being seen to: one reconnection, not two.
    connection_lost(NODE_ID)
    await hass.async_block_till_done(wait_background_tasks=True)
    await _pass(hass, GRACE)

    assert states == []
    assert _state(hass) == STATE_ON
    mock_client.connect.assert_awaited_once()


@pytest.mark.parametrize(
    "error", [OSError, ValueError], ids=["network error", "unexpected error"]
)
async def test_reconnection_goes_on_after_an_attempt_that_raised(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    mock_mdns_available: AsyncMock,
    error: type[Exception],
) -> None:
    """Test that one bad attempt does not end the attempts."""
    await setup_integration(hass, mock_config_entry)
    connection_lost = mock_client.set_connection_error_callback.call_args.args[0]

    def answers() -> bool:
        mock_client.is_connected.return_value = True
        return True

    mock_client.is_connected.return_value = False
    mock_client.connect.side_effect = answers
    mock_mdns_available.side_effect = [error, True]
    with patch("aioespweaver.reconnect.RECONNECT_DELAYS", (0,)):
        connection_lost(NODE_ID)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_mdns_available.await_count == 2
    assert _state(hass) == STATE_ON


async def test_unload_while_the_node_is_being_reached_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    mock_mdns_available: AsyncMock,
) -> None:
    """Test that unloading ends a reconnection that is under way."""
    await setup_integration(hass, mock_config_entry)
    connection_lost = mock_client.set_connection_error_callback.call_args.args[0]

    mock_client.is_connected.return_value = False
    connection_lost(NODE_ID)
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_mdns_available.assert_not_awaited()


@pytest.mark.parametrize(
    "client",
    [
        {"get_property_values.side_effect": OSError},
        {"get_property_values.return_value": None},
    ],
    ids=["raised", "unanswered"],
)
async def test_unavailable_when_a_poll_fails(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    client: dict[str, Any],
) -> None:
    """Test that a poll that fails is read as the node being out of reach."""
    await setup_integration(hass, mock_config_entry)

    mock_client.configure_mock(**client)
    with patch("aioespweaver.reconnect.ReconnectLogic.start"):
        await _pass(hass, DEFAULT_UPDATE_INTERVAL)
        await _pass(hass, GRACE)

    assert _state(hass) == STATE_UNAVAILABLE


async def test_firmware_update_shown_on_the_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that the version a node reports after an update is picked up."""
    await setup_integration(hass, mock_config_entry)

    mock_client.get_property_values.return_value = node_properties(
        NODE_CONFIG | {"info": NODE_CONFIG["info"] | {"fw_version": "1.1.0"}}
    )
    freezer.tick(DEFAULT_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, NODE_ID), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.sw_version == "1.1.0"
