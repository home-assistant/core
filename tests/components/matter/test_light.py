"""Test Matter lights."""

from typing import Any
from unittest.mock import MagicMock, call

from chip.clusters import Objects as clusters
from chip.clusters.Objects import NullValue
from matter_server.client.models.node import MatterNode
from matter_server.common import custom_clusters
from matter_server.common.errors import MatterError
import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.light import EFFECT_OFF, ColorMode
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from .common import (
    set_node_attribute,
    snapshot_matter_entities,
    trigger_subscription_callback,
)


@pytest.fixture
def platform() -> Platform:
    """Return the platform under test."""
    return Platform.LIGHT


@pytest.mark.usefixtures("matter_devices")
async def test_lights(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test lights."""
    snapshot_matter_entities(hass, entity_registry, snapshot, Platform.LIGHT)


@pytest.mark.parametrize(
    ("node_fixture", "entity_id", "supported_color_modes"),
    [
        (
            "extended_color_light",
            "light.mock_extended_color_light",
            ["color_temp", "hs", "xy"],
        ),
        (
            "color_temperature_light",
            "light.mock_color_temperature_light",
            ["color_temp"],
        ),
        ("mock_dimmable_light", "light.mock_dimmable_light", ["brightness"]),
        ("mock_onoff_light", "light.mock_onoff_light", ["onoff"]),
        ("onoff_light_with_levelcontrol_present", "light.d215s", ["onoff"]),
    ],
)
async def test_light_turn_on_off(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    supported_color_modes: list[str],
) -> None:
    """Test basic light discovery and turn on/off."""

    # Test that the light is off
    set_node_attribute(matter_node, 1, 6, 0, False)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "off"

    # check the supported_color_modes
    # especially important is the onoff light device type that does have
    # a levelcontrol cluster present which we should ignore
    assert state.attributes["supported_color_modes"] == supported_color_modes

    # Test that the light is on
    set_node_attribute(matter_node, 1, 6, 0, True)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "on"

    # Turn the light off
    await hass.services.async_call(
        "light",
        "turn_off",
        {
            "entity_id": entity_id,
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.OnOff.Commands.Off(),
    )
    matter_client.send_device_command.reset_mock()

    # Turn the light on
    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": entity_id,
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.OnOff.Commands.On(),
    )
    matter_client.send_device_command.reset_mock()


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_dimmable_light", "light.mock_dimmable_light"),
    ],
)
async def test_dimmable_light_turn_off_transition(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
) -> None:
    """Test turning a dimmable light off with a transition."""

    # A transition fades to the minimum level, which turns the light off
    await hass.services.async_call(
        "light",
        "turn_off",
        {
            "entity_id": entity_id,
            "transition": 3,
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.LevelControl.Commands.MoveToLevelWithOnOff(
            level=1,
            transitionTime=30,
        ),
    )
    matter_client.send_device_command.reset_mock()

    # Without a transition the OnOff cluster is used
    await hass.services.async_call(
        "light",
        "turn_off",
        {
            "entity_id": entity_id,
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.OnOff.Commands.Off(),
    )
    matter_client.send_device_command.reset_mock()


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_dimmable_light", "light.mock_dimmable_light"),
    ],
)
async def test_dimmable_light_restore_brightness_after_off_transition(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
) -> None:
    """Test the brightness is restored after turning off with a transition."""

    # The light is on at level 50 (out of 254)
    set_node_attribute(matter_node, 1, 8, 0, 50)
    await trigger_subscription_callback(hass, matter_client)

    # Turn the light off with a transition, fading it down to the minimum level
    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": entity_id, "transition": 3},
        blocking=True,
    )

    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.LevelControl.Commands.MoveToLevelWithOnOff(
            level=1,
            transitionTime=30,
        ),
    )
    matter_client.send_device_command.reset_mock()

    # The device reports it has reached the minimum level and turned off
    set_node_attribute(matter_node, 1, 8, 0, 1)
    set_node_attribute(matter_node, 1, 6, 0, False)
    await trigger_subscription_callback(hass, matter_client)

    # Turning back on without a brightness should restore the previous brightness
    # instead of coming back at the minimum level we faded down to
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id},
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.LevelControl.Commands.MoveToLevelWithOnOff(
            level=50,
            transitionTime=0,
        ),
    )
    matter_client.send_device_command.reset_mock()


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_dimmable_light", "light.mock_dimmable_light"),
    ],
)
async def test_dimmable_light_repeated_off_transition_keeps_brightness(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
) -> None:
    """Test a second off transition during a fade keeps the original brightness."""

    # The light is on at level 50 (out of 254)
    set_node_attribute(matter_node, 1, 8, 0, 50)
    await trigger_subscription_callback(hass, matter_client)

    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": entity_id, "transition": 3},
        blocking=True,
    )

    # The device reports an intermediate level while it is still fading
    set_node_attribute(matter_node, 1, 8, 0, 20)
    await trigger_subscription_callback(hass, matter_client)

    # Another off transition must not cache the intermediate level
    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": entity_id, "transition": 3},
        blocking=True,
    )

    # The device reports it has reached the minimum level and turned off
    set_node_attribute(matter_node, 1, 8, 0, 1)
    set_node_attribute(matter_node, 1, 6, 0, False)
    await trigger_subscription_callback(hass, matter_client)
    matter_client.send_device_command.reset_mock()

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id},
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.LevelControl.Commands.MoveToLevelWithOnOff(
            level=50,
            transitionTime=0,
        ),
    )
    matter_client.send_device_command.reset_mock()


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_dimmable_light", "light.mock_dimmable_light"),
    ],
)
async def test_off_transition_brightness_kept_when_turn_on_fails(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
) -> None:
    """Test the cached brightness survives a failed turn_on."""

    # The light is on at level 50 (out of 254)
    set_node_attribute(matter_node, 1, 8, 0, 50)
    await trigger_subscription_callback(hass, matter_client)

    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": entity_id, "transition": 3},
        blocking=True,
    )

    # The device reports it has reached the minimum level and turned off
    set_node_attribute(matter_node, 1, 8, 0, 1)
    set_node_attribute(matter_node, 1, 6, 0, False)
    await trigger_subscription_callback(hass, matter_client)

    # The first turn_on fails, for example because the device is unreachable
    matter_client.send_device_command.side_effect = MatterError("Boom")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "light",
            "turn_on",
            {"entity_id": entity_id},
            blocking=True,
        )
    matter_client.send_device_command.side_effect = None
    matter_client.send_device_command.reset_mock()

    # A retry still restores the previous brightness
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id},
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.LevelControl.Commands.MoveToLevelWithOnOff(
            level=50,
            transitionTime=0,
        ),
    )
    matter_client.send_device_command.reset_mock()


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_dimmable_light", "light.mock_dimmable_light"),
    ],
)
async def test_off_transition_during_turn_on_keeps_brightness(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
) -> None:
    """Test a fade-off while a turn_on is in flight keeps its cached brightness."""

    # The light is on at level 50 (out of 254)
    set_node_attribute(matter_node, 1, 8, 0, 50)
    await trigger_subscription_callback(hass, matter_client)

    async def fade_off_during_turn_on(**kwargs: Any) -> None:
        """Start a fade-off while the device handles the turn_on command."""
        if kwargs["command"] == clusters.OnOff.Commands.On():
            await hass.services.async_call(
                "light",
                "turn_off",
                {"entity_id": entity_id, "transition": 3},
                blocking=True,
            )

    matter_client.send_device_command.side_effect = fade_off_during_turn_on
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id},
        blocking=True,
    )
    matter_client.send_device_command.side_effect = None

    # The device reports it has reached the minimum level and turned off
    set_node_attribute(matter_node, 1, 8, 0, 1)
    set_node_attribute(matter_node, 1, 6, 0, False)
    await trigger_subscription_callback(hass, matter_client)
    matter_client.send_device_command.reset_mock()

    # The finished turn_on must not have cleared the newer cached brightness
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id},
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.LevelControl.Commands.MoveToLevelWithOnOff(
            level=50,
            transitionTime=0,
        ),
    )
    matter_client.send_device_command.reset_mock()


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_dimmable_light", "light.mock_dimmable_light"),
    ],
)
async def test_off_transition_brightness_dropped_when_fade_fails(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
) -> None:
    """Test a failed fade-off doesn't leave a cached brightness behind."""

    # The light is on at level 50 (out of 254)
    set_node_attribute(matter_node, 1, 8, 0, 50)
    await trigger_subscription_callback(hass, matter_client)

    matter_client.send_device_command.side_effect = MatterError("Boom")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "light",
            "turn_off",
            {"entity_id": entity_id, "transition": 3},
            blocking=True,
        )
    matter_client.send_device_command.side_effect = None

    # The light is turned off without a transition and keeps its level
    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": entity_id},
        blocking=True,
    )
    set_node_attribute(matter_node, 1, 6, 0, False)
    await trigger_subscription_callback(hass, matter_client)
    matter_client.send_device_command.reset_mock()

    # Nothing was cached, so a plain turn_on uses the OnOff cluster
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id},
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.OnOff.Commands.On(),
    )
    matter_client.send_device_command.reset_mock()


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_dimmable_light", "light.mock_dimmable_light"),
    ],
)
async def test_off_transition_brightness_invalidated_when_level_raised_externally(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
) -> None:
    """Test the cached brightness is dropped when another controller raises the level.

    Our fade only lowers the level, so a higher level while fading means another
    controller interrupted it and the light stays on at that level.
    """

    # The light is on at level 50 (out of 254)
    set_node_attribute(matter_node, 1, 8, 0, 50)
    await trigger_subscription_callback(hass, matter_client)

    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": entity_id, "transition": 3},
        blocking=True,
    )

    # The device reports an intermediate level while it is fading
    set_node_attribute(matter_node, 1, 8, 0, 20)
    await trigger_subscription_callback(hass, matter_client)

    # Another controller interrupts the fade and sets a higher level
    set_node_attribute(matter_node, 1, 8, 0, 200)
    await trigger_subscription_callback(hass, matter_client)

    # A plain off and on must not restore the stale cached brightness
    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": entity_id},
        blocking=True,
    )
    set_node_attribute(matter_node, 1, 6, 0, False)
    await trigger_subscription_callback(hass, matter_client)
    matter_client.send_device_command.reset_mock()

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id},
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.OnOff.Commands.On(),
    )
    matter_client.send_device_command.reset_mock()


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_dimmable_light", "light.mock_dimmable_light"),
    ],
)
async def test_dimmable_light_off_transition_when_already_off(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
) -> None:
    """Test an off transition on a light that is already off keeps its level."""

    # The light was turned off without a transition, so it kept its level
    set_node_attribute(matter_node, 1, 8, 0, 200)
    set_node_attribute(matter_node, 1, 6, 0, False)
    await trigger_subscription_callback(hass, matter_client)

    # Fading to the minimum level would overwrite the stored level of the
    # light, so the OnOff cluster is used instead
    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": entity_id, "transition": 3},
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.OnOff.Commands.Off(),
    )
    matter_client.send_device_command.reset_mock()

    # Nothing was cached, so a plain turn_on uses the OnOff cluster
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id},
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.OnOff.Commands.On(),
    )
    matter_client.send_device_command.reset_mock()


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_dimmable_light", "light.mock_dimmable_light"),
    ],
)
async def test_off_transition_brightness_invalidated_when_turned_on_externally(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
) -> None:
    """Test the cached brightness is dropped when another fabric turns the light on.

    A Matter device can be part of multiple fabrics, so we must not restore our
    cached "off with transition" brightness once the light has been turned on
    again by someone else.
    """

    # The light is on at level 50 (out of 254)
    set_node_attribute(matter_node, 1, 8, 0, 50)
    await trigger_subscription_callback(hass, matter_client)

    # Turn the light off with a transition, caching the previous brightness
    await hass.services.async_call(
        "light",
        "turn_off",
        {"entity_id": entity_id, "transition": 3},
        blocking=True,
    )
    matter_client.send_device_command.reset_mock()

    # The device reports it has reached the minimum level and turned off
    set_node_attribute(matter_node, 1, 8, 0, 1)
    set_node_attribute(matter_node, 1, 6, 0, False)
    await trigger_subscription_callback(hass, matter_client)

    # Another fabric turns the light back on at a different level
    set_node_attribute(matter_node, 1, 8, 0, 200)
    set_node_attribute(matter_node, 1, 6, 0, True)
    await trigger_subscription_callback(hass, matter_client)

    # A plain turn_on must not restore the cached brightness anymore and should
    # simply use the OnOff cluster, respecting the device's current state
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id},
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.OnOff.Commands.On(),
    )
    matter_client.send_device_command.reset_mock()


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_onoff_light", "light.mock_onoff_light"),
    ],
)
async def test_onoff_light_turn_off_transition(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
) -> None:
    """Test that a light without brightness ignores the off transition."""

    await hass.services.async_call(
        "light",
        "turn_off",
        {
            "entity_id": entity_id,
            "transition": 3,
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.OnOff.Commands.Off(),
    )
    matter_client.send_device_command.reset_mock()


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("extended_color_light", "light.mock_extended_color_light"),
        ("color_temperature_light", "light.mock_color_temperature_light"),
        ("mock_dimmable_light", "light.mock_dimmable_light"),
        ("mock_dimmable_plugin_unit", "light.dimmable_plugin_unit"),
    ],
)
async def test_dimmable_light(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
) -> None:
    """Test a dimmable light."""

    # Test for currentLevel is None
    set_node_attribute(matter_node, 1, 8, 0, None)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "on"
    assert state.attributes["brightness"] is None

    # Test that the light brightness is 50 (out of 254)
    set_node_attribute(matter_node, 1, 8, 0, 50)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "on"
    assert state.attributes["brightness"] == 49

    # Change brightness
    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": entity_id,
            "brightness": 128,
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.LevelControl.Commands.MoveToLevelWithOnOff(
            level=128,
            transitionTime=0,
        ),
    )
    matter_client.send_device_command.reset_mock()

    # Change brightness with custom transition
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, "brightness": 128, "transition": 3},
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.LevelControl.Commands.MoveToLevelWithOnOff(
            level=128,
            transitionTime=30,
        ),
    )
    matter_client.send_device_command.reset_mock()


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("extended_color_light", "light.mock_extended_color_light"),
        ("color_temperature_light", "light.mock_color_temperature_light"),
    ],
)
async def test_color_temperature_light(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
) -> None:
    """Test a color temperature light."""
    # Test that the light color temperature is 3000 (out of 50000)
    set_node_attribute(matter_node, 1, 768, 8, 2)
    set_node_attribute(matter_node, 1, 768, 7, 3000)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "on"
    assert state.attributes["color_mode"] == ColorMode.COLOR_TEMP
    assert state.attributes["color_temp_kelvin"] == 333

    # Change color temperature
    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": entity_id,
            "color_temp_kelvin": 3333,
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 2
    matter_client.send_device_command.assert_has_calls(
        [
            call(
                node_id=matter_node.node_id,
                endpoint_id=1,
                command=clusters.ColorControl.Commands.MoveToColorTemperature(
                    colorTemperatureMireds=300,
                    transitionTime=0,
                    optionsMask=1,
                    optionsOverride=1,
                ),
            ),
            call(
                node_id=matter_node.node_id,
                endpoint_id=1,
                command=clusters.OnOff.Commands.On(),
            ),
        ]
    )
    matter_client.send_device_command.reset_mock()
    # Change color temperature with 15 Kelvin to test capping of mireds at 65279
    # 15 Kelvin is 66666 Mireds which is above the maximum of
    # 65279 Mireds permitted by Matter, so it should be capped at
    # 65279 mireds which is 15.3 Kelvin
    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": entity_id,
            "color_temp_kelvin": 15,
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 2
    matter_client.send_device_command.assert_has_calls(
        [
            call(
                node_id=matter_node.node_id,
                endpoint_id=1,
                command=clusters.ColorControl.Commands.MoveToColorTemperature(
                    colorTemperatureMireds=65279,
                    transitionTime=0,
                    optionsMask=1,
                    optionsOverride=1,
                ),
            ),
            call(
                node_id=matter_node.node_id,
                endpoint_id=1,
                command=clusters.OnOff.Commands.On(),
            ),
        ]
    )
    matter_client.send_device_command.reset_mock()

    # Change color temperature with custom transition
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, "color_temp_kelvin": 3333, "transition": 4.0},
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 2
    matter_client.send_device_command.assert_has_calls(
        [
            call(
                node_id=matter_node.node_id,
                endpoint_id=1,
                command=clusters.ColorControl.Commands.MoveToColorTemperature(
                    colorTemperatureMireds=300,
                    transitionTime=40,
                    optionsMask=1,
                    optionsOverride=1,
                ),
            ),
            call(
                node_id=matter_node.node_id,
                endpoint_id=1,
                command=clusters.OnOff.Commands.On(),
            ),
        ]
    )
    matter_client.send_device_command.reset_mock()


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("extended_color_light", "light.mock_extended_color_light"),
    ],
)
async def test_extended_color_light(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
) -> None:
    """Test an extended color light."""

    # Test that the XY color changes
    set_node_attribute(matter_node, 1, 768, 8, 1)
    set_node_attribute(matter_node, 1, 768, 3, 50)
    set_node_attribute(matter_node, 1, 768, 4, 100)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "on"
    assert state.attributes["color_mode"] == ColorMode.XY
    assert state.attributes["xy_color"] == (0.0007630, 0.001526)

    # Test that the HS color changes
    set_node_attribute(matter_node, 1, 768, 8, 0)
    set_node_attribute(matter_node, 1, 768, 1, 50)
    set_node_attribute(matter_node, 1, 768, 0, 100)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "on"
    assert state.attributes["color_mode"] == ColorMode.HS
    assert state.attributes["hs_color"] == (141.732, 19.685)

    # Turn the light on with XY color
    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": entity_id,
            "xy_color": (0.5, 0.5),
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 2
    matter_client.send_device_command.assert_has_calls(
        [
            call(
                node_id=matter_node.node_id,
                endpoint_id=1,
                command=clusters.ColorControl.Commands.MoveToColor(
                    colorX=0.5 * 65536,
                    colorY=0.5 * 65536,
                    transitionTime=0,
                    optionsMask=1,
                    optionsOverride=1,
                ),
            ),
            call(
                node_id=matter_node.node_id,
                endpoint_id=1,
                command=clusters.OnOff.Commands.On(),
            ),
        ]
    )
    matter_client.send_device_command.reset_mock()

    # Turn the light on with XY color and custom transition
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, "xy_color": (0.5, 0.5), "transition": 4.0},
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 2
    matter_client.send_device_command.assert_has_calls(
        [
            call(
                node_id=matter_node.node_id,
                endpoint_id=1,
                command=clusters.ColorControl.Commands.MoveToColor(
                    colorX=0.5 * 65536,
                    colorY=0.5 * 65536,
                    transitionTime=40,
                    optionsMask=1,
                    optionsOverride=1,
                ),
            ),
            call(
                node_id=matter_node.node_id,
                endpoint_id=1,
                command=clusters.OnOff.Commands.On(),
            ),
        ]
    )
    matter_client.send_device_command.reset_mock()

    # Turn the light on with HS color
    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": entity_id,
            "hs_color": (236.69291338582678, 100.0),
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 2
    matter_client.send_device_command.assert_has_calls(
        [
            call(
                node_id=matter_node.node_id,
                endpoint_id=1,
                command=clusters.ColorControl.Commands.MoveToHueAndSaturation(
                    hue=167,
                    saturation=254,
                    transitionTime=0,
                    optionsMask=1,
                    optionsOverride=1,
                ),
            ),
            call(
                node_id=matter_node.node_id,
                endpoint_id=1,
                command=clusters.OnOff.Commands.On(),
            ),
        ]
    )
    matter_client.send_device_command.reset_mock()

    # Turn the light on with HS color and custom transition
    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": entity_id,
            "hs_color": (236.69291338582678, 100.0),
            "transition": 4.0,
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 2
    matter_client.send_device_command.assert_has_calls(
        [
            call(
                node_id=matter_node.node_id,
                endpoint_id=1,
                command=clusters.ColorControl.Commands.MoveToHueAndSaturation(
                    hue=167,
                    saturation=254,
                    transitionTime=40,
                    optionsMask=1,
                    optionsOverride=1,
                ),
            ),
            call(
                node_id=matter_node.node_id,
                endpoint_id=1,
                command=clusters.OnOff.Commands.On(),
            ),
        ]
    )
    matter_client.send_device_command.reset_mock()

    # Turn the light on with HS color that converts to fractional Matter values
    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": entity_id,
            "hs_color": (39.685, 98.425),
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 2
    matter_client.send_device_command.assert_has_calls(
        [
            call(
                node_id=matter_node.node_id,
                endpoint_id=1,
                command=clusters.ColorControl.Commands.MoveToHueAndSaturation(
                    hue=28,
                    saturation=250,
                    transitionTime=0,
                    optionsMask=1,
                    optionsOverride=1,
                ),
            ),
            call(
                node_id=matter_node.node_id,
                endpoint_id=1,
                command=clusters.OnOff.Commands.On(),
            ),
        ]
    )
    matter_client.send_device_command.reset_mock()


@pytest.mark.parametrize("node_fixture", ["color_temperature_light"])
async def test_light_null_color_temperature(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test a light that stops reporting a color temperature."""
    entity_id = "light.mock_color_temperature_light"

    set_node_attribute(matter_node, 1, 768, 7, 300)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["color_temp_kelvin"] == 3333

    set_node_attribute(matter_node, 1, 768, 7, NullValue)
    await trigger_subscription_callback(hass, matter_client)

    # the last known value is not the current one, so it is not reported
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["color_temp_kelvin"] is None


@pytest.mark.parametrize(
    "color_mode",
    [
        pytest.param(NullValue, id="null"),
        pytest.param(255, id="out_of_range"),
    ],
)
@pytest.mark.parametrize("node_fixture", ["extended_color_light"])
async def test_light_unexpected_color_mode(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    color_mode: Any,
) -> None:
    """Test a light that reports a color mode we cannot map."""
    entity_id = "light.mock_extended_color_light"

    set_node_attribute(matter_node, 1, 768, 8, 0)
    set_node_attribute(matter_node, 1, 8, 0, 128)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["color_mode"] == ColorMode.HS

    set_node_attribute(matter_node, 1, 768, 8, color_mode)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "on"
    # the color the light is showing is anyone's guess, but it is still a light
    assert state.attributes["color_mode"] == ColorMode.UNKNOWN

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, "brightness": 128},
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.LevelControl.Commands.MoveToLevelWithOnOff(
            level=128,
            transitionTime=0,
        ),
    )


@pytest.mark.parametrize("node_fixture", ["mock_dimmable_light"])
async def test_dimmable_light_without_level_range(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test a light reporting a level range without width uses the default range."""
    entity_id = "light.mock_dimmable_light"
    set_node_attribute(matter_node, 1, 8, 2, 5)
    set_node_attribute(matter_node, 1, 8, 3, 5)
    set_node_attribute(matter_node, 1, 8, 0, 5)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["brightness"] == 4

    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, "brightness": 128},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.LevelControl.Commands.MoveToLevelWithOnOff(
            level=128,
            transitionTime=0,
        ),
    )


@pytest.mark.parametrize("node_fixture", ["aqara_led_strip_t2"])
async def test_aqara_led_strip_t2_effects(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test Aqara lighting effects (built-in and custom) on Aqara LED Strip T2."""
    entity_id = "light.aqara_led_strip_t2"

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["effect"] == EFFECT_OFF
    assert "sunset" in state.attributes["effect_list"]

    # Activate a built-in effect
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, "effect": "sunset"},
        blocking=True,
    )

    assert matter_client.send_device_command.call_args_list == [
        call(
            node_id=matter_node.node_id,
            endpoint_id=1,
            command=custom_clusters.AqaraLightingCluster.Commands.StartEffect(
                effectID=19
            ),
        ),
        call(
            node_id=matter_node.node_id,
            endpoint_id=1,
            command=clusters.OnOff.Commands.On(),
        ),
    ]
    matter_client.send_device_command.reset_mock()

    # Report active built-in effect from device
    set_node_attribute(matter_node, 1, 291503119, 6, 19)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["effect"] == "sunset"

    # Activate effect together with brightness (uses MoveToLevelWithOnOff, no extra On)
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, "effect": "relax_white", "brightness": 128},
        blocking=True,
    )

    assert matter_client.send_device_command.call_args_list == [
        call(
            node_id=matter_node.node_id,
            endpoint_id=1,
            command=custom_clusters.AqaraLightingCluster.Commands.StartEffect(
                effectID=0
            ),
        ),
        call(
            node_id=matter_node.node_id,
            endpoint_id=1,
            command=clusters.LevelControl.Commands.MoveToLevelWithOnOff(
                level=128,
                transitionTime=0,
            ),
        ),
    ]
    matter_client.send_device_command.reset_mock()

    # Report custom effects from device
    set_node_attribute(
        matter_node,
        1,
        291503119,
        8,
        [{"0": 100, "1": "Party Mode"}],
    )
    set_node_attribute(matter_node, 1, 291503119, 6, 100)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert "Party Mode" in state.attributes["effect_list"]
    assert state.attributes["effect"] == "Party Mode"

    # Activate the custom effect
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, "effect": "Party Mode"},
        blocking=True,
    )

    assert matter_client.send_device_command.call_args_list == [
        call(
            node_id=matter_node.node_id,
            endpoint_id=1,
            command=custom_clusters.AqaraLightingCluster.Commands.StartEffect(
                effectID=100
            ),
        ),
        call(
            node_id=matter_node.node_id,
            endpoint_id=1,
            command=clusters.OnOff.Commands.On(),
        ),
    ]
    matter_client.send_device_command.reset_mock()

    # Clearing effect (e.g. after setting color) reports EFFECT_OFF
    set_node_attribute(matter_node, 1, 291503119, 6, None)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["effect"] == EFFECT_OFF

    # Passing EFFECT_OFF falls through to the color path (e.g. scene restoration)
    await hass.services.async_call(
        "light",
        "turn_on",
        {
            "entity_id": entity_id,
            "effect": EFFECT_OFF,
            "color_temp_kelvin": 4000,
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_args_list == [
        call(
            node_id=matter_node.node_id,
            endpoint_id=1,
            command=clusters.ColorControl.Commands.MoveToColorTemperature(
                colorTemperatureMireds=250,
                transitionTime=0,
                optionsMask=1,
                optionsOverride=1,
            ),
        ),
        call(
            node_id=matter_node.node_id,
            endpoint_id=1,
            command=clusters.OnOff.Commands.On(),
        ),
    ]
    matter_client.send_device_command.reset_mock()

    # Unknown effect raises ServiceValidationError
    with pytest.raises(ServiceValidationError, match="Invalid effect"):
        await hass.services.async_call(
            "light",
            "turn_on",
            {"entity_id": entity_id, "effect": "Nonexistent"},
            blocking=True,
        )
    assert matter_client.send_device_command.call_count == 0


@pytest.mark.parametrize("node_fixture", ["aqara_led_strip_t2"])
async def test_aqara_led_strip_t2_duplicate_effect_names(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test Aqara custom effect names colliding with built-in or other custom effects."""
    entity_id = "light.aqara_led_strip_t2"

    set_node_attribute(
        matter_node,
        1,
        291503119,
        8,
        [
            {"0": 100, "1": "sunset"},
            {"0": 101, "1": "Party Mode"},
            {"0": 102, "1": "Party Mode"},
        ],
    )
    set_node_attribute(matter_node, 1, 291503119, 6, 100)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert "sunset" in state.attributes["effect_list"]
    assert "sunset (100)" in state.attributes["effect_list"]
    assert "Party Mode" in state.attributes["effect_list"]
    assert "Party Mode (102)" in state.attributes["effect_list"]
    assert state.attributes["effect"] == "sunset (100)"

    # Built-in effect remains reachable under its original name
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, "effect": "sunset"},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args_list[0] == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=custom_clusters.AqaraLightingCluster.Commands.StartEffect(effectID=19),
    )
    matter_client.send_device_command.reset_mock()

    # Colliding custom effect is reachable under its disambiguated name
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, "effect": "sunset (100)"},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args_list[0] == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=custom_clusters.AqaraLightingCluster.Commands.StartEffect(effectID=100),
    )
    matter_client.send_device_command.reset_mock()

    # Reporting the built-in effect ID reports the built-in name
    set_node_attribute(matter_node, 1, 291503119, 6, 19)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["effect"] == "sunset"

    # Second duplicate custom effect is also selectable and reported distinctly
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": entity_id, "effect": "Party Mode (102)"},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args_list[0] == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=custom_clusters.AqaraLightingCluster.Commands.StartEffect(effectID=102),
    )

    set_node_attribute(matter_node, 1, 291503119, 6, 102)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["effect"] == "Party Mode (102)"
