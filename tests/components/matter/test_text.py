"""Test Matter text entities."""

from typing import Any
from unittest.mock import MagicMock, call

from chip.clusters import Objects as clusters
from matter_server.client.models.node import MatterNode
import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.text import (
    DOMAIN as TEXT_DOMAIN,
    TextService,
    TextServiceArgument,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from .common import set_node_attribute_and_notify, snapshot_matter_entities

LABEL_ENTITY_ID = "text.mock_generic_switch_label_1"
EVENT_ENTITY_ID = "event.mock_generic_switch_button_lights"


@pytest.fixture
def platform() -> Platform:
    """Return the platform under test."""
    return Platform.TEXT


@pytest.mark.usefixtures("matter_devices")
async def test_texts(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test texts."""
    snapshot_matter_entities(hass, entity_registry, snapshot, Platform.TEXT)


@pytest.mark.parametrize("node_fixture", ["mock_generic_switch_multi"])
@pytest.mark.parametrize(
    ("label_list", "value", "expected"),
    [
        pytest.param(
            [{"0": "Room", "1": "Hall"}, {"0": "label", "1": "Lights"}],
            "Dinner scene",
            [
                clusters.UserLabel.Structs.LabelStruct(label="Room", value="Hall"),
                clusters.UserLabel.Structs.LabelStruct(
                    label="Label", value="Dinner scene"
                ),
            ],
            id="replace_label_keep_others",
        ),
        pytest.param(
            [{"0": "Room", "1": "Hall"}, {"0": "Label", "1": "Lights"}],
            "",
            [clusters.UserLabel.Structs.LabelStruct(label="Room", value="Hall")],
            id="empty_value_removes_label",
        ),
    ],
)
async def test_user_label_set_value(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    label_list: list[dict[str, str]],
    value: str,
    expected: list[clusters.UserLabel.Structs.LabelStruct],
) -> None:
    """Test writing the Label entry of the UserLabel LabelList."""
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=65,
        attribute_id=0,
        value=label_list,
    )
    state = hass.states.get(LABEL_ENTITY_ID)
    assert state
    assert state.state == "Lights"

    await hass.services.async_call(
        TEXT_DOMAIN,
        TextService.SET_VALUE,
        {TargetKey.ENTITY_ID: LABEL_ENTITY_ID, TextServiceArgument.VALUE: value},
        blocking=True,
    )
    assert matter_client.write_attribute.call_args_list == [
        call(node_id=matter_node.node_id, attribute_path="1/65/0", value=expected)
    ]


@pytest.mark.parametrize("node_fixture", ["mock_generic_switch_multi"])
async def test_user_label_add_label(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test a Label entry is added when the endpoint has none."""
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=65,
        attribute_id=0,
        value=[],
    )
    state = hass.states.get(LABEL_ENTITY_ID)
    assert state
    assert state.state == ""

    await hass.services.async_call(
        TEXT_DOMAIN,
        TextService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: LABEL_ENTITY_ID,
            TextServiceArgument.VALUE: "Dinner scene",
        },
        blocking=True,
    )
    assert matter_client.write_attribute.call_args_list == [
        call(
            node_id=matter_node.node_id,
            attribute_path="1/65/0",
            value=[
                clusters.UserLabel.Structs.LabelStruct(
                    label="Label", value="Dinner scene"
                )
            ],
        )
    ]


@pytest.mark.parametrize("node_fixture", ["mock_generic_switch_multi"])
@pytest.mark.usefixtures("matter_node")
async def test_user_label_too_long(
    hass: HomeAssistant,
    matter_client: MagicMock,
) -> None:
    """Test a value longer than the 16 characters of a LabelStruct is rejected."""
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            TEXT_DOMAIN,
            TextService.SET_VALUE,
            {TargetKey.ENTITY_ID: LABEL_ENTITY_ID, TextServiceArgument.VALUE: "A" * 17},
            blocking=True,
        )
    matter_client.write_attribute.assert_not_called()


@pytest.mark.parametrize("node_fixture", ["mock_generic_switch_multi"])
@pytest.mark.parametrize(
    ("label_list", "expected_name"),
    [
        pytest.param(
            [{"0": "Label", "1": "Dinner scene"}],
            "Mock Generic Switch Button (Dinner scene)",
            id="label_changed",
        ),
        pytest.param([], "Mock Generic Switch Button (1)", id="label_removed"),
    ],
)
async def test_user_label_renames_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
    label_list: list[dict[str, Any]],
    expected_name: str,
) -> None:
    """Test the entity name follows a UserLabel change from the device."""
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=65,
        attribute_id=0,
        value=label_list,
    )
    state = hass.states.get(EVENT_ENTITY_ID)
    assert state
    assert state.name == expected_name
    entry = entity_registry.async_get(EVENT_ENTITY_ID)
    assert entry
    assert entry.original_name == expected_name.removeprefix("Mock Generic Switch ")
    # The Label entity is named by its endpoint, so it keeps its name.
    state = hass.states.get(LABEL_ENTITY_ID)
    assert state
    assert state.name == "Mock Generic Switch Label (1)"


@pytest.mark.parametrize("node_fixture", ["mock_generic_switch_multi"])
async def test_user_label_keeps_user_entity_name(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test a name set by the user in Home Assistant wins over the UserLabel."""
    entity_registry.async_update_entity(EVENT_ENTITY_ID, name="My button")
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=65,
        attribute_id=0,
        value=[{"0": "Label", "1": "Dinner scene"}],
    )
    state = hass.states.get(EVENT_ENTITY_ID)
    assert state
    assert state.name == "Mock Generic Switch My button"
