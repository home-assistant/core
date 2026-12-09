"""Test Matter covers."""

from collections.abc import Callable
from math import floor
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, call

from chip.clusters import Objects as clusters
from chip.clusters.Types import NullValue
from freezegun.api import FrozenDateTimeFactory
from matter_server.client.models.node import MatterNode
from matter_server.common.helpers.util import create_attribute_path
from matter_server.common.models import EventType
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.cover import (
    CoverDeviceClass,
    CoverEntityFeature,
    CoverState,
)
from homeassistant.components.matter.const import DOMAIN
from homeassistant.components.matter.cover import (
    NAMESPACE_CLOSURE,
    NAMESPACE_CLOSURE_PANEL,
    STALE_OPERATIONAL_STATUS_TIMEOUT,
    STATE_WRITE_DEBOUNCE_COOLDOWN,
    ClosurePanelRole,
    _extract_struct_field,
    _feature_supported,
    _get_closure_device_class,
    _get_closure_panel_role,
    _ha_position_to_percent100ths,
    _ha_position_to_slats_percent100ths,
    _percent100ths_to_ha_position,
    _slats_percent100ths_to_ha_position,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import async_get_platforms

from .common import (
    set_node_attribute,
    set_node_attribute_and_notify,
    setup_integration_with_node_fixture,
    snapshot_matter_entities,
    trigger_subscription_callback,
)


async def trigger_subscription_callback_debounced(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
    *,
    node_id: int | None = None,
    attribute_path: str | None = None,
) -> None:
    """Trigger subscription callbacks and wait for the debounced state write."""
    await trigger_subscription_callback(
        hass, client, node_id=node_id, attribute_path=attribute_path
    )
    freezer.tick(STATE_WRITE_DEBOUNCE_COOLDOWN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("value", "attr_name", "expected"),
    [
        pytest.param(None, "position", None, id="none_value"),
        pytest.param(SimpleNamespace(position=30), "position", 30, id="attribute"),
        pytest.param(SimpleNamespace(), "position", None, id="missing_attribute"),
    ],
)
def test_extract_struct_field(value: Any, attr_name: str, expected: Any) -> None:
    """Test extracting a field from a Matter struct value."""
    assert _extract_struct_field(value, attr_name) == expected


@pytest.mark.parametrize(
    ("tag_list", "expected"),
    [
        pytest.param(None, None, id="none_tag_list"),
        pytest.param([], None, id="empty_tag_list"),
        pytest.param(
            [
                clusters.Globals.Structs.semtag(
                    namespaceID=NAMESPACE_CLOSURE_PANEL, tag=0
                )
            ],
            ClosurePanelRole.POSITION,
            id="lift_tag",
        ),
        pytest.param(
            [
                clusters.Globals.Structs.semtag(
                    namespaceID=NAMESPACE_CLOSURE_PANEL, tag=1
                )
            ],
            ClosurePanelRole.TILT,
            id="tilt_tag",
        ),
        pytest.param(
            [
                clusters.Globals.Structs.semtag(
                    namespaceID=NAMESPACE_CLOSURE_PANEL, tag=2
                )
            ],
            ClosurePanelRole.POSITION,
            id="sliding_tag",
        ),
        pytest.param(
            [
                clusters.Globals.Structs.semtag(
                    namespaceID=NAMESPACE_CLOSURE_PANEL, tag=3
                )
            ],
            ClosurePanelRole.POSITION,
            id="rotate_tag",
        ),
        pytest.param(
            [
                clusters.Globals.Structs.semtag(
                    namespaceID=NAMESPACE_CLOSURE_PANEL, tag=99
                )
            ],
            None,
            id="unrecognized_closure_panel_tag",
        ),
        pytest.param(
            [clusters.Globals.Structs.semtag(namespaceID=999, tag=0)],
            None,
            id="tag_from_another_namespace_is_ignored",
        ),
        pytest.param(
            [
                clusters.Globals.Structs.semtag(namespaceID=999, tag=0),
                clusters.Globals.Structs.semtag(
                    namespaceID=NAMESPACE_CLOSURE_PANEL, tag=1
                ),
            ],
            ClosurePanelRole.TILT,
            id="skips_other_namespace_tag_then_matches",
        ),
        pytest.param(
            [
                clusters.Globals.Structs.semtag(
                    mfgCode=1234, namespaceID=NAMESPACE_CLOSURE_PANEL, tag=0
                )
            ],
            None,
            id="manufacturer_specific_tag_is_ignored",
        ),
    ],
)
def test_get_closure_panel_role(
    tag_list: list[dict[str, int]] | None, expected: ClosurePanelRole | None
) -> None:
    """Test resolving a ClosurePanel child endpoint's functional role from its TagList."""
    assert _get_closure_panel_role(tag_list) == expected


@pytest.mark.parametrize(
    ("tag_list", "expected"),
    [
        pytest.param(
            [clusters.Globals.Structs.semtag(namespaceID=NAMESPACE_CLOSURE, tag=5)],
            CoverDeviceClass.GARAGE,
            id="garage_door_tag",
        ),
        pytest.param(
            [
                clusters.Globals.Structs.semtag(
                    mfgCode=1234, namespaceID=NAMESPACE_CLOSURE, tag=5
                )
            ],
            None,
            id="manufacturer_specific_tag_is_ignored",
        ),
    ],
)
def test_get_closure_device_class(
    tag_list: list[Any], expected: CoverDeviceClass | None
) -> None:
    """Test resolving a Closure endpoint's HA device class from its TagList."""
    assert _get_closure_device_class(tag_list) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(None, None, id="none_value"),
        pytest.param(0, 100, id="matter_fully_open"),
        pytest.param(10000, 0, id="matter_fully_closed"),
        pytest.param(5000, 50, id="halfway"),
        pytest.param(4999, 51, id="rounds_towards_open"),
    ],
)
def test_percent100ths_to_ha_position(value: int | None, expected: int | None) -> None:
    """Test converting a Matter percent100ths value to a HA 0-100 cover position."""
    assert _percent100ths_to_ha_position(value) == expected


@pytest.mark.parametrize(
    ("position", "expected"),
    [
        pytest.param(0, 10000, id="ha_closed"),
        pytest.param(100, 0, id="ha_open"),
        pytest.param(50, 5000, id="halfway"),
        pytest.param(30, 7000, id="thirty_percent"),
    ],
)
def test_ha_position_to_percent100ths(position: int, expected: int) -> None:
    """Test converting a HA 0-100 cover position to a Matter percent100ths value."""
    assert _ha_position_to_percent100ths(position) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(None, None, id="none_value"),
        pytest.param(0, 0, id="closed_at_zero"),
        pytest.param(10000, 0, id="closed_at_hundred"),
        pytest.param(5000, 100, id="open_at_fifty"),
        pytest.param(2500, 50, id="halfway_first_half"),
        pytest.param(7500, 50, id="halfway_second_half_folds_the_same"),
    ],
)
def test_slats_percent100ths_to_ha_position(
    value: int | None, expected: int | None
) -> None:
    """Test converting a slat-rotating Tilt panel's percent100ths to a HA position."""
    assert _slats_percent100ths_to_ha_position(value) == expected


@pytest.mark.parametrize(
    ("position", "mirrored", "expected"),
    [
        pytest.param(0, False, 0, id="ha_closed"),
        pytest.param(100, False, 5000, id="ha_open"),
        pytest.param(50, False, 2500, id="halfway"),
        pytest.param(0, True, 10000, id="ha_closed_mirrored"),
        pytest.param(100, True, 5000, id="ha_open_mirrored"),
        pytest.param(50, True, 7500, id="halfway_mirrored"),
    ],
)
def test_ha_position_to_slats_percent100ths(
    position: int, mirrored: bool, expected: int
) -> None:
    """Test converting a HA position to a slat-rotating Tilt panel's percent100ths."""
    assert _ha_position_to_slats_percent100ths(position, mirrored=mirrored) == expected


@pytest.mark.parametrize(
    ("feature_map", "feature", "expected"),
    [
        pytest.param(0b011, 0b001, True, id="feature_bit_set"),
        pytest.param(0b010, 0b001, False, id="feature_bit_not_set"),
        pytest.param(None, 0b001, False, id="feature_map_not_reported"),
        pytest.param([], 0b001, False, id="feature_map_wrong_type"),
    ],
)
def test_feature_supported(
    feature_map: int | None, feature: int, expected: bool
) -> None:
    """Test checking whether an endpoint's FeatureMap contains a given feature bit."""
    endpoint = MagicMock()
    endpoint.get_attribute_value.return_value = feature_map
    assert (
        _feature_supported(
            endpoint, clusters.ClosureDimension.Attributes.FeatureMap, feature
        )
        is expected
    )
    endpoint.get_attribute_value.assert_called_once_with(
        None, clusters.ClosureDimension.Attributes.FeatureMap
    )


@pytest.fixture
def platform() -> Platform:
    """Return the platform under test."""
    return Platform.COVER


@pytest.mark.usefixtures("matter_devices")
async def test_covers(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test covers."""
    snapshot_matter_entities(hass, entity_registry, snapshot, Platform.COVER)


@pytest.mark.parametrize(
    ("node_fixture", "entity_id", "service_suffix"),
    [
        pytest.param(
            "mock_window_covering_lift",
            "cover.mock_lift_window_covering",
            "",
            id="lift",
        ),
        pytest.param(
            "mock_window_covering_pa_lift",
            "cover.longan_link_wncv_da01",
            "",
            id="pa-lift",
        ),
        pytest.param(
            "mock_window_covering_pa_lift_null_tilt",
            "cover.shelly_2pm_gen4",
            "",
            id="pa-lift-null-tilt",
        ),
        pytest.param(
            "mock_window_covering_tilt",
            "cover.mock_tilt_window_covering",
            "_tilt",
            id="tilt",
        ),
        pytest.param(
            "mock_window_covering_pa_tilt",
            "cover.mock_pa_tilt_window_covering",
            "_tilt",
            id="pa-tilt",
        ),
        pytest.param(
            "mock_window_covering_full",
            "cover.mock_full_window_covering",
            "",
            id="full",
        ),
    ],
)
async def test_cover(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    service_suffix: str,
) -> None:
    """Test window covering commands that always are implemented."""

    await hass.services.async_call(
        "cover",
        f"close_cover{service_suffix}",
        {
            "entity_id": entity_id,
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.WindowCovering.Commands.DownOrClose(),
    )
    matter_client.send_device_command.reset_mock()

    await hass.services.async_call(
        "cover",
        f"stop_cover{service_suffix}",
        {
            "entity_id": entity_id,
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.WindowCovering.Commands.StopMotion(),
    )
    matter_client.send_device_command.reset_mock()

    await hass.services.async_call(
        "cover",
        f"open_cover{service_suffix}",
        {
            "entity_id": entity_id,
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.WindowCovering.Commands.UpOrOpen(),
    )
    matter_client.send_device_command.reset_mock()


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_window_covering_lift", "cover.mock_lift_window_covering"),
        ("mock_window_covering_pa_lift", "cover.longan_link_wncv_da01"),
        ("mock_window_covering_pa_lift_null_tilt", "cover.shelly_2pm_gen4"),
        ("mock_window_covering_full", "cover.mock_full_window_covering"),
    ],
)
async def test_cover_lift(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test window covering devices with lift and position aware lift features."""
    await hass.services.async_call(
        "cover",
        "set_cover_position",
        {
            "entity_id": entity_id,
            "position": 50,
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.WindowCovering.Commands.GoToLiftPercentage(5000),
    )
    matter_client.send_device_command.reset_mock()

    set_node_attribute(matter_node, 1, 258, 14, 5000)
    set_node_attribute(matter_node, 1, 258, 11, 10000)
    set_node_attribute(matter_node, 1, 258, 10, 0b001010)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSING

    set_node_attribute(matter_node, 1, 258, 11, 0)
    set_node_attribute(matter_node, 1, 258, 10, 0b000101)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.OPENING


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_window_covering_lift", "cover.mock_lift_window_covering"),
    ],
)
async def test_cover_lift_only(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test window covering with lift but without position aware lift."""

    set_node_attribute(matter_node, 1, 258, 14, None)
    set_node_attribute(matter_node, 1, 258, 10, 0b000000)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "unknown"

    set_node_attribute(matter_node, 1, 258, 65529, [0, 1, 2])
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["supported_features"] & CoverEntityFeature.SET_POSITION == 0

    set_node_attribute(matter_node, 1, 258, 65529, [0, 1, 2, 5])
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["supported_features"] & CoverEntityFeature.SET_POSITION != 0


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_window_covering_lift", "cover.mock_lift_window_covering"),
    ],
)
async def test_cover_device_class(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the device class follows the window covering type."""
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["device_class"] == "awning"

    set_node_attribute(
        matter_node, 1, 258, 0, clusters.WindowCovering.Enums.Type.kShutter
    )
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["device_class"] == "shutter"

    set_node_attribute(
        matter_node, 1, 258, 0, clusters.WindowCovering.Enums.Type.kUnknown
    )
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert "device_class" not in state.attributes


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_window_covering_pa_lift", "cover.longan_link_wncv_da01"),
    ],
)
async def test_cover_position_aware_lift(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test window covering devices with position aware lift features."""

    state = hass.states.get(entity_id)
    assert state
    mask = (
        CoverEntityFeature.OPEN
        | CoverEntityFeature.CLOSE
        | CoverEntityFeature.STOP
        | CoverEntityFeature.SET_POSITION
    )
    assert state.attributes["supported_features"] & mask == mask

    for position in (0, 9999):
        set_node_attribute(matter_node, 1, 258, 14, position)
        set_node_attribute(matter_node, 1, 258, 10, 0b000000)
        await trigger_subscription_callback_debounced(hass, freezer, matter_client)

        state = hass.states.get(entity_id)
        assert state
        assert state.attributes["current_position"] == 100 - floor(position / 100)
        assert state.state == CoverState.OPEN

    set_node_attribute(matter_node, 1, 258, 14, 10000)
    set_node_attribute(matter_node, 1, 258, 10, 0b000000)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["current_position"] == 0
    assert state.state == CoverState.CLOSED


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_window_covering_pa_lift_null_tilt", "cover.shelly_2pm_gen4"),
    ],
)
async def test_cover_position_aware_lift_null_tilt(
    hass: HomeAssistant,
    matter_node: MatterNode,
    entity_id: str,
) -> None:
    """Test null tilt attribute while tilt is disabled (Shelly 2PM Gen4).

    See home-assistant/core#149876.
    """
    state = hass.states.get(entity_id)
    assert state
    assert (
        state.attributes["supported_features"] & CoverEntityFeature.SET_TILT_POSITION
        == 0
    )
    assert "current_tilt_position" not in state.attributes


@pytest.mark.parametrize("node_fixture", ["wago_home_blind_control"])
async def test_cover_wago_blind_type(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the WAGO Home Blind Control hides tilt when set to roller shutter.

    The device keeps reporting the tilt feature and a tilt blind Type in
    roller shutter mode; only the vendor BlindType attribute tells.
    """
    entity_id = "cover.home_blind_wi_fi"
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["device_class"] == "shutter"
    assert (
        state.attributes["supported_features"] & CoverEntityFeature.SET_TILT_POSITION
        == 0
    )
    assert "current_tilt_position" not in state.attributes

    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=258,
        attribute_id=clusters.WindowCovering.Attributes.WagoBlindType.attribute_id,
        value=1,
    )
    freezer.tick(STATE_WRITE_DEBOUNCE_COOLDOWN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["device_class"] == "blind"
    assert (
        state.attributes["supported_features"] & CoverEntityFeature.SET_TILT_POSITION
        != 0
    )
    assert state.attributes["current_tilt_position"] == 100

    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=258,
        attribute_id=clusters.WindowCovering.Attributes.WagoBlindType.attribute_id,
        value=0,
    )
    freezer.tick(STATE_WRITE_DEBOUNCE_COOLDOWN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["device_class"] == "shutter"
    assert (
        state.attributes["supported_features"] & CoverEntityFeature.SET_TILT_POSITION
        == 0
    )
    assert "current_tilt_position" not in state.attributes


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_window_covering_pa_lift", "cover.longan_link_wncv_da01"),
    ],
)
async def test_cover_split_attribute_updates(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test state writes are debounced to coalesce split attribute updates."""

    set_node_attribute(matter_node, 1, 258, 14, 9900)
    set_node_attribute(matter_node, 1, 258, 10, 0b001010)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSING

    # the device reports it stopped moving, while the final position
    # arrives as a separate attribute update slightly later
    set_node_attribute(matter_node, 1, 258, 10, 0b000000)
    await trigger_subscription_callback(hass, matter_client)

    # the intermittent state (stopped at 1% open) is not written
    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSING

    set_node_attribute(matter_node, 1, 258, 14, 10000)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["current_position"] == 0
    assert state.state == CoverState.CLOSED


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_window_covering_full", "cover.mock_full_window_covering"),
    ],
)
async def test_cover_stale_moving_operational_status(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a moving operational status that never clears self-corrects after a timeout.

    Replays the Matter Server debug log of a Rademacher SmartHome Box bridged
    shutter (home-assistant/core#186168): resting at 42% lift with the tilt
    closed, it answers GoToLiftPercentage(10000) within ~100 ms with three
    attribute updates, OperationalStatus 0b001010, then target and current
    lift both 10000, and never reports the operational status clearing.

    The status is trusted at first - it is correct for most devices while
    travel is still ongoing, e.g. home-assistant/core#194924 - and only
    forced to the position-derived state once it disagrees with the target
    for longer than any real travel would take.
    """

    set_node_attribute(matter_node, 1, 258, 11, 4200)
    set_node_attribute(matter_node, 1, 258, 14, 4200)
    set_node_attribute(matter_node, 1, 258, 12, 10000)
    set_node_attribute(matter_node, 1, 258, 15, 10000)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.OPEN
    assert state.attributes["current_position"] == 58

    for attribute_id, value in (
        (10, 0b001010),
        (11, 10000),
        (14, 10000),
    ):
        await set_node_attribute_and_notify(
            hass,
            matter_client,
            matter_node,
            endpoint=1,
            cluster_id=258,
            attribute_id=attribute_id,
            value=value,
        )

    # no intermittent state is written while the report is still coalescing
    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.OPEN

    freezer.tick(STATE_WRITE_DEBOUNCE_COOLDOWN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # the status is trusted even though the positions already match the
    # target, since that alone does not prove the status is stale
    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSING
    assert state.attributes["current_position"] == 0

    # well past any real shutter's travel time, the status is still
    # unchanged: it is now treated as stale and the position-derived state
    # is forced instead
    freezer.tick(STALE_OPERATIONAL_STATUS_TIMEOUT)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    freezer.tick(STATE_WRITE_DEBOUNCE_COOLDOWN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSED
    assert state.attributes["current_position"] == 0


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_window_covering_full", "cover.mock_full_window_covering"),
    ],
)
async def test_cover_stale_moving_operational_status_since_interview(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a stale moving operational status is trusted until it times out.

    Replays the Matter Server debug log of a Rademacher SmartHome Box bridged
    venetian blind (home-assistant/core#186168): OperationalStatus 0b010101 as
    read at the interview is never reported again, neither on
    GoToLiftPercentage(10000) nor on GoToLiftPercentage(0). The bridge reports
    target and current lift as the same value on command receipt and during
    travel, except for one correction to the physical position 1.3 s after
    the open command.

    The status is trusted throughout - it is correct for most devices while
    travel is still ongoing, e.g. home-assistant/core#194924 - and only
    forced to the position-derived state once it disagrees with the target
    for longer than any real blind would take to travel.
    """

    set_node_attribute(matter_node, 1, 258, 10, 0b010101)
    set_node_attribute(matter_node, 1, 258, 11, 10000)
    set_node_attribute(matter_node, 1, 258, 14, 10000)
    set_node_attribute(matter_node, 1, 258, 12, 0)
    set_node_attribute(matter_node, 1, 258, 15, 0)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    # the status (opening) is trusted even though the positions already
    # match the target, since that alone does not prove the status is stale
    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.OPENING
    assert state.attributes["current_position"] == 0

    for updates, expected_position in (
        # open command: target and current both reported as 0
        (((11, 0), (14, 0)), 100),
        # correction to the physical position: the positions disagree with
        # the target, so the status is trusted outright, as always
        (((14, 10000),), 0),
        # mid-travel report with target = current: the status is trusted
        # again, since the previous disagreement cleared the stale timer
        (((11, 7400), (14, 7400), (12, 1500), (15, 1500)), 26),
        # end of travel: the status, unchanged since the interview, is
        # still trusted
        (((11, 0), (14, 0)), 100),
    ):
        for attribute_id, value in updates:
            await set_node_attribute_and_notify(
                hass,
                matter_client,
                matter_node,
                endpoint=1,
                cluster_id=258,
                attribute_id=attribute_id,
                value=value,
            )
        freezer.tick(STATE_WRITE_DEBOUNCE_COOLDOWN)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        state = hass.states.get(entity_id)
        assert state
        assert state.state == CoverState.OPENING
        assert state.attributes["current_position"] == expected_position

    # well past any real blind's travel time, the status is still
    # unchanged: it is now treated as stale and the position-derived state
    # (open, at 100%) is forced instead
    freezer.tick(STALE_OPERATIONAL_STATUS_TIMEOUT)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    freezer.tick(STATE_WRITE_DEBOUNCE_COOLDOWN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.OPEN
    assert state.attributes["current_position"] == 100


@pytest.mark.parametrize(
    ("target_position", "current_position"),
    [
        pytest.param(None, 10000, id="unknown_target"),
        pytest.param(None, None, id="unknown_target_and_position"),
    ],
)
@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_window_covering_pa_lift", "cover.longan_link_wncv_da01"),
    ],
)
async def test_cover_moving_status_with_unknown_target(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    freezer: FrozenDateTimeFactory,
    target_position: int | None,
    current_position: int | None,
) -> None:
    """Test operational status is trusted when the positions cannot be compared."""

    set_node_attribute(matter_node, 1, 258, 11, target_position)
    set_node_attribute(matter_node, 1, 258, 14, current_position)
    set_node_attribute(matter_node, 1, 258, 10, 0b001010)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSING


@pytest.mark.parametrize(
    (
        "node_fixture",
        "entity_id",
        "current_attribute_id",
        "target_attribute_id",
    ),
    [
        pytest.param(
            "mock_window_covering_pa_lift",
            "cover.longan_link_wncv_da01",
            14,
            11,
            id="lift",
        ),
        pytest.param(
            "mock_window_covering_pa_tilt",
            "cover.mock_pa_tilt_window_covering",
            15,
            12,
            id="tilt",
        ),
        pytest.param(
            "mock_window_covering_full",
            "cover.mock_full_window_covering",
            14,
            11,
            id="lift_and_tilt_lift",
        ),
        pytest.param(
            "mock_window_covering_full",
            "cover.mock_full_window_covering",
            15,
            12,
            id="lift_and_tilt_tilt",
        ),
    ],
)
async def test_cover_target_position_subscription(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    current_attribute_id: int,
    target_attribute_id: int,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a target position only report reaches the entity."""

    set_node_attribute(matter_node, 1, 258, current_attribute_id, 4900)
    set_node_attribute(matter_node, 1, 258, target_attribute_id, 0)
    set_node_attribute(matter_node, 1, 258, 10, 0b001010)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSING

    # StopMotion sets the target to the current position, but a target-only
    # report, by itself, no longer clears a moving operational status: that
    # would also hide real travel for a device which reports its target
    # ahead of the physical position (home-assistant/core#194924)
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=258,
        attribute_id=target_attribute_id,
        value=4900,
    )
    freezer.tick(STATE_WRITE_DEBOUNCE_COOLDOWN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSING

    # only once the status disagrees with the target for longer than any
    # real travel would take is the position-derived state forced
    freezer.tick(STALE_OPERATIONAL_STATUS_TIMEOUT)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    freezer.tick(STATE_WRITE_DEBOUNCE_COOLDOWN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.OPEN


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_window_covering_pa_lift", "cover.longan_link_wncv_da01"),
    ],
)
async def test_cover_moving_status_masked_until_target_updates(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a moving operational status is trusted even while the target is stale."""

    # the cover rests at its target and starts moving, but the report carries
    # only the operational status: it is trusted outright, since the stale
    # target alone does not prove it wrong
    set_node_attribute(matter_node, 1, 258, 11, 10000)
    set_node_attribute(matter_node, 1, 258, 14, 10000)
    set_node_attribute(matter_node, 1, 258, 10, 0b000101)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.OPENING

    # the movement is reported again once the target catches up
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=258,
        attribute_id=11,
        value=0,
    )
    freezer.tick(STATE_WRITE_DEBOUNCE_COOLDOWN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.OPENING


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_window_covering_pa_lift", "cover.longan_link_wncv_da01"),
    ],
)
async def test_cover_reports_target_ahead_of_travel(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a device whose position jumps to the target well before travel finishes.

    Replays the Matter Server debug log attached to home-assistant/core#194924
    (a SmartWings window covering): a DownOrClose command is answered with the
    new TargetPositionLiftPercent100ths within ~0.3 s, then the same value for
    CurrentPositionLiftPercent100ths within ~1.3 s - a full ~20 s before the
    shutter physically finishes closing - and only then, ~0.5 s later, with
    OperationalStatus 0b1010 (closing). OperationalStatus 0 (not moving)
    follows once travel genuinely ends, ~20 s after that.

    Before this fix, the cover never showed `closing`: the position already
    matched the target by the time the moving status arrived, so it was
    masked outright.
    """

    set_node_attribute(matter_node, 1, 258, 11, 0)
    set_node_attribute(matter_node, 1, 258, 14, 0)
    set_node_attribute(matter_node, 1, 258, 10, 0b0000)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.OPEN

    # the command's target is reported almost immediately
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=258,
        attribute_id=11,
        value=10000,
    )
    freezer.tick(STATE_WRITE_DEBOUNCE_COOLDOWN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # ... followed by the current position, well before physical travel ends
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=258,
        attribute_id=14,
        value=10000,
    )
    freezer.tick(STATE_WRITE_DEBOUNCE_COOLDOWN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # the device only now reports that it is actually moving: the status is
    # trusted, even though the position already reports the wrong target
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=258,
        attribute_id=10,
        value=0b1010,
    )
    freezer.tick(STATE_WRITE_DEBOUNCE_COOLDOWN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSING

    # ~20 s of real travel pass, well under the staleness timeout, before
    # the device reports the operational status clearing on its own
    freezer.tick(20)
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=258,
        attribute_id=10,
        value=0,
    )
    freezer.tick(STATE_WRITE_DEBOUNCE_COOLDOWN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSED


@pytest.mark.parametrize(
    "attributes",
    [{"1/258/11": 10000, "1/258/14": 10000, "1/258/10": 0b1010}],
)
@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_window_covering_pa_lift", "cover.longan_link_wncv_da01"),
    ],
)
async def test_cover_moving_status_masked_at_startup(
    hass: HomeAssistant,
    matter_node: MatterNode,
    entity_id: str,
) -> None:
    """Test a moving status already stuck at interview time is masked immediately.

    No fallback timer can be scheduled before the entity is added to hass, so
    a device already stuck this way at interview time (e.g. a bridge that
    was moving before Home Assistant started) resolves to the position-
    derived state right away instead of waiting out the timeout.
    """

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSED


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_window_covering_pa_lift", "cover.longan_link_wncv_da01"),
    ],
)
async def test_cover_position_updates_without_operational_status(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a device which only reports positions, never an operational status."""

    # the device reports the new target and position updates while the
    # operational status remains "not moving" the whole time
    set_node_attribute(matter_node, 1, 258, 11, 10000)
    set_node_attribute(matter_node, 1, 258, 14, 5000)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["current_position"] == 50
    assert state.state == CoverState.OPEN

    set_node_attribute(matter_node, 1, 258, 14, 10000)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["current_position"] == 0
    assert state.state == CoverState.CLOSED


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_window_covering_tilt", "cover.mock_tilt_window_covering"),
        ("mock_window_covering_pa_tilt", "cover.mock_pa_tilt_window_covering"),
        ("mock_window_covering_full", "cover.mock_full_window_covering"),
    ],
)
async def test_cover_tilt(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test window covering devices with tilt and position aware tilt features."""

    await hass.services.async_call(
        "cover",
        "set_cover_tilt_position",
        {
            "entity_id": entity_id,
            "tilt_position": 50,
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.WindowCovering.Commands.GoToTiltPercentage(5000),
    )
    matter_client.send_device_command.reset_mock()

    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    set_node_attribute(matter_node, 1, 258, 15, 5000)
    set_node_attribute(matter_node, 1, 258, 12, 10000)
    set_node_attribute(matter_node, 1, 258, 10, 0b100010)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSING

    set_node_attribute(matter_node, 1, 258, 12, 0)
    set_node_attribute(matter_node, 1, 258, 10, 0b010001)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.OPENING


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_window_covering_tilt", "cover.mock_tilt_window_covering"),
    ],
)
async def test_cover_tilt_only(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test window covering with tilt but without position aware tilt."""

    set_node_attribute(matter_node, 1, 258, 65529, [0, 1, 2])
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    # without any position attribute, the resting state is unknown
    assert state.state == "unknown"
    assert (
        state.attributes["supported_features"] & CoverEntityFeature.SET_TILT_POSITION
        == 0
    )

    set_node_attribute(matter_node, 1, 258, 65529, [0, 1, 2, 8])
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert (
        state.attributes["supported_features"] & CoverEntityFeature.SET_TILT_POSITION
        != 0
    )


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_window_covering_pa_tilt", "cover.mock_pa_tilt_window_covering"),
    ],
)
async def test_cover_position_aware_tilt(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test window covering devices with position aware tilt feature."""

    state = hass.states.get(entity_id)
    assert state
    mask = (
        CoverEntityFeature.OPEN_TILT
        | CoverEntityFeature.CLOSE_TILT
        | CoverEntityFeature.STOP_TILT
        | CoverEntityFeature.SET_TILT_POSITION
    )
    assert state.attributes["supported_features"] & mask == mask
    # tilt-only covers must not expose the lift button features
    assert not state.attributes["supported_features"] & (
        CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.STOP
    )

    for tilt_position, expected_state in (
        (0, CoverState.OPEN),
        (9999, CoverState.OPEN),
        (10000, CoverState.CLOSED),
    ):
        set_node_attribute(matter_node, 1, 258, 15, tilt_position)
        set_node_attribute(matter_node, 1, 258, 10, 0b000000)
        await trigger_subscription_callback_debounced(hass, freezer, matter_client)

        state = hass.states.get(entity_id)
        assert state
        assert state.attributes["current_tilt_position"] == 100 - floor(
            tilt_position / 100
        )
        assert state.state == expected_state

    # a null tilt position means the current position is unknown per the spec
    set_node_attribute(matter_node, 1, 258, 15, None)
    set_node_attribute(matter_node, 1, 258, 10, 0b000000)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "unknown"


LIFT_BUTTONS = (
    CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.STOP
)
TILT_BUTTONS = (
    CoverEntityFeature.OPEN_TILT
    | CoverEntityFeature.CLOSE_TILT
    | CoverEntityFeature.STOP_TILT
)


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_window_covering_pa_tilt", "cover.mock_pa_tilt_window_covering"),
    ],
)
@pytest.mark.parametrize(
    (
        "initial_feature_map",
        "feature_map",
        "expected_features",
        "unexpected_features",
        "expected_state",
    ),
    [
        pytest.param(
            0b10011,
            0b10010,
            TILT_BUTTONS,
            LIFT_BUTTONS,
            CoverState.CLOSED,
            id="tilt-only",
        ),
        # lift without PositionAwareLift has no lift position, so the
        # closed state must not be derived from the tilt position
        pytest.param(
            0b10010,
            0b10011,
            LIFT_BUTTONS,
            TILT_BUTTONS,
            "unknown",
            id="lift-and-pa-tilt",
        ),
        # non-conformant feature map falls back to the mandatory lift commands
        pytest.param(0b10010, 0, LIFT_BUTTONS, TILT_BUTTONS, "unknown", id="empty"),
    ],
)
async def test_cover_feature_map(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    freezer: FrozenDateTimeFactory,
    initial_feature_map: int,
    feature_map: int,
    expected_features: CoverEntityFeature,
    unexpected_features: CoverEntityFeature,
    expected_state: str,
) -> None:
    """Test tilt-only handling is selected from the WindowCovering FeatureMap."""
    set_node_attribute(matter_node, 1, 258, 65532, initial_feature_map)
    # fully closed tilt
    for attribute_id in (12, 15):
        await set_node_attribute_and_notify(
            hass,
            matter_client,
            matter_node,
            endpoint=1,
            cluster_id=258,
            attribute_id=attribute_id,
            value=10000,
        )
    freezer.tick(STATE_WRITE_DEBOUNCE_COOLDOWN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # the FeatureMap change is reported on its own, like a device does
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=258,
        attribute_id=65532,
        value=feature_map,
    )
    freezer.tick(STATE_WRITE_DEBOUNCE_COOLDOWN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["supported_features"] & expected_features == (
        expected_features
    )
    assert not state.attributes["supported_features"] & unexpected_features
    assert state.state == expected_state


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_window_covering_full", "cover.mock_full_window_covering"),
    ],
)
@pytest.mark.parametrize(
    "lift_position",
    [
        pytest.param(None, id="null-lift"),
        pytest.param(0, id="stale-open-lift"),
    ],
)
async def test_cover_tilt_only_ignores_lift_position(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    freezer: FrozenDateTimeFactory,
    lift_position: int | None,
) -> None:
    """Test the lift axis reported by a non-conformant tilt-only cover is ignored."""
    # fully closed tilt
    for attribute_id, value in ((14, lift_position), (12, 10000), (15, 10000)):
        await set_node_attribute_and_notify(
            hass,
            matter_client,
            matter_node,
            endpoint=1,
            cluster_id=258,
            attribute_id=attribute_id,
            value=value,
        )
    # Tilt and PositionAwareTilt only, reported on its own like a device does
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=258,
        attribute_id=65532,
        value=0b10010,
    )
    freezer.tick(STATE_WRITE_DEBOUNCE_COOLDOWN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSED
    assert "current_position" not in state.attributes
    assert not state.attributes["supported_features"] & CoverEntityFeature.SET_POSITION


@pytest.mark.parametrize("node_fixture", ["mock_window_covering_full"])
async def test_cover_full_features(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test window covering devices with all the features."""
    entity_id = "cover.mock_full_window_covering"

    state = hass.states.get(entity_id)
    assert state
    mask = (
        CoverEntityFeature.OPEN
        | CoverEntityFeature.CLOSE
        | CoverEntityFeature.STOP
        | CoverEntityFeature.SET_POSITION
        | CoverEntityFeature.SET_TILT_POSITION
    )
    assert state.attributes["supported_features"] & mask == mask

    set_node_attribute(matter_node, 1, 258, 14, 10000)
    set_node_attribute(matter_node, 1, 258, 15, 10000)
    set_node_attribute(matter_node, 1, 258, 10, 0b000000)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSED

    set_node_attribute(matter_node, 1, 258, 14, 5000)
    set_node_attribute(matter_node, 1, 258, 15, 10000)
    set_node_attribute(matter_node, 1, 258, 10, 0b000000)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.OPEN

    set_node_attribute(matter_node, 1, 258, 14, 10000)
    set_node_attribute(matter_node, 1, 258, 15, 5000)
    set_node_attribute(matter_node, 1, 258, 10, 0b000000)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSED

    set_node_attribute(matter_node, 1, 258, 14, 5000)
    set_node_attribute(matter_node, 1, 258, 15, 5000)
    set_node_attribute(matter_node, 1, 258, 10, 0b000000)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.OPEN

    set_node_attribute(matter_node, 1, 258, 14, 5000)
    set_node_attribute(matter_node, 1, 258, 15, None)
    set_node_attribute(matter_node, 1, 258, 10, 0b000000)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.OPEN

    set_node_attribute(matter_node, 1, 258, 14, None)
    set_node_attribute(matter_node, 1, 258, 15, 5000)
    set_node_attribute(matter_node, 1, 258, 10, 0b000000)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "unknown"

    set_node_attribute(matter_node, 1, 258, 14, 10000)
    set_node_attribute(matter_node, 1, 258, 15, None)
    set_node_attribute(matter_node, 1, 258, 10, 0b000000)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSED

    set_node_attribute(matter_node, 1, 258, 14, None)
    set_node_attribute(matter_node, 1, 258, 15, 10000)
    set_node_attribute(matter_node, 1, 258, 10, 0b000000)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "unknown"

    set_node_attribute(matter_node, 1, 258, 14, None)
    set_node_attribute(matter_node, 1, 258, 15, None)
    set_node_attribute(matter_node, 1, 258, 10, 0b000000)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "unknown"


@pytest.mark.parametrize("node_fixture", ["mock_closure_garage_door"])
async def test_closure_cover_garage_door(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a single-endpoint Closure (garage door, no ClosurePanel children)."""
    cover_states = hass.states.async_all(Platform.COVER)
    assert len(cover_states) == 1
    entity_id = cover_states[0].entity_id

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.OPEN
    assert state.attributes["device_class"] == CoverDeviceClass.GARAGE

    supported_mask = (
        CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.STOP
    )
    assert state.attributes["supported_features"] & supported_mask == supported_mask
    # no ClosurePanel children on this fixture: no fine position control
    assert (
        state.attributes["supported_features"]
        & (CoverEntityFeature.SET_POSITION | CoverEntityFeature.SET_TILT_POSITION)
        == 0
    )

    await hass.services.async_call(
        "cover",
        "close_cover",
        {"entity_id": entity_id},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        # this fixture doesn't support MotionLatching: no `latch` kwarg
        command=clusters.ClosureControl.Commands.MoveTo(
            position=clusters.ClosureControl.Enums.TargetPositionEnum.kMoveToFullyClosed
        ),
        timed_request_timeout_ms=1000,
    )
    matter_client.send_device_command.reset_mock()

    # the mock client doesn't simulate the device acting on the close command,
    # so reflect it in OverallCurrentState for the open command below to see
    # an actual move is needed (closing an already-open door is a no-op).
    set_node_attribute(
        matter_node,
        1,
        clusters.ClosureControl.id,
        clusters.ClosureControl.Attributes.OverallCurrentState.attribute_id,
        {0: clusters.ClosureControl.Enums.CurrentPositionEnum.kFullyClosed.value},
    )

    await hass.services.async_call(
        "cover",
        "open_cover",
        {"entity_id": entity_id},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.ClosureControl.Commands.MoveTo(
            position=clusters.ClosureControl.Enums.TargetPositionEnum.kMoveToFullyOpen
        ),
        timed_request_timeout_ms=1000,
    )
    matter_client.send_device_command.reset_mock()

    await hass.services.async_call(
        "cover",
        "stop_cover",
        {"entity_id": entity_id},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.ClosureControl.Commands.Stop(),
    )
    matter_client.send_device_command.reset_mock()

    set_node_attribute(
        matter_node,
        1,
        clusters.ClosureControl.id,
        clusters.ClosureControl.Attributes.MainState.attribute_id,
        clusters.ClosureControl.Enums.MainStateEnum.kMoving.value,
    )
    set_node_attribute(
        matter_node,
        1,
        clusters.ClosureControl.id,
        clusters.ClosureControl.Attributes.OverallTargetState.attribute_id,
        {0: clusters.ClosureControl.Enums.TargetPositionEnum.kMoveToFullyClosed.value},
    )
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSING

    set_node_attribute(
        matter_node,
        1,
        clusters.ClosureControl.id,
        clusters.ClosureControl.Attributes.OverallTargetState.attribute_id,
        {0: clusters.ClosureControl.Enums.TargetPositionEnum.kMoveToFullyOpen.value},
    )
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.OPENING

    set_node_attribute(
        matter_node,
        1,
        clusters.ClosureControl.id,
        clusters.ClosureControl.Attributes.MainState.attribute_id,
        clusters.ClosureControl.Enums.MainStateEnum.kStopped.value,
    )
    set_node_attribute(
        matter_node,
        1,
        clusters.ClosureControl.id,
        clusters.ClosureControl.Attributes.OverallCurrentState.attribute_id,
        # OverallCurrentState reported, but its position field is unset - not
        # the same as the attribute being entirely absent (allow_none_value).
        {0: None},
    )
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "unknown"


@pytest.mark.parametrize("node_fixture", ["mock_closure_garage_door"])
async def test_closure_cover_open_while_close_pending(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test Open is still sent while an opposite move is pending.

    OverallCurrentState keeps reporting the position the closure hasn't left
    yet while MainState is WaitingForMotion (spec 5.4.8.2.4), so a reported
    position matching the requested end position doesn't mean no command is
    needed.
    """
    cover_states = hass.states.async_all(Platform.COVER)
    assert len(cover_states) == 1
    entity_id = cover_states[0].entity_id

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.OPEN

    set_node_attribute(
        matter_node,
        1,
        clusters.ClosureControl.id,
        clusters.ClosureControl.Attributes.MainState.attribute_id,
        clusters.ClosureControl.Enums.MainStateEnum.kWaitingForMotion.value,
    )
    set_node_attribute(
        matter_node,
        1,
        clusters.ClosureControl.id,
        clusters.ClosureControl.Attributes.OverallTargetState.attribute_id,
        {0: clusters.ClosureControl.Enums.TargetPositionEnum.kMoveToFullyClosed.value},
    )
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    # The pending Close already has a direction, even though MainState isn't
    # Moving yet: showing plain "open" here would hide it.
    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSING

    # OverallCurrentState still reports FullyOpened (the pending Close hasn't
    # moved it yet): Open must be sent, not skipped as a no-op.
    await hass.services.async_call(
        "cover",
        "open_cover",
        {"entity_id": entity_id},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.ClosureControl.Commands.MoveTo(
            position=clusters.ClosureControl.Enums.TargetPositionEnum.kMoveToFullyOpen
        ),
        timed_request_timeout_ms=1000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_closure_venetian_blinds"])
async def test_closure_cover_venetian_blinds(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a multi-panel Closure: Lift + Tilt ClosurePanel child endpoints."""
    cover_states = hass.states.async_all(Platform.COVER)
    assert len(cover_states) == 1
    entity_id = cover_states[0].entity_id

    state = hass.states.get(entity_id)
    assert state
    # BLIND because of the "Covering.Venetian" semantic tag on the parent endpoint
    assert state.attributes["device_class"] == CoverDeviceClass.BLIND
    assert state.state == CoverState.CLOSED

    supported_mask = (
        CoverEntityFeature.OPEN
        | CoverEntityFeature.CLOSE
        | CoverEntityFeature.STOP
        | CoverEntityFeature.SET_POSITION
        | CoverEntityFeature.SET_TILT_POSITION
    )
    assert state.attributes["supported_features"] & supported_mask == supported_mask

    # both panels' initial CurrentState.position is 10000 (percent100ths, closed)
    assert state.attributes["current_position"] == 0
    assert state.attributes["current_tilt_position"] == 0

    # the fixture is already fully closed and latched: closing it again must
    # not send a command, since doing so would needlessly unlatch it.
    await hass.services.async_call(
        "cover",
        "close_cover",
        {"entity_id": entity_id},
        blocking=True,
    )
    assert matter_client.send_device_command.call_count == 0

    await hass.services.async_call(
        "cover",
        "open_cover",
        {"entity_id": entity_id},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.ClosureControl.Commands.MoveTo(
            position=clusters.ClosureControl.Enums.TargetPositionEnum.kMoveToFullyOpen,
            latch=False,
        ),
        timed_request_timeout_ms=1000,
    )
    matter_client.send_device_command.reset_mock()

    # Lift position is commanded on endpoint 2, the child ClosurePanel tagged "Lift"
    await hass.services.async_call(
        "cover",
        "set_cover_position",
        {"entity_id": entity_id, "position": 30},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=2,
        # this panel supports MotionLatching: SetTarget always specifies `latch`,
        # unlatching it as part of the move (a latched panel rejects SetTarget
        # with InvalidInState otherwise)
        command=clusters.ClosureDimension.Commands.SetTarget(
            position=7000, latch=False
        ),
        timed_request_timeout_ms=1000,
    )
    matter_client.send_device_command.reset_mock()

    # Tilt position is commanded on endpoint 3, the child ClosurePanel tagged "Tilt"
    await hass.services.async_call(
        "cover",
        "set_cover_tilt_position",
        {"entity_id": entity_id, "tilt_position": 30},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=3,
        command=clusters.ClosureDimension.Commands.SetTarget(
            position=7000, latch=False
        ),
        timed_request_timeout_ms=1000,
    )
    matter_client.send_device_command.reset_mock()

    # a panel that doesn't support MotionLatching gets no `latch` kwarg at all
    set_node_attribute(
        matter_node,
        2,
        clusters.ClosureDimension.id,
        clusters.ClosureDimension.Attributes.FeatureMap.attribute_id,
        95 & ~clusters.ClosureDimension.Bitmaps.Feature.kMotionLatching,
    )
    await hass.services.async_call(
        "cover",
        "set_cover_position",
        {"entity_id": entity_id, "position": 30},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=2,
        command=clusters.ClosureDimension.Commands.SetTarget(position=7000),
        timed_request_timeout_ms=1000,
    )
    matter_client.send_device_command.reset_mock()

    # attribute updates on the child panels (not the parent) update position/tilt
    set_node_attribute(
        matter_node,
        2,
        clusters.ClosureDimension.id,
        clusters.ClosureDimension.Attributes.CurrentState.attribute_id,
        {0: 7000, 1: True, 2: 0},
    )
    # target the endpoint 2 subscription specifically: a broadcast (no
    # filter) would still pass even if async_added_to_hass never
    # subscribed to this child endpoint at all.
    await trigger_subscription_callback_debounced(
        hass,
        freezer,
        matter_client,
        node_id=matter_node.node_id,
        attribute_path=f"2/{clusters.ClosureDimension.id}/"
        f"{clusters.ClosureDimension.Attributes.CurrentState.attribute_id}",
    )
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["current_position"] == 30
    assert state.attributes["current_tilt_position"] == 0

    set_node_attribute(
        matter_node,
        3,
        clusters.ClosureDimension.id,
        clusters.ClosureDimension.Attributes.CurrentState.attribute_id,
        {0: 2000, 1: True, 2: 0},
    )
    await trigger_subscription_callback_debounced(
        hass,
        freezer,
        matter_client,
        node_id=matter_node.node_id,
        attribute_path=f"3/{clusters.ClosureDimension.id}/"
        f"{clusters.ClosureDimension.Attributes.CurrentState.attribute_id}",
    )
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["current_position"] == 30
    assert state.attributes["current_tilt_position"] == 80


@pytest.mark.parametrize("node_fixture", ["mock_closure_venetian_blinds"])
async def test_closure_cover_slats_orientation_tilt(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a Tilt panel whose Modulation is SlatsOrientation (spec 5.5.5.1 / 5.5.8.1.5.1).

    Closed at both 0% and 100%, open at 50%: the general monotonic
    0%=open/100%=closed conversion doesn't apply to it. The fold only
    applies when Unit/UnitRange report the spec's -90..90 degree exception
    (5.5.8.1.5.1); a panel reporting a different range uses the general
    mapping instead (see `test_closure_cover_slats_orientation_tilt_out_of_range`).
    """
    entity_id = hass.states.async_all(Platform.COVER)[0].entity_id
    dim = clusters.ClosureDimension

    # Mark the Tilt panel (endpoint 3) as Modulation/SlatsOrientation,
    # Unit=Degree, UnitRange=-90..90. Translation/Rotation/Modulation are a
    # mutually exclusive choice (spec 7.3.14), so Rotation (set by the base
    # fixture) is cleared when Modulation is added.
    set_node_attribute(
        matter_node,
        3,
        dim.id,
        dim.Attributes.FeatureMap.attribute_id,
        (95 & ~dim.Bitmaps.Feature.kRotation) | dim.Bitmaps.Feature.kModulation,
    )
    set_node_attribute(
        matter_node,
        3,
        dim.id,
        dim.Attributes.ModulationType.attribute_id,
        dim.Enums.ModulationTypeEnum.kSlatsOrientation.value,
    )
    set_node_attribute(
        matter_node,
        3,
        dim.id,
        dim.Attributes.Unit.attribute_id,
        dim.Enums.ClosureUnitEnum.kDegree.value,
    )
    set_node_attribute(
        matter_node,
        3,
        dim.id,
        dim.Attributes.UnitRange.attribute_id,
        {0: -90, 1: 90},
    )
    # Fully open (slats horizontal): percent100ths 5000, not the panel's
    # usual 0%=open.
    set_node_attribute(
        matter_node,
        3,
        dim.id,
        dim.Attributes.CurrentState.attribute_id,
        {0: 5000, 1: False, 2: 0},
    )
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["current_tilt_position"] == 100

    await hass.services.async_call(
        "cover",
        "set_cover_tilt_position",
        {"entity_id": entity_id, "tilt_position": 100},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=3,
        # HA tilt 100 (open) must become Matter 5000 (open), not 0 (closed).
        command=clusters.ClosureDimension.Commands.SetTarget(position=5000),
        timed_request_timeout_ms=1000,
    )

    # The panel is now sitting on the far (50%-100%) side, closed there
    # (raw 10000, i.e. tilt 0). Setting tilt 0 again must target 10000, not
    # sweep back through fully open (5000) to the near side's 0.
    set_node_attribute(
        matter_node,
        3,
        dim.id,
        dim.Attributes.CurrentState.attribute_id,
        {0: 10000, 1: False, 2: 0},
    )
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["current_tilt_position"] == 0

    await hass.services.async_call(
        "cover",
        "set_cover_tilt_position",
        {"entity_id": entity_id, "tilt_position": 0},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=3,
        command=clusters.ClosureDimension.Commands.SetTarget(position=10000),
        timed_request_timeout_ms=1000,
    )


_DIM = clusters.ClosureDimension
_SLATS_FEATURE_MAP = (
    95 & ~_DIM.Bitmaps.Feature.kRotation
) | _DIM.Bitmaps.Feature.kModulation


@pytest.mark.parametrize("node_fixture", ["mock_closure_venetian_blinds"])
@pytest.mark.parametrize(
    ("feature_map", "modulation_type", "unit", "unit_range"),
    [
        pytest.param(
            _SLATS_FEATURE_MAP,
            _DIM.Enums.ModulationTypeEnum.kSlatsOrientation.value,
            _DIM.Enums.ClosureUnitEnum.kDegree.value,
            {0: 0, 1: 90},
            id="unit_range_0_to_90",
        ),
        pytest.param(
            95 & ~_DIM.Bitmaps.Feature.kRotation,
            _DIM.Enums.ModulationTypeEnum.kSlatsOrientation.value,
            _DIM.Enums.ClosureUnitEnum.kDegree.value,
            {0: -90, 1: 90},
            id="no_modulation_feature",
        ),
        pytest.param(
            (95 & ~_DIM.Bitmaps.Feature.kRotation & ~_DIM.Bitmaps.Feature.kUnit)
            | _DIM.Bitmaps.Feature.kModulation,
            _DIM.Enums.ModulationTypeEnum.kSlatsOrientation.value,
            _DIM.Enums.ClosureUnitEnum.kDegree.value,
            {0: -90, 1: 90},
            id="no_unit_feature",
        ),
        pytest.param(
            _SLATS_FEATURE_MAP,
            _DIM.Enums.ModulationTypeEnum.kOpacity.value,
            _DIM.Enums.ClosureUnitEnum.kDegree.value,
            {0: -90, 1: 90},
            id="not_slats_orientation",
        ),
        pytest.param(
            _SLATS_FEATURE_MAP,
            _DIM.Enums.ModulationTypeEnum.kSlatsOrientation.value,
            _DIM.Enums.ClosureUnitEnum.kMillimeter.value,
            {0: -90, 1: 90},
            id="unit_not_degree",
        ),
    ],
)
async def test_closure_cover_slats_orientation_tilt_no_fold(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    freezer: FrozenDateTimeFactory,
    feature_map: int,
    modulation_type: int,
    unit: int,
    unit_range: dict[int, int],
) -> None:
    """Test a tilt panel that misses any fold condition keeps the general mapping.

    Per spec 5.5.8.1.5.1, only a Modulation/SlatsOrientation panel with
    Unit=Degree and UnitRange -90..90 is folded. Every other combination uses
    the general monotonic 0%=open/100%=closed mapping.
    """
    entity_id = hass.states.async_all(Platform.COVER)[0].entity_id

    set_node_attribute(
        matter_node, 3, _DIM.id, _DIM.Attributes.FeatureMap.attribute_id, feature_map
    )
    set_node_attribute(
        matter_node,
        3,
        _DIM.id,
        _DIM.Attributes.ModulationType.attribute_id,
        modulation_type,
    )
    set_node_attribute(matter_node, 3, _DIM.id, _DIM.Attributes.Unit.attribute_id, unit)
    set_node_attribute(
        matter_node, 3, _DIM.id, _DIM.Attributes.UnitRange.attribute_id, unit_range
    )
    set_node_attribute(
        matter_node,
        3,
        _DIM.id,
        _DIM.Attributes.CurrentState.attribute_id,
        {0: 7000, 1: False, 2: 0},
    )
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)
    state = hass.states.get(entity_id)
    assert state
    # General mapping (100 - 7000/100 = 30), not the SlatsOrientation fold.
    assert state.attributes["current_tilt_position"] == 30

    await hass.services.async_call(
        "cover",
        "set_cover_tilt_position",
        {"entity_id": entity_id, "tilt_position": 30},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=3,
        command=_DIM.Commands.SetTarget(position=7000),
        timed_request_timeout_ms=1000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_closure_venetian_blinds"])
async def test_closure_cover_slats_orientation_position_panel_not_folded(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a slat-rotating panel in the POSITION role keeps the general mapping.

    The fold only applies to the TILT role, so a Lift panel configured exactly
    like a SlatsOrientation tilt panel still maps its position monotonically.
    """
    entity_id = hass.states.async_all(Platform.COVER)[0].entity_id

    set_node_attribute(
        matter_node,
        2,
        _DIM.id,
        _DIM.Attributes.FeatureMap.attribute_id,
        _SLATS_FEATURE_MAP,
    )
    set_node_attribute(
        matter_node,
        2,
        _DIM.id,
        _DIM.Attributes.ModulationType.attribute_id,
        _DIM.Enums.ModulationTypeEnum.kSlatsOrientation.value,
    )
    set_node_attribute(
        matter_node,
        2,
        _DIM.id,
        _DIM.Attributes.Unit.attribute_id,
        _DIM.Enums.ClosureUnitEnum.kDegree.value,
    )
    set_node_attribute(
        matter_node,
        2,
        _DIM.id,
        _DIM.Attributes.UnitRange.attribute_id,
        {0: -90, 1: 90},
    )
    set_node_attribute(
        matter_node,
        2,
        _DIM.id,
        _DIM.Attributes.CurrentState.attribute_id,
        {0: 7000, 1: False, 2: 0},
    )
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["current_position"] == 30

    await hass.services.async_call(
        "cover",
        "set_cover_position",
        {"entity_id": entity_id, "position": 30},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=2,
        command=_DIM.Commands.SetTarget(position=7000),
        timed_request_timeout_ms=1000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_closure_roof_window_matterbridge"])
async def test_closure_cover_rotate_panel(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """A Rotate panel (e.g. a roof window) drives position, same as a Lift panel.

    Rotate is a continuous 0-100% opening amount just like Lift, only
    achieved by a different physical motion (ClosureWindow.Roof here).
    """
    entity_id = hass.states.async_all(Platform.COVER)[0].entity_id
    state = hass.states.get(entity_id)
    assert state
    # WINDOW because of the "Closure.Window" tag on the parent endpoint
    assert state.attributes["device_class"] == CoverDeviceClass.WINDOW
    assert state.attributes["supported_features"] & CoverEntityFeature.SET_POSITION

    await hass.services.async_call(
        "cover",
        "set_cover_position",
        {"entity_id": entity_id, "position": 30},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=2,
        # the panel's CurrentState.latch is False: not currently latched, so
        # no `latch` kwarg is needed to unlatch it for the move.
        command=clusters.ClosureDimension.Commands.SetTarget(position=7000),
        timed_request_timeout_ms=1000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_closure_shutter"])
async def test_closure_cover_shutter(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """A single Lift-only panel (roller shutter) exposes position, not tilt."""
    entity_id = hass.states.async_all(Platform.COVER)[0].entity_id
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["device_class"] == CoverDeviceClass.SHUTTER
    assert state.attributes["supported_features"] & CoverEntityFeature.SET_POSITION
    assert not (
        state.attributes["supported_features"] & CoverEntityFeature.SET_TILT_POSITION
    )

    await hass.services.async_call(
        "cover",
        "set_cover_position",
        {"entity_id": entity_id, "position": 30},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=2,
        command=clusters.ClosureDimension.Commands.SetTarget(
            position=7000, latch=False
        ),
        timed_request_timeout_ms=1000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_closure_shutter"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            # Same panel as test_closure_cover_shutter, but with Positioning
            # dropped from its FeatureMap while MotionLatching stays: Matter
            # permits a ClosureDimension panel to support MotionLatching
            # without Positioning (a latch-only panel, e.g. a simple door
            # that only locks/unlocks and has no continuous opening amount).
            "2/261/65532": (
                clusters.ClosureDimension.Bitmaps.Feature.kMotionLatching
                | clusters.ClosureDimension.Bitmaps.Feature.kTranslation
                | clusters.ClosureDimension.Bitmaps.Feature.kSpeed
            )
        }
    ],
)
async def test_closure_cover_latch_only_panel_excluded(
    hass: HomeAssistant,
    matter_node: MatterNode,
) -> None:
    """A latch-only ClosurePanel (MotionLatching, no Positioning) exposes no position.

    Such a panel must not be surfaced as the POSITION (or TILT) role: doing
    so would advertise SET_POSITION and send a non-conformant `position`
    field via SetTarget to a panel that doesn't support Positioning.
    """
    entity_id = hass.states.async_all(Platform.COVER)[0].entity_id
    state = hass.states.get(entity_id)
    assert state
    assert "current_position" not in state.attributes
    assert not (
        state.attributes["supported_features"] & CoverEntityFeature.SET_POSITION
    )
    assert not (
        state.attributes["supported_features"] & CoverEntityFeature.SET_TILT_POSITION
    )


@pytest.mark.parametrize("node_fixture", ["mock_closure_shutter"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            # Endpoint 3 is a new compose child with a Descriptor but no
            # ClosureDimension cluster. Injecting it into the closure
            # endpoint's PartsList exercises the guard that skips a compose
            # child that isn't a ClosureDimension panel. It is not added to
            # endpoint 0's PartsList, so it doesn't contend with endpoint 2
            # for the closure endpoint's parent-of-closest-family vote.
            "1/29/3": [2, 3],
            "3/29/3": [],
        }
    ],
)
async def test_closure_cover_ignores_non_closure_dimension_compose_child(
    hass: HomeAssistant,
    matter_node: MatterNode,
) -> None:
    """A compose child without a ClosureDimension cluster is skipped, not errored."""
    entity_id = hass.states.async_all(Platform.COVER)[0].entity_id
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["supported_features"] & CoverEntityFeature.SET_POSITION


@pytest.mark.parametrize("node_fixture", ["mock_closure_venetian_blinds"])
async def test_closure_cover_duplicate_panel_role_warns_and_keeps_first(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that two panels claiming the same role log a warning, first wins.

    Silently letting whichever panel enumerates last win would make behavior
    depend on PartsList order instead of being deterministic and visible.
    """
    entity_id = hass.states.async_all(Platform.COVER)[0].entity_id
    state = hass.states.get(entity_id)
    assert state

    # Retag the Tilt panel (endpoint 3) as Lift too, so both endpoint 2 and
    # endpoint 3 now claim the POSITION role. TagList isn't watched, so
    # `_closure_panels` only picks this up on its next (live) access below.
    set_node_attribute(
        matter_node,
        3,
        clusters.Descriptor.id,
        clusters.Descriptor.Attributes.TagList.attribute_id,
        [{"1": NAMESPACE_CLOSURE_PANEL, "2": 0}],
    )

    await hass.services.async_call(
        "cover",
        "set_cover_position",
        {"entity_id": entity_id, "position": 30},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=2,
        command=clusters.ClosureDimension.Commands.SetTarget(
            position=7000, latch=False
        ),
        timed_request_timeout_ms=1000,
    )
    assert (
        f"Node {matter_node.node_id} endpoint 1 has multiple ClosurePanel"
        " children reporting the POSITION role" in caplog.text
    )


async def test_closure_cover_duplicate_panel_role_warns_at_setup(
    hass: HomeAssistant,
    matter_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the duplicate-panel-role warning names the node when it fires at setup.

    The first `_closure_panels` access happens before the entity has an
    entity_id, so the warning must identify the device via the node/endpoint
    IDs, not `self.entity_id` (which would log `None` and never recover,
    since the role is marked as already warned about). Setup (where this
    first access happens) must run inside the test body, after `caplog` has
    started capturing - not via the `matter_node` fixture, which runs before.
    """
    node = await setup_integration_with_node_fixture(
        hass,
        "mock_closure_venetian_blinds",
        matter_client,
        # Both endpoints 2 and 3 already claim the POSITION role at setup,
        # before `_update_from_device` (called from `MatterEntity.__init__`)
        # has an entity_id to log.
        {"3/29/4": [{"1": NAMESPACE_CLOSURE_PANEL, "2": 0}]},
    )
    assert (
        f"Node {node.node_id} endpoint 1 has multiple ClosurePanel"
        " children reporting the POSITION role" in caplog.text
    )


@pytest.mark.parametrize("node_fixture", ["mock_closure_tilt_only"])
async def test_closure_cover_tilt_only(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """A single Tilt-only panel (no Lift/Sliding/Rotate) exposes tilt, not position."""
    entity_id = hass.states.async_all(Platform.COVER)[0].entity_id
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["device_class"] == CoverDeviceClass.WINDOW
    assert "current_position" not in state.attributes
    assert not (
        state.attributes["supported_features"] & CoverEntityFeature.SET_POSITION
    )
    assert state.attributes["supported_features"] & CoverEntityFeature.SET_TILT_POSITION

    await hass.services.async_call(
        "cover",
        "set_cover_tilt_position",
        {"entity_id": entity_id, "tilt_position": 30},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=2,
        command=clusters.ClosureDimension.Commands.SetTarget(
            position=7000, latch=False
        ),
        timed_request_timeout_ms=1000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_closure_gate"])
async def test_closure_cover_gate(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """A single-endpoint Closure with no ClosurePanel children (a sliding gate)."""
    entity_id = hass.states.async_all(Platform.COVER)[0].entity_id
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["device_class"] == CoverDeviceClass.GATE
    assert (
        state.attributes["supported_features"]
        & (CoverEntityFeature.SET_POSITION | CoverEntityFeature.SET_TILT_POSITION)
        == 0
    )

    # the fixture is already fully closed and latched: closing it again must
    # not send a command, since doing so would unlatch (desecure) the gate
    # for no reason.
    await hass.services.async_call(
        "cover",
        "close_cover",
        {"entity_id": entity_id},
        blocking=True,
    )
    assert matter_client.send_device_command.call_count == 0

    await hass.services.async_call(
        "cover",
        "open_cover",
        {"entity_id": entity_id},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        # this fixture supports MotionLatching (FeatureMap includes it) and
        # is currently latched: unlatching is needed for this actual move
        command=clusters.ClosureControl.Commands.MoveTo(
            position=clusters.ClosureControl.Enums.TargetPositionEnum.kMoveToFullyOpen,
            latch=False,
        ),
        timed_request_timeout_ms=1000,
    )
    matter_client.send_device_command.reset_mock()

    # the mock client doesn't simulate the device acting on the open command,
    # so reflect it in OverallCurrentState for the close command below to see
    # an actual move is needed.
    set_node_attribute(
        matter_node,
        1,
        clusters.ClosureControl.id,
        clusters.ClosureControl.Attributes.OverallCurrentState.attribute_id,
        {
            0: clusters.ClosureControl.Enums.CurrentPositionEnum.kFullyOpened.value,
            1: True,
        },
    )
    await hass.services.async_call(
        "cover",
        "close_cover",
        {"entity_id": entity_id},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.ClosureControl.Commands.MoveTo(
            position=clusters.ClosureControl.Enums.TargetPositionEnum.kMoveToFullyClosed,
            latch=False,
        ),
        timed_request_timeout_ms=1000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_closure_gate"])
async def test_closure_cover_gate_cancel_pending_open_stays_latched(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Pressing Close while a pending Open hasn't moved the gate sends Stop.

    The fixture starts fully closed and latched. A pending Open (MainState
    WaitingForMotion) hasn't moved OverallCurrentState yet, so Close targets
    the position the gate is already at, which a latched gate rejects.
    """
    entity_id = hass.states.async_all(Platform.COVER)[0].entity_id

    set_node_attribute(
        matter_node,
        1,
        clusters.ClosureControl.id,
        clusters.ClosureControl.Attributes.MainState.attribute_id,
        clusters.ClosureControl.Enums.MainStateEnum.kWaitingForMotion.value,
    )
    set_node_attribute(
        matter_node,
        1,
        clusters.ClosureControl.id,
        clusters.ClosureControl.Attributes.OverallTargetState.attribute_id,
        {
            0: clusters.ClosureControl.Enums.TargetPositionEnum.kMoveToFullyOpen.value,
            1: False,
        },
    )

    await hass.services.async_call(
        "cover",
        "close_cover",
        {"entity_id": entity_id},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.ClosureControl.Commands.Stop(),
    )


@pytest.mark.parametrize("node_fixture", ["mock_closure_gate"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            # Instantaneous is incompatible with Speed (PS & !IS).
            "1/260/65532": (
                43 & ~clusters.ClosureControl.Bitmaps.Feature.kSpeed
                | clusters.ClosureControl.Bitmaps.Feature.kInstantaneous
            ),
            # Remove the unsupported Speed fields from both state structures.
            "1/260/3": {0: 0, 1: True, 3: True},
            "1/260/4": {0: 0, 1: True},
        }
    ],
)
@pytest.mark.usefixtures("matter_node")
async def test_closure_cover_instantaneous_has_no_stop(
    hass: HomeAssistant,
) -> None:
    """Test an Instantaneous closure doesn't advertise STOP.

    Stop is non-conformant (and rejected) on Instantaneous closures: there's
    no in-progress motion for it to interrupt.
    """
    entity_id = hass.states.async_all(Platform.COVER)[0].entity_id
    state = hass.states.get(entity_id)
    assert state
    assert not (state.attributes["supported_features"] & CoverEntityFeature.STOP)


@pytest.mark.parametrize("node_fixture", ["mock_closure_gate"])
async def test_closure_cover_instantaneous_gate_cancel_pending_open_unlatches(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test Close on a latched Instantaneous gate with a pending Open unlatches it.

    Instantaneous closures have no Stop, and MoveTo to the current position is
    rejected while latched, so MoveTo with latch=False is the only way to
    cancel the pending Open.
    """
    entity_id = hass.states.async_all(Platform.COVER)[0].entity_id

    set_node_attribute(
        matter_node,
        1,
        clusters.ClosureControl.id,
        clusters.ClosureControl.Attributes.FeatureMap.attribute_id,
        43 & ~clusters.ClosureControl.Bitmaps.Feature.kSpeed
        | clusters.ClosureControl.Bitmaps.Feature.kInstantaneous,
    )
    set_node_attribute(
        matter_node,
        1,
        clusters.ClosureControl.id,
        clusters.ClosureControl.Attributes.MainState.attribute_id,
        clusters.ClosureControl.Enums.MainStateEnum.kWaitingForMotion.value,
    )
    set_node_attribute(
        matter_node,
        1,
        clusters.ClosureControl.id,
        clusters.ClosureControl.Attributes.OverallTargetState.attribute_id,
        {
            0: clusters.ClosureControl.Enums.TargetPositionEnum.kMoveToFullyOpen.value,
            1: False,
        },
    )

    await hass.services.async_call(
        "cover",
        "close_cover",
        {"entity_id": entity_id},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.ClosureControl.Commands.MoveTo(
            position=clusters.ClosureControl.Enums.TargetPositionEnum.kMoveToFullyClosed,
            latch=False,
        ),
        timed_request_timeout_ms=1000,
    )


@pytest.mark.parametrize("node_fixture", ["mock_closure_gate"])
async def test_closure_cover_gate_close_without_main_state_sends_nothing(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test Close on a closed, latched gate with no MainState sends nothing.

    An absent MainState isn't a pending move, so the gate already at the target
    needs no command. Counting it as pending would send Stop.
    """
    entity_id = hass.states.async_all(Platform.COVER)[0].entity_id

    set_node_attribute(
        matter_node,
        1,
        clusters.ClosureControl.id,
        clusters.ClosureControl.Attributes.MainState.attribute_id,
        NullValue,
    )

    await hass.services.async_call(
        "cover",
        "close_cover",
        {"entity_id": entity_id},
        blocking=True,
    )
    matter_client.send_device_command.assert_not_called()


@pytest.mark.parametrize("node_fixture", ["mock_closure_roof_window_matterbridge"])
@pytest.mark.usefixtures("matter_node")
async def test_closure_cover_roof_window_real_device(
    hass: HomeAssistant,
) -> None:
    """A real Matterbridge roof window capture: OpenedForVentilation, not Fully*.

    OverallCurrentState can be an intermediate position (here
    OpenedForVentilation) rather than strictly FullyOpen/FullyClosed;
    is_closed should just fall through to False, not raise.
    """
    entity_id = hass.states.async_all(Platform.COVER)[0].entity_id
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["device_class"] == CoverDeviceClass.WINDOW
    assert state.state == CoverState.OPEN
    # raw percent100ths 4999 -> HA position (100 - floor(4999/100))
    assert state.attributes["current_position"] == 51


@pytest.mark.parametrize("node_fixture", ["mock_closure_garage_door"])
async def test_closure_cover_unknown_current_position_state(
    hass: HomeAssistant,
    matter_node: MatterNode,
    freezer: FrozenDateTimeFactory,
    matter_client: MagicMock,
) -> None:
    """Test an out-of-range OverallCurrentState position reads as unknown.

    chip's MatterIntEnum maps an unrecognized raw value to kUnknownEnumValue
    via `_missing_` instead of raising, so a non-conformant device reporting
    a position outside CurrentPositionEnum's range must not crash and must
    read as unknown, not as open or closed.
    """
    entity_id = hass.states.async_all(Platform.COVER)[0].entity_id

    set_node_attribute(
        matter_node,
        1,
        clusters.ClosureControl.id,
        clusters.ClosureControl.Attributes.OverallCurrentState.attribute_id,
        {0: 99},
    )
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize("node_fixture", ["mock_closure_venetian_blinds"])
async def test_closure_cover_feature_map_subscription_on_all_children(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that FeatureMap changes are subscribed on all ClosureDimension children.

    A latch-only panel (MotionLatching but no Positioning) is initially excluded
    from position/tilt features. When its FeatureMap is updated to include
    Positioning, it should be detected and subscriptions refreshed. This test
    verifies that child FeatureMap subscriptions are maintained for ALL
    ClosureDimension children, not just those with Positioning.
    """
    cover_states = hass.states.async_all(Platform.COVER)
    assert len(cover_states) == 1
    entity_id = cover_states[0].entity_id

    state = hass.states.get(entity_id)
    assert state
    supported_mask = (
        CoverEntityFeature.OPEN
        | CoverEntityFeature.CLOSE
        | CoverEntityFeature.STOP
        | CoverEntityFeature.SET_POSITION
        | CoverEntityFeature.SET_TILT_POSITION
    )
    assert state.attributes["supported_features"] & supported_mask == supported_mask

    # The venetian blinds fixture has two panels: Lift (endpoint 2) with
    # Positioning, and Tilt (endpoint 3) with Positioning. Remove Positioning
    # from the Tilt panel to make it latch-only (excluded from position features).
    set_node_attribute(
        matter_node,
        3,
        clusters.ClosureDimension.id,
        clusters.ClosureDimension.Attributes.FeatureMap.attribute_id,
        95 & ~clusters.ClosureDimension.Bitmaps.Feature.kPositioning,
    )
    # Trigger only the Tilt panel's FeatureMap subscription update
    await trigger_subscription_callback_debounced(
        hass,
        freezer,
        matter_client,
        node_id=matter_node.node_id,
        attribute_path=f"3/{clusters.ClosureDimension.id}/"
        f"{clusters.ClosureDimension.Attributes.FeatureMap.attribute_id}",
    )
    state = hass.states.get(entity_id)
    assert state
    # With Tilt excluded, SET_TILT_POSITION should not be supported
    assert (
        state.attributes["supported_features"] & CoverEntityFeature.SET_TILT_POSITION
        == 0
    )

    # Snapshot subscriptions made so far: the assertions below must only see
    # calls made while restoring Positioning, not the ones from setup (which
    # would pass even if the restore never re-subscribed anything).
    subscriptions_before_restore = len(matter_client.subscribe_events.call_args_list)

    # Now restore Positioning on the Tilt panel by toggling its FeatureMap
    set_node_attribute(
        matter_node,
        3,
        clusters.ClosureDimension.id,
        clusters.ClosureDimension.Attributes.FeatureMap.attribute_id,
        95,  # original with Positioning
    )
    # Trigger only the Tilt panel's FeatureMap subscription update
    await trigger_subscription_callback_debounced(
        hass,
        freezer,
        matter_client,
        node_id=matter_node.node_id,
        attribute_path=f"3/{clusters.ClosureDimension.id}/"
        f"{clusters.ClosureDimension.Attributes.FeatureMap.attribute_id}",
    )
    state = hass.states.get(entity_id)
    assert state
    # Tilt should be restored
    assert state.attributes["supported_features"] & CoverEntityFeature.SET_TILT_POSITION
    # The Tilt panel becoming active again must re-add its CurrentState and
    # TargetState subscriptions, not just recompute supported_features from
    # the live TagList/FeatureMap (which would mask a stale subscription set).
    dim = clusters.ClosureDimension
    calls_since_restore = matter_client.subscribe_events.call_args_list[
        subscriptions_before_restore:
    ]
    for attribute in (dim.Attributes.CurrentState, dim.Attributes.TargetState):
        path = create_attribute_path(3, dim.id, attribute.attribute_id)
        assert any(
            call.kwargs.get("attr_path_filter") == path for call in calls_since_restore
        )


@pytest.mark.parametrize("node_fixture", ["mock_closure_venetian_blinds"])
async def test_closure_cover_refresh_subscriptions_only_on_structure_changes(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test panel subscriptions are refreshed only where panel membership can change.

    Panel membership only changes on a child's FeatureMap, the parent's own
    FeatureMap, or a node structure update (NODE_UPDATED) - never on a plain
    CurrentState/TargetState report. Refreshing on every event, and refreshing
    twice for the parent's own FeatureMap (`_on_featuremap_update` calling
    `super()`, which calls `_on_matter_event`), wastes cycles walking the
    compose map and tag lists on every single update.
    """
    entity_id = hass.states.async_all(Platform.COVER)[0].entity_id
    platform = next(
        p for p in async_get_platforms(hass, "matter") if p.domain == "cover"
    )
    entity = platform.entities[entity_id]
    refresh = MagicMock(wraps=entity._refresh_closure_panel_subscriptions)
    entity._refresh_closure_panel_subscriptions = refresh

    # a plain CurrentState report on a panel never changes panel membership
    set_node_attribute(
        matter_node,
        2,
        clusters.ClosureDimension.id,
        clusters.ClosureDimension.Attributes.CurrentState.attribute_id,
        {0: 5000, 1: True, 2: 0},
    )
    await trigger_subscription_callback_debounced(
        hass,
        freezer,
        matter_client,
        node_id=matter_node.node_id,
        attribute_path=f"2/{clusters.ClosureDimension.id}/"
        f"{clusters.ClosureDimension.Attributes.CurrentState.attribute_id}",
    )
    assert refresh.call_count == 0

    # the parent's own FeatureMap changing must refresh exactly once, not
    # twice via the super() call chain into _on_matter_event
    set_node_attribute(
        matter_node,
        1,
        clusters.ClosureControl.id,
        clusters.ClosureControl.Attributes.FeatureMap.attribute_id,
        clusters.ClosureControl.Bitmaps.Feature.kPositioning,
    )
    await trigger_subscription_callback_debounced(
        hass,
        freezer,
        matter_client,
        node_id=matter_node.node_id,
        attribute_path=f"1/{clusters.ClosureControl.id}/"
        f"{clusters.ClosureControl.Attributes.FeatureMap.attribute_id}",
    )
    assert refresh.call_count == 1


@pytest.mark.parametrize("node_fixture", ["mock_closure_tilt_only"])
async def test_closure_cover_movement_direction_from_child_targets(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test movement direction inference when the parent target is null.

    OverallTargetState is cleared during SetTarget, so the direction can only
    come from the ClosureDimension.TargetState of the active child panel.
    """
    cover_states = hass.states.async_all(Platform.COVER)
    assert len(cover_states) == 1
    entity_id = cover_states[0].entity_id

    ctrl = clusters.ClosureControl
    dim = clusters.ClosureDimension
    parent_ep = 1
    child_ep = 2  # Check against the fixture

    # The entity must subscribe to the child panel's TargetState attribute
    target_path = create_attribute_path(
        child_ep, dim.id, dim.Attributes.TargetState.attribute_id
    )
    assert any(
        call.kwargs.get("attr_path_filter") == target_path
        for call in matter_client.subscribe_events.call_args_list
    )

    # Parent is moving but has no target
    set_node_attribute(
        matter_node,
        parent_ep,
        ctrl.id,
        ctrl.Attributes.MainState.attribute_id,
        ctrl.Enums.MainStateEnum.kMoving.value,
    )
    set_node_attribute(
        matter_node,
        parent_ep,
        ctrl.id,
        ctrl.Attributes.OverallTargetState.attribute_id,
        None,
    )
    # Child panel is halfway
    set_node_attribute(
        matter_node,
        child_ep,
        dim.id,
        dim.Attributes.CurrentState.attribute_id,
        {0: 5000},
    )

    # Child target towards fully closed: movement must be inferred as closing
    set_node_attribute(
        matter_node,
        child_ep,
        dim.id,
        dim.Attributes.TargetState.attribute_id,
        {0: 10000},
    )
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSING

    # Child target towards fully open: movement must be inferred as opening
    set_node_attribute(
        matter_node,
        child_ep,
        dim.id,
        dim.Attributes.TargetState.attribute_id,
        {0: 0},
    )
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.OPENING


@pytest.mark.parametrize("node_fixture", ["mock_closure_tilt_only"])
async def test_closure_cover_slats_orientation_movement_direction(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test movement direction inference for a sole SlatsOrientation Tilt panel.

    A SlatsOrientation panel is closed at both 0% and 100% and open at 50%,
    so comparing its raw percent100ths directly (like the general monotonic
    0%=open/100%=closed panels) reports the wrong direction.
    """
    cover_states = hass.states.async_all(Platform.COVER)
    assert len(cover_states) == 1
    entity_id = cover_states[0].entity_id

    ctrl = clusters.ClosureControl
    dim = clusters.ClosureDimension
    parent_ep = 1
    child_ep = 2  # Check against the fixture

    set_node_attribute(
        matter_node,
        child_ep,
        dim.id,
        dim.Attributes.FeatureMap.attribute_id,
        (83 & ~dim.Bitmaps.Feature.kRotation)
        | dim.Bitmaps.Feature.kModulation
        | dim.Bitmaps.Feature.kUnit,
    )
    set_node_attribute(
        matter_node,
        child_ep,
        dim.id,
        dim.Attributes.ModulationType.attribute_id,
        dim.Enums.ModulationTypeEnum.kSlatsOrientation.value,
    )
    set_node_attribute(
        matter_node,
        child_ep,
        dim.id,
        dim.Attributes.Unit.attribute_id,
        dim.Enums.ClosureUnitEnum.kDegree.value,
    )
    set_node_attribute(
        matter_node,
        child_ep,
        dim.id,
        dim.Attributes.UnitRange.attribute_id,
        {0: -90, 1: 90},
    )

    # Parent is moving but has no target
    set_node_attribute(
        matter_node,
        parent_ep,
        ctrl.id,
        ctrl.Attributes.MainState.attribute_id,
        ctrl.Enums.MainStateEnum.kMoving.value,
    )
    set_node_attribute(
        matter_node,
        parent_ep,
        ctrl.id,
        ctrl.Attributes.OverallTargetState.attribute_id,
        None,
    )

    # Child panel starts fully closed (0%) and moves towards 50% (open):
    # raw percent100ths increases, but this is opening, not closing.
    set_node_attribute(
        matter_node,
        child_ep,
        dim.id,
        dim.Attributes.CurrentState.attribute_id,
        {0: 0},
    )
    set_node_attribute(
        matter_node,
        child_ep,
        dim.id,
        dim.Attributes.TargetState.attribute_id,
        {0: 5000},
    )
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.OPENING

    # Child panel starts fully open (50%) and moves towards 0% (closed):
    # raw percent100ths decreases, but this is closing, not opening.
    set_node_attribute(
        matter_node,
        child_ep,
        dim.id,
        dim.Attributes.CurrentState.attribute_id,
        {0: 5000},
    )
    set_node_attribute(
        matter_node,
        child_ep,
        dim.id,
        dim.Attributes.TargetState.attribute_id,
        {0: 0},
    )
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSING


@pytest.mark.parametrize("node_fixture", ["mock_closure_venetian_blinds"])
async def test_closure_cover_infer_movement_from_child_panels(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test movement direction inference from child panel targets.

    When movement is ongoing but OverallTargetState position is unknown,
    movement direction is inferred by comparing child panel current and
    target positions.
    """
    cover_states = hass.states.async_all(Platform.COVER)
    assert len(cover_states) == 1
    entity_id = cover_states[0].entity_id

    # Set up moving state without explicit target position (target position is unknown)
    set_node_attribute(
        matter_node,
        1,
        clusters.ClosureControl.id,
        clusters.ClosureControl.Attributes.MainState.attribute_id,
        clusters.ClosureControl.Enums.MainStateEnum.kMoving.value,
    )
    set_node_attribute(
        matter_node,
        1,
        clusters.ClosureControl.id,
        clusters.ClosureControl.Attributes.OverallTargetState.attribute_id,
        {0: clusters.ClosureControl.Enums.TargetPositionEnum.kUnknownEnumValue.value},
    )
    # Endpoint 2 (Lift panel): current position 5000, target position 3000 -> opening
    set_node_attribute(
        matter_node,
        2,
        clusters.ClosureDimension.id,
        clusters.ClosureDimension.Attributes.CurrentState.attribute_id,
        {0: 5000, 1: True, 2: 0},
    )
    set_node_attribute(
        matter_node,
        2,
        clusters.ClosureDimension.id,
        clusters.ClosureDimension.Attributes.TargetState.attribute_id,
        {0: 3000, 1: True, 2: 0},
    )
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)
    state = hass.states.get(entity_id)
    assert state
    # Since target < current (3000 < 5000), should be opening
    assert state.state == CoverState.OPENING

    # Now update to closing direction: current position 3000, target position 5000
    set_node_attribute(
        matter_node,
        2,
        clusters.ClosureDimension.id,
        clusters.ClosureDimension.Attributes.CurrentState.attribute_id,
        {0: 3000, 1: True, 2: 0},
    )
    set_node_attribute(
        matter_node,
        2,
        clusters.ClosureDimension.id,
        clusters.ClosureDimension.Attributes.TargetState.attribute_id,
        {0: 5000, 1: True, 2: 0},
    )
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)
    state = hass.states.get(entity_id)
    assert state
    # Since target > current (5000 > 3000), should be closing
    assert state.state == CoverState.CLOSING


@pytest.mark.parametrize("node_fixture", ["mock_closure_venetian_blinds"])
async def test_closure_cover_tilt_movement_is_not_opening_or_closing(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that only the Tilt panel moving doesn't report opening/closing.

    Tilt is a secondary axis: a closed venetian blind whose slats are moving
    isn't opening or closing, so direction must be inferred from the primary
    (Lift) panel, never the Tilt one.
    """
    cover_states = hass.states.async_all(Platform.COVER)
    assert len(cover_states) == 1
    entity_id = cover_states[0].entity_id

    set_node_attribute(
        matter_node,
        1,
        clusters.ClosureControl.id,
        clusters.ClosureControl.Attributes.MainState.attribute_id,
        clusters.ClosureControl.Enums.MainStateEnum.kMoving.value,
    )
    set_node_attribute(
        matter_node,
        1,
        clusters.ClosureControl.id,
        clusters.ClosureControl.Attributes.OverallTargetState.attribute_id,
        {0: clusters.ClosureControl.Enums.TargetPositionEnum.kUnknownEnumValue.value},
    )
    # Lift panel (endpoint 2) is stationary: current == target.
    set_node_attribute(
        matter_node,
        2,
        clusters.ClosureDimension.id,
        clusters.ClosureDimension.Attributes.CurrentState.attribute_id,
        {0: 10000, 1: True, 2: 0},
    )
    set_node_attribute(
        matter_node,
        2,
        clusters.ClosureDimension.id,
        clusters.ClosureDimension.Attributes.TargetState.attribute_id,
        {0: 10000, 1: True, 2: 0},
    )
    # Only the Tilt panel (endpoint 3) is moving.
    set_node_attribute(
        matter_node,
        3,
        clusters.ClosureDimension.id,
        clusters.ClosureDimension.Attributes.CurrentState.attribute_id,
        {0: 5000, 1: False, 2: 0},
    )
    set_node_attribute(
        matter_node,
        3,
        clusters.ClosureDimension.id,
        clusters.ClosureDimension.Attributes.TargetState.attribute_id,
        {0: 0, 1: False, 2: 0},
    )
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSED


@pytest.mark.parametrize("node_fixture", ["mock_closure_garage_door"])
async def test_closure_cover_movement_direction_without_panels(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test direction inference for a panel-less closure moving to a partial target.

    Pedestrian/Ventilation/Signature targets have no percent100ths position
    to compare against on a closure without panels, so direction can only be
    inferred from the unambiguous extremes of the current position.
    """
    cover_states = hass.states.async_all(Platform.COVER)
    assert len(cover_states) == 1
    entity_id = cover_states[0].entity_id

    ctrl = clusters.ClosureControl

    # Fully closed, moving to a Ventilation position: must read as opening.
    set_node_attribute(
        matter_node,
        1,
        ctrl.id,
        ctrl.Attributes.OverallCurrentState.attribute_id,
        {0: ctrl.Enums.CurrentPositionEnum.kFullyClosed.value},
    )
    set_node_attribute(
        matter_node,
        1,
        ctrl.id,
        ctrl.Attributes.MainState.attribute_id,
        ctrl.Enums.MainStateEnum.kMoving.value,
    )
    set_node_attribute(
        matter_node,
        1,
        ctrl.id,
        ctrl.Attributes.OverallTargetState.attribute_id,
        {0: ctrl.Enums.TargetPositionEnum.kMoveToVentilationPosition.value},
    )
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.OPENING

    # Fully open, moving to a Ventilation position: must read as closing.
    set_node_attribute(
        matter_node,
        1,
        ctrl.id,
        ctrl.Attributes.OverallCurrentState.attribute_id,
        {0: ctrl.Enums.CurrentPositionEnum.kFullyOpened.value},
    )
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSING


@pytest.mark.parametrize(
    ("node_fixture", "entity_id", "feature_map", "expected_state"),
    [
        # a covering that tilts without being position aware on tilt: the lift
        # sitting at its target says nothing about whether the tilt is moving
        pytest.param(
            "mock_window_covering_pa_lift",
            "cover.longan_link_wncv_da01",
            0b00111,
            CoverState.CLOSING,
            id="tilt_not_position_aware",
        ),
        # the same, with tilt positions exposed regardless
        pytest.param(
            "mock_window_covering_full",
            "cover.mock_full_window_covering",
            0b00111,
            CoverState.CLOSING,
            id="tilt_not_position_aware_positions_exposed",
        ),
        # a covering which is not position aware on lift but exposes lift
        # positions regardless
        pytest.param(
            "mock_window_covering_pa_lift",
            "cover.longan_link_wncv_da01",
            0b00001,
            CoverState.CLOSING,
            id="lift_not_position_aware_positions_exposed",
        ),
        # a covering claiming to be position aware on tilt without exposing
        # the tilt position attributes
        pytest.param(
            "mock_window_covering_pa_lift",
            "cover.longan_link_wncv_da01",
            0b10111,
            CoverState.CLOSING,
            id="tilt_positions_missing",
        ),
        # the Shelly 2PM Gen4 exposes null tilt positions without supporting
        # tilt, which must not keep the lift from being checked; the status
        # is trusted regardless (it is not masked on a first report anymore)
        pytest.param(
            "mock_window_covering_pa_lift_null_tilt",
            "cover.shelly_2pm_gen4",
            0b00101,
            CoverState.CLOSING,
            id="tilt_unsupported_null_positions",
        ),
    ],
)
async def test_cover_moving_status_axis_selection(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    feature_map: int,
    expected_state: str,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the axes compared against their target follow the FeatureMap."""

    set_node_attribute(matter_node, 1, 258, 65532, feature_map)
    set_node_attribute(matter_node, 1, 258, 11, 10000)
    set_node_attribute(matter_node, 1, 258, 14, 10000)
    set_node_attribute(matter_node, 1, 258, 10, 0b001010)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected_state


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("mock_window_covering_full", "cover.mock_full_window_covering"),
    ],
)
async def test_cover_moving_status_with_unknown_tilt_position(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the lift at its target does not hide movement with an unknown tilt."""

    set_node_attribute(matter_node, 1, 258, 11, 10000)
    set_node_attribute(matter_node, 1, 258, 14, 10000)
    set_node_attribute(matter_node, 1, 258, 12, 0)
    set_node_attribute(matter_node, 1, 258, 15, None)
    set_node_attribute(matter_node, 1, 258, 10, 0b001010)
    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSING


async def test_closure_cover_panel_endpoint_removed(
    hass: HomeAssistant,
    matter_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a removed child panel endpoint doesn't raise KeyError.

    ENDPOINT_REMOVED pops the endpoint from `node.endpoints` but keeps the
    child id in the node's compose map, so `get_compose_child_ids()` still
    returns it. The adapter deliberately keeps a composed device and its
    entities when only a part endpoint is removed, so this cover entity's
    next update must not crash on the now-missing endpoint.
    """
    matter_node = await setup_integration_with_node_fixture(
        hass, "mock_closure_venetian_blinds", matter_client
    )
    cover_states = hass.states.async_all(Platform.COVER)
    assert len(cover_states) == 1
    entity_id = cover_states[0].entity_id

    # Simulate ENDPOINT_REMOVED for the Tilt panel (endpoint 3): dropped from
    # node.endpoints while the compose map still references it.
    del matter_node.endpoints[3]

    await trigger_subscription_callback_debounced(hass, freezer, matter_client)

    state = hass.states.get(entity_id)
    assert state
    # The Lift panel (endpoint 2) is unaffected.
    assert state.attributes["supported_features"] & CoverEntityFeature.SET_POSITION


async def test_closure_cover_unload_does_not_double_unsubscribe(
    hass: HomeAssistant,
    matter_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test unloading the entry doesn't double-unsubscribe a dropped child path.

    Each per-path child subscription used to be unsubscribed explicitly when
    its path dropped out of `_closure_panel_subscriptions`, while also having
    been registered with `async_on_remove`, so the base class called it again
    on entity removal. The real client's unsubscribe does
    `self._subscribers[key].remove(callback)`, which raises `ValueError` the
    second time.
    """
    subscribers: dict[str, list[Callable[..., None]]] = {}

    def fake_subscribe_events(
        callback: Callable[..., None],
        event_filter: EventType | None = None,
        node_filter: int | None = None,
        attr_path_filter: str | None = None,
    ) -> Callable[[], None]:
        """Mimic the real client's per-key subscriber list and unsubscribe."""
        key = f"{event_filter}/{node_filter}/{attr_path_filter}"
        subs = subscribers.setdefault(key, [])
        subs.append(callback)

        def unsubscribe() -> None:
            subs.remove(callback)

        return unsubscribe

    matter_client.subscribe_events.side_effect = fake_subscribe_events

    matter_node = await setup_integration_with_node_fixture(
        hass, "mock_closure_venetian_blinds", matter_client
    )

    # Drop Positioning on the Tilt panel (endpoint 3): its CurrentState and
    # TargetState subscriptions get unsubscribed and removed from the dict,
    # while their `async_on_remove` registrations stay behind.
    set_node_attribute(
        matter_node,
        3,
        clusters.ClosureDimension.id,
        clusters.ClosureDimension.Attributes.FeatureMap.attribute_id,
        95 & ~clusters.ClosureDimension.Bitmaps.Feature.kPositioning,
    )
    await trigger_subscription_callback_debounced(
        hass,
        freezer,
        matter_client,
        node_id=matter_node.node_id,
        attribute_path=f"3/{clusters.ClosureDimension.id}/"
        f"{clusters.ClosureDimension.Attributes.FeatureMap.attribute_id}",
    )

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED
    # entity_platform.EntityPlatform.async_reset logs and swallows any
    # exception raised while removing an entity, so the double-unsubscribe
    # surfaces only as this error, not as a propagated exception.
    assert "Error while removing entity" not in caplog.text


@pytest.mark.parametrize("node_fixture", ["mock_closure_venetian_blinds"])
async def test_closure_cover_set_position_without_panel_raises(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test setting position raises when its panel can no longer be resolved.

    `_refresh_closure_panel_subscriptions` only subscribes to FeatureMap,
    CurrentState and TargetState, never a panel's TagList. If a panel's role
    tag changes, `supported_features` (last computed from the panels seen at
    that time) stays stale and still advertises SET_POSITION, while
    `_closure_panels` - resolved fresh from the current TagList on every
    call - no longer finds a POSITION role. The service call must surface
    this as an error, not silently no-op.
    """
    entity_id = hass.states.async_all(Platform.COVER)[0].entity_id

    # Retag the Lift panel (endpoint 2) away from the Closure Panel "Lift"
    # role, without notifying any subscription (TagList isn't watched), so
    # supported_features stays stale while live panel resolution changes.
    set_node_attribute(
        matter_node,
        2,
        clusters.Descriptor.id,
        clusters.Descriptor.Attributes.TagList.attribute_id,
        [{"0": None, "1": NAMESPACE_CLOSURE_PANEL, "2": 99, "3": "Unknown"}],
    )

    with pytest.raises(HomeAssistantError) as exc:
        await hass.services.async_call(
            "cover",
            "set_cover_position",
            {"entity_id": entity_id, "position": 30},
            blocking=True,
        )

    assert exc.value.translation_domain == "matter"
    assert exc.value.translation_key == "closure_no_position_panel"


@pytest.mark.parametrize("node_fixture", ["mock_closure_venetian_blinds"])
async def test_closure_cover_set_tilt_position_without_panel_raises(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test setting tilt raises when its Tilt panel can no longer be resolved.

    Same situation as the position case: the Tilt panel's role tag is
    changed without a subscription update, so the service must raise.
    """
    entity_id = hass.states.async_all(Platform.COVER)[0].entity_id

    set_node_attribute(
        matter_node,
        3,
        clusters.Descriptor.id,
        clusters.Descriptor.Attributes.TagList.attribute_id,
        [{"0": None, "1": NAMESPACE_CLOSURE_PANEL, "2": 99, "3": "Unknown"}],
    )

    with pytest.raises(HomeAssistantError) as exc:
        await hass.services.async_call(
            "cover",
            "set_cover_tilt_position",
            {"entity_id": entity_id, "tilt_position": 30},
            blocking=True,
        )

    assert exc.value.translation_domain == "matter"
    assert exc.value.translation_key == "closure_no_tilt_panel"


@pytest.mark.parametrize("node_fixture", ["mock_closure_venetian_blinds"])
async def test_closure_cover_node_updated_refreshes_panels(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test a NODE_UPDATED event refreshes the child panel subscriptions once."""
    entity_id = hass.states.async_all(Platform.COVER)[0].entity_id
    platform = next(
        p for p in async_get_platforms(hass, "matter") if p.domain == "cover"
    )
    entity = platform.entities[entity_id]
    refresh = MagicMock(wraps=entity._refresh_closure_panel_subscriptions)
    entity._refresh_closure_panel_subscriptions = refresh

    await trigger_subscription_callback(
        hass,
        matter_client,
        event=EventType.NODE_UPDATED,
        data=matter_node,
        node_id=matter_node.node_id,
    )
    await hass.async_block_till_done()

    assert refresh.call_count == 1
