"""Test Matter Event entities."""

from typing import Any
from unittest.mock import MagicMock

from matter_server.client.models.node import MatterNode
from matter_server.common.models import EventType, MatterNodeEvent
import pytest
from pytest_homeassistant.common import async_capture_events
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.event import (
    EventEntityCapabilityAttribute,
    EventEntityStateAttribute,
)
from homeassistant.const import EVENT_STATE_CHANGED, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .common import (
    set_node_attribute_and_notify,
    setup_integration_with_node_fixture,
    snapshot_matter_entities,
    trigger_subscription_callback,
)


async def trigger_switch_event(
    hass: HomeAssistant,
    matter_client: MagicMock,
    node: MatterNode,
    event_id: int,
    data: dict[str, Any] | None = None,
    endpoint_id: int = 1,
    cluster_id: int = 59,
    event_number: int = 0,
) -> None:
    """Trigger a Switch cluster event on the given node."""
    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.NODE_EVENT,
        MatterNodeEvent(
            node_id=node.node_id,
            endpoint_id=endpoint_id,
            cluster_id=cluster_id,
            event_id=event_id,
            event_number=event_number,
            priority=1,
            timestamp=0,
            timestamp_type=0,
            data=data,
        ),
    )


@pytest.fixture
def platform() -> Platform:
    """Return the platform under test."""
    return Platform.EVENT


@pytest.mark.usefixtures("matter_devices")
async def test_events(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test events."""
    snapshot_matter_entities(hass, entity_registry, snapshot, Platform.EVENT)


@pytest.mark.parametrize("node_fixture", ["mock_generic_switch"])
async def test_generic_switch_node(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test event entity for a GenericSwitch node."""
    state = hass.states.get("event.mock_generic_switch_button")
    assert state
    assert state.state == "unknown"
    assert state.name == "Mock Generic Switch Button"
    # check event_types from featuremap 14 (0b1110)
    assert state.attributes[EventEntityCapabilityAttribute.EVENT_TYPES] == [
        "press_start",
        "press_end",
        "long_press_start",
        "long_press_end",
    ]
    # trigger firing an InitialPress event from the device
    await trigger_switch_event(hass, matter_client, matter_node, 1, {"newPosition": 1})
    state = hass.states.get("event.mock_generic_switch_button")
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "press_start"
    # the raw Matter event data is not passed on
    assert "newPosition" not in state.attributes
    # trigger firing a ShortRelease event from the device
    await trigger_switch_event(hass, matter_client, matter_node, 3)
    state = hass.states.get("event.mock_generic_switch_button")
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "press_end"
    # trigger firing LongPress and LongRelease events from the device
    await trigger_switch_event(hass, matter_client, matter_node, 2)
    state = hass.states.get("event.mock_generic_switch_button")
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "long_press_start"
    await trigger_switch_event(hass, matter_client, matter_node, 4)
    state = hass.states.get("event.mock_generic_switch_button")
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "long_press_end"
    # event types are recomputed when the feature map changes,
    # here multi press support is added (featuremap 30)
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=59,
        attribute_id=65532,
        value=30,
    )
    state = hass.states.get("event.mock_generic_switch_button")
    assert state.attributes[EventEntityCapabilityAttribute.EVENT_TYPES] == [
        "press_start",
        "press_end",
        "long_press_start",
        "long_press_end",
        "single_press",
        "multi_press",
    ]


@pytest.mark.parametrize("node_fixture", ["mock_generic_switch"])
async def test_legacy_event_entity_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_node: MatterNode,
) -> None:
    """Test the legacy event entity is registered but disabled by default."""
    assert hass.states.get("event.mock_generic_switch_button_deprecated") is None
    entity_entry = entity_registry.async_get(
        "event.mock_generic_switch_button_deprecated"
    )
    assert entity_entry
    assert entity_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert entity_entry.unique_id.endswith("-GenericSwitch-59-1")
    assert entity_entry.original_name == "Button (deprecated)"


@pytest.mark.parametrize(
    (
        "node_fixture",
        "entity_id",
        "expected_event_types",
        "event_id",
        "event_data",
        "expected_event_type",
    ),
    [
        pytest.param(
            "mock_generic_switch",
            "event.mock_generic_switch_button_deprecated",
            ["initial_press", "short_release", "long_press", "long_release"],
            1,
            None,
            "initial_press",
            id="momentary",
        ),
        pytest.param(
            "mock_generic_switch_multi",
            "event.mock_generic_switch_button_deprecated_1",
            ["multi_press_1", "multi_press_2", "long_press", "long_release"],
            6,
            {"totalNumberOfPressesCounted": 2},
            "multi_press_2",
            id="multi_press",
        ),
    ],
)
async def test_legacy_event_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    expected_event_types: list[str],
    event_id: int,
    event_data: dict[str, Any] | None,
    expected_event_type: str,
) -> None:
    """Test the legacy event entity still works when enabled."""
    entity_registry.async_update_entity(entity_id, disabled_by=None)
    config_entry = hass.config_entries.async_entries("matter")[0]
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert (
        state.attributes[EventEntityCapabilityAttribute.EVENT_TYPES]
        == expected_event_types
    )
    # trigger firing an event from the device
    await trigger_switch_event(hass, matter_client, matter_node, event_id, event_data)
    state = hass.states.get(entity_id)
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == expected_event_type
    # the new entity must not change the shared event data
    assert EventEntityStateAttribute.PRESS_COUNT not in state.attributes
    for key, value in (event_data or {}).items():
        assert state.attributes[key] == value


@pytest.mark.parametrize("node_fixture", ["mock_generic_switch"])
async def test_generic_switch_unknown_event(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test both event entities ignore an event id that is not a switch event."""
    entity_id = "event.mock_generic_switch_button"
    legacy_entity_id = "event.mock_generic_switch_button_deprecated"
    entity_registry.async_update_entity(legacy_entity_id, disabled_by=None)
    config_entry = hass.config_entries.async_entries("matter")[0]
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()

    await trigger_switch_event(hass, matter_client, matter_node, 1)
    state = hass.states.get(entity_id)
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "press_start"
    legacy_state = hass.states.get(legacy_entity_id)
    assert (
        legacy_state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "initial_press"
    )

    # an event id outside of the switch event id space
    await trigger_switch_event(hass, matter_client, matter_node, 7)
    assert hass.states.get(entity_id) == state
    assert hass.states.get(legacy_entity_id) == legacy_state

    # an event id that another cluster on the same endpoint uses, here the
    # door lock LockOperation event, which shares its id with a long press
    await trigger_switch_event(hass, matter_client, matter_node, 2, cluster_id=257)
    assert hass.states.get(entity_id) == state
    assert hass.states.get(legacy_entity_id) == legacy_state


@pytest.mark.parametrize("node_fixture", ["mock_generic_switch_multi"])
async def test_generic_switch_multi_node(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test event entity for a GenericSwitch node with multiple buttons."""
    state_button_1 = hass.states.get("event.mock_generic_switch_button_1")
    assert state_button_1
    assert state_button_1.state == "unknown"
    # name should be 'DeviceName Button (1)'
    assert state_button_1.name == "Mock Generic Switch Button (1)"
    # check event_types from featuremap 30 (0b11110)
    assert state_button_1.attributes[EventEntityCapabilityAttribute.EVENT_TYPES] == [
        "press_start",
        "press_end",
        "long_press_start",
        "long_press_end",
        "single_press",
        "multi_press",
    ]
    # check button 2
    state_button_2 = hass.states.get("event.mock_generic_switch_button_fancy_button")
    assert state_button_2
    assert state_button_2.state == "unknown"
    # name should be 'DeviceName Button (Fancy Button)' due to
    # ha_entitylabel 'Fancy Button'
    assert state_button_2.name == "Mock Generic Switch Button (Fancy Button)"

    # a MultiPressOngoing event from the device is ignored
    await trigger_switch_event(
        hass, matter_client, matter_node, 5, {"currentNumberOfPressesCounted": 2}
    )
    state = hass.states.get("event.mock_generic_switch_button_1")
    assert state.state == "unknown"

    # trigger firing a MultiPressComplete event from the device,
    # the count is not capped at 8 like the legacy event types
    await trigger_switch_event(
        hass,
        matter_client,
        matter_node,
        6,
        {"previousPosition": 1, "totalNumberOfPressesCounted": 10},
    )
    state = hass.states.get("event.mock_generic_switch_button_1")
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "multi_press"
    assert state.attributes[EventEntityStateAttribute.PRESS_COUNT] == 10
    # the raw Matter event data is not passed on
    assert "totalNumberOfPressesCounted" not in state.attributes
    assert "previousPosition" not in state.attributes

    # a MultiPressComplete event with a single press is a single_press
    await trigger_switch_event(
        hass, matter_client, matter_node, 6, {"totalNumberOfPressesCounted": 1}
    )
    state = hass.states.get("event.mock_generic_switch_button_1")
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "single_press"
    assert EventEntityStateAttribute.PRESS_COUNT not in state.attributes
    assert "totalNumberOfPressesCounted" not in state.attributes
    last_changed = state.last_changed

    # a MultiPressComplete event for an aborted sequence is ignored
    await trigger_switch_event(
        hass, matter_client, matter_node, 6, {"totalNumberOfPressesCounted": 0}
    )
    # a MultiPressComplete event without a count is ignored as well
    await trigger_switch_event(hass, matter_client, matter_node, 6)
    state = hass.states.get("event.mock_generic_switch_button_1")
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "single_press"
    assert state.last_changed == last_changed


@pytest.mark.parametrize("node_fixture", ["mock_generic_switch"])
@pytest.mark.parametrize("attributes", [{"1/59/65532": 2}])
async def test_momentary_switch_without_release(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test event entity for a momentary switch without release support."""
    state = hass.states.get("event.mock_generic_switch_button")
    assert state
    # a switch with featuremap 2 (0b10) only emits InitialPress,
    # which is sent when the button goes down
    assert state.attributes[EventEntityCapabilityAttribute.EVENT_TYPES] == [
        "press_start"
    ]
    # trigger firing an InitialPress event from the device
    await trigger_switch_event(hass, matter_client, matter_node, 1)
    state = hass.states.get("event.mock_generic_switch_button")
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "press_start"


@pytest.mark.parametrize("node_fixture", ["mock_latching_switch"])
async def test_latching_switch_node(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test a latching switch keeps the legacy event entity as its only one."""
    # the entity is not deprecated here, so it is enabled and not renamed
    assert [
        (entry.entity_id, entry.disabled_by, entry.original_name)
        for entry in entity_registry.entities.values()
        if entry.domain == Platform.EVENT
    ] == [("event.mock_latching_switch_button", None, "Button")]
    entry = entity_registry.async_get("event.mock_latching_switch_button")
    assert entry.unique_id.endswith("-GenericSwitch-59-1")
    state = hass.states.get("event.mock_latching_switch_button")
    assert state
    assert state.state == "unknown"
    # check event_types from featuremap 1 (0b1)
    assert state.attributes[EventEntityCapabilityAttribute.EVENT_TYPES] == [
        "switch_latched"
    ]
    # trigger firing a SwitchLatched event from the device
    await trigger_switch_event(hass, matter_client, matter_node, 0, {"newPosition": 1})
    state = hass.states.get("event.mock_latching_switch_button")
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "switch_latched"
    assert state.attributes["newPosition"] == 1


@pytest.mark.parametrize(
    ("node_fixture", "unique_id", "expected_name", "expected_new_entity_ids"),
    [
        pytest.param(
            "mock_generic_switch",
            "00000000000004D2-0000000000000013-MatterNodeDevice-1-GenericSwitch-59-1",
            "Button (deprecated)",
            ["event.mock_generic_switch_button"],
            id="momentary",
        ),
        pytest.param(
            "mock_latching_switch",
            "00000000000004D2-000000000000016E-MatterNodeDevice-1-GenericSwitch-59-1",
            "Button",
            [],
            id="latching",
        ),
    ],
)
async def test_upgrade_existing_event_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    node_fixture: str,
    unique_id: str,
    expected_name: str,
    expected_new_entity_ids: list[str],
) -> None:
    """Test an event entity from before the standard button event entity is kept."""
    entity_registry.async_get_or_create(
        Platform.EVENT, "matter", unique_id, suggested_object_id="existing"
    )
    await setup_integration_with_node_fixture(hass, node_fixture, matter_client)

    entry = entity_registry.async_get("event.existing")
    assert entry.unique_id == unique_id
    assert entry.disabled_by is None
    assert entry.original_name == expected_name
    assert hass.states.get("event.existing")
    assert [
        entity_id
        for entity_id in hass.states.async_entity_ids("event")
        if entity_id != "event.existing"
    ] == expected_new_entity_ids


@pytest.mark.parametrize("node_fixture", ["mock_action_switch"])
async def test_action_switch_node(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test event entity for an action switch node."""
    state = hass.states.get("event.mock_action_switch_button")
    assert state
    assert state.state == "unknown"
    # check event_types from featuremap 58 (0b111010):
    # an action switch does not emit ShortRelease and MultiPressOngoing events,
    # and it sends InitialPress only once per multi-press sequence
    assert state.attributes[EventEntityCapabilityAttribute.EVENT_TYPES] == [
        "long_press_start",
        "long_press_end",
        "single_press",
        "multi_press",
        "initial_press",
    ]
    # an InitialPress event is passed on as the Matter-specific initial_press
    await trigger_switch_event(hass, matter_client, matter_node, 1)
    state = hass.states.get("event.mock_action_switch_button")
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "initial_press"
    last_changed = state.last_changed
    # a ShortRelease event from the device should be ignored
    await trigger_switch_event(hass, matter_client, matter_node, 3)
    # a MultiPressOngoing event from the device should be ignored
    await trigger_switch_event(
        hass, matter_client, matter_node, 5, {"currentNumberOfPressesCounted": 2}
    )
    # an unknown event id from the device should be ignored
    await trigger_switch_event(hass, matter_client, matter_node, 7)
    # an event from another cluster should be ignored
    await trigger_switch_event(hass, matter_client, matter_node, 1, cluster_id=8)
    state = hass.states.get("event.mock_action_switch_button")
    assert state.last_changed == last_changed
    # trigger firing a MultiPressComplete event from the device
    await trigger_switch_event(
        hass, matter_client, matter_node, 6, {"totalNumberOfPressesCounted": 4}
    )
    state = hass.states.get("event.mock_action_switch_button")
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "multi_press"
    assert state.attributes[EventEntityStateAttribute.PRESS_COUNT] == 4


@pytest.mark.parametrize("node_fixture", ["ikea_scroll_wheel"])
async def test_scroll_wheel_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test the event entities of a scroll wheel's rotary and button endpoints."""
    entries = {
        entry.unique_id.split("-MatterNodeDevice-", 1)[1]: entry
        for entry in er.async_entries_for_config_entry(
            entity_registry,
            hass.config_entries.async_entries("matter")[0].entry_id,
        )
        if entry.domain == "event"
    }
    # each layer gets a rotary entity on its clockwise (Switches.Up) endpoint,
    # which also covers the counter-clockwise (Switches.Down) endpoint
    for up_endpoint_id, down_endpoint_id in ((1, 2), (4, 5), (7, 8)):
        rotary = entries[f"{up_endpoint_id}-GenericSwitchRotary-59-1"]
        assert rotary.disabled_by is None
        assert rotary.original_device_class is None
        assert f"{down_endpoint_id}-GenericSwitchRotary-59-1" not in entries
    # the rotary endpoints get no standard button entity,
    # and their legacy entity is deprecated
    for endpoint_id in (1, 2, 4, 5, 7, 8):
        assert f"{endpoint_id}-GenericSwitchButton-59-1" not in entries
        legacy = entries[f"{endpoint_id}-GenericSwitch-59-1"]
        assert legacy.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        assert legacy.translation_key == "button_deprecated"
    # the push button endpoints get the standard button entity
    # and the deprecated legacy entity, but no rotary entity
    for endpoint_id in (3, 6, 9):
        assert entries[f"{endpoint_id}-GenericSwitchButton-59-1"].disabled_by is None
        legacy = entries[f"{endpoint_id}-GenericSwitch-59-1"]
        assert legacy.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        assert f"{endpoint_id}-GenericSwitchRotary-59-1" not in entries

    # the push button endpoint maps multi-presses to the standard types
    entity_id = entries["3-GenericSwitchButton-59-1"].entity_id
    await trigger_switch_event(
        hass,
        matter_client,
        matter_node,
        6,
        {"totalNumberOfPressesCounted": 3},
        endpoint_id=3,
    )
    state = hass.states.get(entity_id)
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "multi_press"
    assert state.attributes[EventEntityStateAttribute.PRESS_COUNT] == 3


@pytest.mark.parametrize("node_fixture", ["ikea_scroll_wheel"])
async def test_scroll_wheel_rotation(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test the rotary entity reports the steps turned since the last report."""
    entity_id = "event.bilresa_scroll_wheel_rotary_1"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "unknown"
    assert state.name == "BILRESA scroll wheel Rotary (1)"
    assert state.attributes[EventEntityCapabilityAttribute.EVENT_TYPES] == ["rotation"]
    other_layer_entity_id = "event.bilresa_scroll_wheel_rotary_4"
    state_changes = async_capture_events(hass, EVENT_STATE_CHANGED)
    event_number = 100

    async def send(
        endpoint_id: int,
        event_id: int,
        data: dict[str, Any] | None = None,
        *,
        replay: int | None = None,
    ) -> None:
        """Send a new event, or replay the event number sent that many events ago."""
        nonlocal event_number
        if replay is None:
            event_number += 1
        await trigger_switch_event(
            hass,
            matter_client,
            matter_node,
            event_id,
            data,
            endpoint_id=endpoint_id,
            event_number=event_number - (replay or 0),
        )

    def rotations(entity: str = entity_id) -> list[tuple[str, int]]:
        """Return the rotations of an entity reported since the last call."""
        result = []
        for event in [e for e in state_changes if e.data["entity_id"] == entity]:
            state_changes.remove(event)
            new_state = event.data["new_state"]
            assert (
                new_state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "rotation"
            )
            result.append(
                (new_state.attributes["direction"], new_state.attributes["steps"])
            )
        return result

    # a one-detent turn is reported right away by InitialPress,
    # and MultiPressComplete adds no steps
    await send(1, 1)
    assert rotations() == [("clockwise", 1)]
    await send(1, 3)
    await send(1, 6, {"totalNumberOfPressesCounted": 1})
    assert rotations() == []

    # a full turn as sent by a real device: only the first InitialPress of
    # a sequence is a step, the later ones are part of the next running count
    await send(1, 1)
    await send(1, 3)
    await send(1, 1)
    await send(1, 5, {"currentNumberOfPressesCounted": 12})
    await send(1, 3)
    await send(1, 1)
    await send(1, 5, {"currentNumberOfPressesCounted": 18})
    await send(1, 3)
    await send(1, 6, {"totalNumberOfPressesCounted": 18})
    assert rotations() == [("clockwise", 1), ("clockwise", 11), ("clockwise", 6)]

    # a longer turn: each report carries the running count of the sequence,
    # the entity reports the steps since the previous report of that endpoint,
    # and the completion after the wheel stopped adds no steps
    await send(1, 1)
    await send(2, 1)
    await send(1, 5, {"currentNumberOfPressesCounted": 3})
    await send(2, 5, {"currentNumberOfPressesCounted": 2})
    await send(1, 5, {"currentNumberOfPressesCounted": 7})
    await send(2, 5, {"currentNumberOfPressesCounted": 5})
    await send(1, 6, {"totalNumberOfPressesCounted": 7})
    await send(2, 6, {"totalNumberOfPressesCounted": 6})
    assert rotations() == [
        ("clockwise", 1),
        ("counter_clockwise", 1),
        ("clockwise", 2),
        ("counter_clockwise", 1),
        ("clockwise", 4),
        ("counter_clockwise", 3),
        ("counter_clockwise", 1),
    ]

    # the device starts a new sequence once MultiPressMax is reached
    # while the wheel keeps turning, here with the InitialPress events missed
    await send(2, 5, {"currentNumberOfPressesCounted": 16})
    await send(2, 6, {"totalNumberOfPressesCounted": 18})
    await send(2, 5, {"currentNumberOfPressesCounted": 3})
    await send(2, 6, {"totalNumberOfPressesCounted": 4})
    assert rotations() == [
        ("counter_clockwise", 16),
        ("counter_clockwise", 2),
        ("counter_clockwise", 3),
        ("counter_clockwise", 1),
    ]

    # a new sequence after a missed completion is reported in full,
    # with the first detent as part of the first running count
    await send(1, 5, {"currentNumberOfPressesCounted": 9})
    await send(1, 1)
    await send(1, 5, {"currentNumberOfPressesCounted": 2})
    await send(1, 6, {"totalNumberOfPressesCounted": 4})
    assert rotations() == [("clockwise", 9), ("clockwise", 2), ("clockwise", 2)]
    await send(1, 5, {"currentNumberOfPressesCounted": 2})
    await send(1, 5, {"currentNumberOfPressesCounted": 2})
    await send(1, 6, {"totalNumberOfPressesCounted": 2})
    assert rotations() == [("clockwise", 2), ("clockwise", 2)]

    # events replayed after a resubscription (known event numbers) are ignored,
    # as is the end of an aborted sequence or one without a count
    await send(1, 5, {"currentNumberOfPressesCounted": 5})
    await send(1, 6, {"totalNumberOfPressesCounted": 5})
    await send(1, 5, {"currentNumberOfPressesCounted": 5}, replay=1)
    await send(1, 6, {"totalNumberOfPressesCounted": 5}, replay=0)
    await send(1, 6, {"totalNumberOfPressesCounted": 0})
    await send(1, 6)
    assert rotations() == [("clockwise", 5)]
    for data in ({"totalNumberOfPressesCounted": 0}, None):
        await send(1, 1)
        await send(1, 6, data)
        await send(1, 1, replay=1)
        await send(1, 1, replay=0)
        assert rotations() == [("clockwise", 1)]
    await send(1, 5, {"currentNumberOfPressesCounted": 2})
    assert rotations() == [("clockwise", 2)]

    # events of another layer's endpoints are handled by that layer's entity
    await send(4, 6, {"totalNumberOfPressesCounted": 5})
    await send(5, 6, {"totalNumberOfPressesCounted": 2})
    assert rotations() == []
    assert rotations(other_layer_entity_id) == [
        ("clockwise", 5),
        ("counter_clockwise", 2),
    ]
    assert not state_changes


def _tag(tag: int, label: str | None = None, namespace: int = 67) -> dict[str, Any]:
    """Return a raw semantic tag struct, of the Switches namespace by default."""
    return {"0": None, "1": namespace, "2": tag, "3": label}


COLUMN_1 = _tag(6, "1", namespace=8)
SWITCH_UP, SWITCH_DOWN = _tag(3), _tag(4)
ROTARY = _tag(8, "rotary")


@pytest.mark.parametrize("node_fixture", ["ikea_scroll_wheel"])
@pytest.mark.parametrize(
    ("attributes", "down_endpoint_ids", "down_entity_ids"),
    [
        pytest.param(
            # endpoint 4 is a second clockwise endpoint of the first layer
            {"4/29/4": [COLUMN_1, SWITCH_UP, ROTARY]},
            [2],
            [],
            id="two_up_endpoints",
        ),
        pytest.param(
            # endpoint 5 is a second counter-clockwise endpoint of the first layer
            {"5/29/4": [COLUMN_1, SWITCH_DOWN, ROTARY]},
            [2, 5],
            [],
            id="two_down_endpoints",
        ),
        pytest.param(
            # the push button of the first layer is no rotary endpoint
            {"3/29/4": [COLUMN_1, SWITCH_UP, SWITCH_DOWN, _tag(8, "button")]},
            [2],
            ["event.bilresa_scroll_wheel_rotary_1"],
            id="up_and_down_button",
        ),
    ],
)
async def test_scroll_wheel_pairing(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    down_endpoint_ids: list[int],
    down_entity_ids: list[str],
) -> None:
    """Test the counter-clockwise endpoint is only paired if it is unambiguous."""
    state_changes = async_capture_events(hass, EVENT_STATE_CHANGED)
    # the counter-clockwise endpoints of the first layer
    for event_number, endpoint_id in enumerate(down_endpoint_ids, start=1):
        await trigger_switch_event(
            hass,
            matter_client,
            matter_node,
            6,
            {"totalNumberOfPressesCounted": 2},
            endpoint_id=endpoint_id,
            event_number=event_number,
        )
    assert [event.data["entity_id"] for event in state_changes] == down_entity_ids
    state_changes.clear()
    # the clockwise endpoint of the first layer always works
    await trigger_switch_event(
        hass,
        matter_client,
        matter_node,
        6,
        {"totalNumberOfPressesCounted": 2},
        endpoint_id=1,
        event_number=10,
    )
    assert [event.data["entity_id"] for event in state_changes] == [
        "event.bilresa_scroll_wheel_rotary_1"
    ]


@pytest.mark.parametrize("node_fixture", ["ikea_scroll_wheel"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            # two bridged wheels, both with a layer labeled "1"
            "0/29/3": [*range(1, 12)],
            "10/29/0": [{"0": 19, "1": 3}],
            "10/29/3": [1, 2, 3],
            "10/57/17": True,
            "11/29/0": [{"0": 19, "1": 3}],
            "11/29/3": [4, 5, 6],
            "11/57/17": True,
            "4/29/4": [COLUMN_1, SWITCH_UP, ROTARY],
            "5/29/4": [COLUMN_1, SWITCH_DOWN, ROTARY],
        }
    ],
)
async def test_bridged_scroll_wheels_pairing(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test the endpoints of bridged scroll wheels are paired per device."""
    state_changes = async_capture_events(hass, EVENT_STATE_CHANGED)
    for event_number, (down_endpoint_id, up_endpoint_id) in enumerate(
        ((2, 1), (5, 4)), start=1
    ):
        await trigger_switch_event(
            hass,
            matter_client,
            matter_node,
            6,
            {"totalNumberOfPressesCounted": 2},
            endpoint_id=down_endpoint_id,
            event_number=event_number,
        )
        assert len(state_changes) == 1
        entity_id = state_changes.pop().data["entity_id"]
        state = hass.states.get(entity_id)
        assert state.attributes["direction"] == "counter_clockwise"
        entry = entity_registry.async_get(entity_id)
        assert entry
        assert entry.unique_id.endswith(f"-{up_endpoint_id}-GenericSwitchRotary-59-1")


@pytest.mark.parametrize("node_fixture", ["ikea_scroll_wheel"])
@pytest.mark.parametrize(
    ("attributes", "is_rotary"),
    [
        pytest.param(
            {
                "1/29/4": [
                    {"0": None, "1": 67, "2": 3},
                    {"0": None, "1": 67, "2": 8, "3": "Rotary"},
                ]
            },
            True,
            id="label_in_other_case",
        ),
        pytest.param(
            {
                "1/29/4": [
                    {"0": None, "1": 67, "2": 3},
                    {"0": None, "1": 67, "2": 8, "3": "dial"},
                ]
            },
            False,
            id="other_label",
        ),
        pytest.param(
            {
                "1/29/4": [
                    {"0": None, "1": 67, "2": 3},
                    {"0": None, "1": 67, "2": 8, "3": None},
                ]
            },
            False,
            id="no_label",
        ),
        # the "rotary" tag, but in a namespace of the manufacturer
        pytest.param(
            {
                "1/29/4": [
                    {"0": None, "1": 67, "2": 3},
                    {"0": 4476, "1": 67, "2": 8, "3": "rotary"},
                ]
            },
            False,
            id="manufacturer_specific",
        ),
    ],
)
async def test_rotary_tag(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_node: MatterNode,
    is_rotary: bool,
) -> None:
    """Test which semantic tags mark an endpoint as rotary."""
    entries = {
        entry.unique_id.split("-MatterNodeDevice-", 1)[1]: entry
        for entry in er.async_entries_for_config_entry(
            entity_registry,
            hass.config_entries.async_entries("matter")[0].entry_id,
        )
        if entry.domain == "event"
    }
    assert ("1-GenericSwitchRotary-59-1" in entries) is is_rotary
    assert ("1-GenericSwitchButton-59-1" not in entries) is is_rotary
    # the other rotary endpoints keep their tag
    assert "2-GenericSwitchButton-59-1" not in entries
    assert "4-GenericSwitchRotary-59-1" in entries


@pytest.mark.parametrize(
    ("node_fixture", "entity_id", "events"),
    [
        pytest.param(
            "mock_doorbell",
            "event.mock_doorbell_doorbell",
            # ShortRelease
            [(3, None)],
            id="momentary",
        ),
        pytest.param(
            "mock_doorbell_multi_press",
            "event.mock_multi_press_doorbell_doorbell",
            # ShortRelease, MultiPressComplete
            [(3, None), (6, {"totalNumberOfPressesCounted": 1})],
            id="multi_press",
        ),
    ],
)
async def test_doorbell_ring(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    events: list[tuple[int, dict[str, int] | None]],
) -> None:
    """Test only the InitialPress of the doorbell endpoint fires a ring event."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "unknown"
    assert state.attributes[EventEntityCapabilityAttribute.EVENT_TYPES] == ["ring"]

    # an InitialPress of another endpoint or cluster must not ring
    await trigger_switch_event(hass, matter_client, matter_node, 1, endpoint_id=2)
    await trigger_switch_event(hass, matter_client, matter_node, 1, cluster_id=6)
    assert hass.states.get(entity_id).state == "unknown"

    await trigger_switch_event(hass, matter_client, matter_node, 1)
    state = hass.states.get(entity_id)
    assert state.state != "unknown"
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "ring"
    ring_state = state.state

    for event_id, data in events:
        await trigger_switch_event(hass, matter_client, matter_node, event_id, data)

    # the other events of the press must not trigger another ring
    assert hass.states.get(entity_id).state == ring_state


@pytest.mark.parametrize("node_fixture", ["mock_doorbell_multi_press"])
async def test_doorbell_with_generic_switch_device_type(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_node: MatterNode,
) -> None:
    """Test a doorbell also listing Generic Switch gets only the doorbell entity."""
    assert [
        entry.entity_id
        for entry in entity_registry.entities.values()
        if entry.domain == Platform.EVENT
    ] == ["event.mock_multi_press_doorbell_doorbell"]


@pytest.mark.parametrize("node_fixture", ["mock_doorbell"])
@pytest.mark.parametrize(
    ("attributes", "entity_ids"),
    [
        pytest.param(
            {"1/29/0": [{"0": 321, "1": 1}]},
            ["event.mock_doorbell_doorbell"],
            id="audio_doorbell",
        ),
        pytest.param(
            {"1/29/0": [{"0": 321, "1": 1}, {"0": 328, "1": 1}]},
            ["event.mock_doorbell_doorbell"],
            id="audio_doorbell_and_doorbell",
        ),
        pytest.param(
            {"1/29/0": [{"0": 321, "1": 1}, {"0": 15, "1": 3}]},
            ["event.mock_doorbell_doorbell"],
            id="audio_doorbell_and_generic_switch",
        ),
        pytest.param(
            {"1/29/0": [{"0": 323, "1": 1}]},
            ["event.mock_doorbell_doorbell"],
            id="video_doorbell",
        ),
        pytest.param(
            {"1/29/0": [{"0": 323, "1": 1}, {"0": 15, "1": 3}]},
            ["event.mock_doorbell_doorbell"],
            id="video_doorbell_and_generic_switch",
        ),
        pytest.param(
            # LatchingSwitch only, so no InitialPress to ring on
            {"1/29/0": [{"0": 321, "1": 1}], "1/59/65532": 1},
            [],
            id="audio_doorbell_latching_switch",
        ),
        pytest.param(
            # Cannot ring, so the Generic Switch entity must remain
            {
                "1/29/0": [{"0": 321, "1": 1}, {"0": 15, "1": 3}],
                "1/59/65532": 1,
            },
            ["event.mock_doorbell_button"],
            id="audio_doorbell_and_generic_switch_latching",
        ),
    ],
)
async def test_camera_doorbell(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_node: MatterNode,
    entity_ids: list[str],
) -> None:
    """Test the event entity of an Audio or Video Doorbell depends on its switch type."""
    assert [
        entry.entity_id
        for entry in entity_registry.entities.values()
        if entry.domain == Platform.EVENT
    ] == entity_ids
