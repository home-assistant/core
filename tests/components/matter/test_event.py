"""Test Matter Event entities."""

from unittest.mock import MagicMock

from matter_server.client.models.node import MatterNode
from matter_server.common.models import EventType, MatterNodeEvent
import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.event import (
    EventEntityCapabilityAttribute,
    EventEntityStateAttribute,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .common import snapshot_matter_entities, trigger_subscription_callback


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
        "initial_press",
        "short_release",
        "long_press",
        "long_release",
    ]
    # trigger firing a new event from the device
    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.NODE_EVENT,
        MatterNodeEvent(
            node_id=matter_node.node_id,
            endpoint_id=1,
            cluster_id=59,
            event_id=1,
            event_number=0,
            priority=1,
            timestamp=0,
            timestamp_type=0,
            data=None,
        ),
    )
    state = hass.states.get("event.mock_generic_switch_button")
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "initial_press"


@pytest.mark.parametrize("node_fixture", ["mock_generic_switch_multi"])
async def test_generic_switch_multi_node(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test event entity for a GenericSwitch node with multiple buttons."""
    state_button_1 = hass.states.get("event.mock_generic_switch_button_lights")
    assert state_button_1
    assert state_button_1.state == "unknown"
    # name should be 'DeviceName Button (Lights)' due to UserLabel 'Lights'
    assert state_button_1.name == "Mock Generic Switch Button (Lights)"
    # check event_types from featuremap 30 (0b11110) and MultiPressMax unset (default 2)
    assert state_button_1.attributes[EventEntityCapabilityAttribute.EVENT_TYPES] == [
        "multi_press_1",
        "multi_press_2",
        "long_press",
        "long_release",
    ]
    # check button 2
    state_button_2 = hass.states.get("event.mock_generic_switch_button_blinds_up")
    assert state_button_2
    assert state_button_2.state == "unknown"
    # name should be 'DeviceName Button (Blinds up)' due to UserLabel 'Blinds up',
    # which wins over the ha_entitylabel FixedLabel 'Fancy Button'
    assert state_button_2.name == "Mock Generic Switch Button (Blinds up)"
    # check event_types from featuremap 30 (0b11110) and MultiPressMax 4
    assert state_button_2.attributes[EventEntityCapabilityAttribute.EVENT_TYPES] == [
        "multi_press_1",
        "multi_press_2",
        "multi_press_3",
        "multi_press_4",
        "long_press",
        "long_release",
    ]

    # trigger firing a multi press event
    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.NODE_EVENT,
        MatterNodeEvent(
            node_id=matter_node.node_id,
            endpoint_id=1,
            cluster_id=59,
            event_id=6,
            event_number=0,
            priority=1,
            timestamp=0,
            timestamp_type=0,
            data={"totalNumberOfPressesCounted": 2},
        ),
    )
    state = hass.states.get("event.mock_generic_switch_button_lights")
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "multi_press_2"


@pytest.mark.parametrize("node_fixture", ["mock_generic_switch_multi"])
@pytest.mark.parametrize(
    ("attributes", "expected_names"),
    [
        pytest.param(
            {
                "0/40/2": 4660,
                "0/40/4": 1,
                "1/65/0": [{"0": "Label", "1": "Lights"}],
                "2/65/0": [{"0": "label", "1": "All off"}],
            },
            {
                "event.mock_generic_switch_button_lights": (
                    "Mock Generic Switch Button (Lights)"
                ),
                "event.mock_generic_switch_button_all_off": (
                    "Mock Generic Switch Button (All off)"
                ),
            },
            id="user_label_any_vendor",
        ),
        pytest.param(
            {
                "0/40/2": 4660,
                "0/40/4": 1,
                "1/64/0": [{"0": "Label", "1": "Lights"}],
                "1/65/0": [{"0": "Name", "1": "Lights"}],
                "2/64/0": [],
                "2/65/0": [],
            },
            {
                "event.mock_generic_switch_button_1": (
                    "Mock Generic Switch Button (1)"
                ),
                "event.mock_generic_switch_button_2": (
                    "Mock Generic Switch Button (2)"
                ),
            },
            id="fixed_label_or_other_user_label_ignored",
        ),
        pytest.param(
            {"2/65/0": []},
            {
                "event.mock_generic_switch_button_fancy_button": (
                    "Mock Generic Switch Button (Fancy Button)"
                ),
            },
            id="vendor_fixed_label_without_user_label",
        ),
    ],
)
@pytest.mark.usefixtures("matter_node")
async def test_generic_switch_user_label(
    hass: HomeAssistant,
    expected_names: dict[str, str],
) -> None:
    """Test a UserLabel Label entry names the endpoint's entities."""
    for entity_id, name in expected_names.items():
        state = hass.states.get(entity_id)
        assert state
        assert state.name == name


@pytest.mark.parametrize("node_fixture", ["mock_generic_switch"])
async def test_generic_switch_unknown_event(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test an event id that is not a switch event is ignored."""
    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.NODE_EVENT,
        MatterNodeEvent(
            node_id=matter_node.node_id,
            endpoint_id=1,
            cluster_id=59,
            event_id=1,
            event_number=0,
            priority=1,
            timestamp=0,
            timestamp_type=0,
            data=None,
        ),
    )
    state = hass.states.get("event.mock_generic_switch_button")
    last_event = state.state

    # an event id outside of the switch event id space
    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.NODE_EVENT,
        MatterNodeEvent(
            node_id=matter_node.node_id,
            endpoint_id=1,
            cluster_id=59,
            event_id=7,
            event_number=0,
            priority=1,
            timestamp=0,
            timestamp_type=0,
            data=None,
        ),
    )

    state = hass.states.get("event.mock_generic_switch_button")
    assert state.state == last_event
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "initial_press"

    # an event id that another cluster on the same endpoint uses, here the
    # door lock LockOperation event, which shares its id with a long press
    await trigger_subscription_callback(
        hass,
        matter_client,
        EventType.NODE_EVENT,
        MatterNodeEvent(
            node_id=matter_node.node_id,
            endpoint_id=1,
            cluster_id=257,
            event_id=2,
            event_number=0,
            priority=1,
            timestamp=0,
            timestamp_type=0,
            data=None,
        ),
    )

    state = hass.states.get("event.mock_generic_switch_button")
    assert state.state == last_event
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "initial_press"


def _switch_event(
    node: MatterNode,
    event_id: int,
    data: dict[str, int] | None = None,
    *,
    endpoint_id: int = 1,
    cluster_id: int = 59,
) -> MatterNodeEvent:
    """Return a Switch cluster event."""
    return MatterNodeEvent(
        node_id=node.node_id,
        endpoint_id=endpoint_id,
        cluster_id=cluster_id,
        event_id=event_id,
        event_number=0,
        priority=1,
        timestamp=0,
        timestamp_type=0,
        data=data,
    )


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
    for other_event in (
        _switch_event(matter_node, 1, endpoint_id=2),
        _switch_event(matter_node, 1, cluster_id=6),
    ):
        await trigger_subscription_callback(
            hass, matter_client, EventType.NODE_EVENT, other_event
        )
    assert hass.states.get(entity_id).state == "unknown"

    await trigger_subscription_callback(
        hass, matter_client, EventType.NODE_EVENT, _switch_event(matter_node, 1)
    )
    state = hass.states.get(entity_id)
    assert state.state != "unknown"
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "ring"
    ring_state = state.state

    for event_id, data in events:
        await trigger_subscription_callback(
            hass,
            matter_client,
            EventType.NODE_EVENT,
            _switch_event(matter_node, event_id, data),
        )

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
