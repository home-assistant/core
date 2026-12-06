"""Test service helpers."""

import asyncio
from collections.abc import Callable, Mapping
from typing import Any

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockEntity,
    MockEntityPlatform,
    RegistryEntryWithDefaults,
    mock_area_registry,
    mock_device_registry,
    mock_registry,
)

from homeassistant.components.group import Group
from homeassistant.const import (
    CONF_EXCLUDE,
    ENTITY_MATCH_ALL,
    ENTITY_MATCH_NONE,
    STATE_OFF,
    STATE_ON,
    EntityCategory,
    TargetKey,
)
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    floor_registry as fr,
    label_registry as lr,
    target,
)
from homeassistant.helpers.automation import DomainSpec, filter_by_domain_specs
from homeassistant.helpers.entity import get_supported_features
from homeassistant.helpers.group import GenericGroup
from homeassistant.helpers.typing import ConfigType
from homeassistant.setup import async_setup_component


async def set_states_and_check_target_events(
    hass: HomeAssistant,
    events: list[target.TargetStateChangedData],
    state: str,
    entities_to_set_state: list[str],
    entities_to_assert_change: list[str],
) -> None:
    """Toggle the state entities and check for events."""
    for entity_id in entities_to_set_state:
        hass.states.async_set(entity_id, state)
    await hass.async_block_till_done()

    assert len(events) == len(entities_to_assert_change)
    entities_seen = set()
    for event in events:
        state_change_event = event.state_change_event
        entities_seen.add(state_change_event.data["entity_id"])
        assert state_change_event.data["new_state"].state == state
        assert event.targeted_entity_ids == set(entities_to_assert_change)
    assert entities_seen == set(entities_to_assert_change)
    events.clear()


@pytest.fixture
def registries_mock(hass: HomeAssistant) -> None:
    """Mock including floor and area info."""
    hass.states.async_set("light.Bowl", STATE_ON)
    hass.states.async_set("light.Ceiling", STATE_OFF)
    hass.states.async_set("light.Kitchen", STATE_OFF)

    area_in_floor = ar.AreaEntry(
        id="test-area",
        name="Test area",
        aliases={},
        floor_id="test-floor",
        icon=None,
        picture=None,
        temperature_entity_id=None,
        humidity_entity_id=None,
        occupancy_entity_id=None,
    )
    area_in_floor_a = ar.AreaEntry(
        id="area-a",
        name="Area A",
        aliases={},
        floor_id="floor-a",
        icon=None,
        picture=None,
        temperature_entity_id=None,
        humidity_entity_id=None,
        occupancy_entity_id=None,
    )
    area_with_labels = ar.AreaEntry(
        id="area-with-labels",
        name="Area with labels",
        aliases={},
        floor_id=None,
        icon=None,
        labels={"label_area"},
        picture=None,
        temperature_entity_id=None,
        humidity_entity_id=None,
        occupancy_entity_id=None,
    )
    mock_area_registry(
        hass,
        {
            area_in_floor.id: area_in_floor,
            area_in_floor_a.id: area_in_floor_a,
            area_with_labels.id: area_with_labels,
        },
    )

    device_in_area = dr.DeviceEntry(
        config_entry_id="mock-config-entry", id="device-test-area", area_id="test-area"
    )
    device_no_area = dr.DeviceEntry(
        config_entry_id="mock-config-entry", id="device-no-area-id"
    )
    device_diff_area = dr.DeviceEntry(
        config_entry_id="mock-config-entry", id="device-diff-area", area_id="diff-area"
    )
    device_area_a = dr.DeviceEntry(
        config_entry_id="mock-config-entry", id="device-area-a-id", area_id="area-a"
    )
    device_has_label1 = dr.DeviceEntry(
        config_entry_id="mock-config-entry",
        id="device-has-label1-id",
        labels={"label1"},
    )
    device_has_label2 = dr.DeviceEntry(
        config_entry_id="mock-config-entry",
        id="device-has-label2-id",
        labels={"label2"},
    )
    device_has_labels = dr.DeviceEntry(
        config_entry_id="mock-config-entry",
        id="device-has-labels-id",
        labels={"label1", "label2"},
        area_id=area_with_labels.id,
    )

    mock_device_registry(
        hass,
        {
            device_in_area.id: device_in_area,
            device_no_area.id: device_no_area,
            device_diff_area.id: device_diff_area,
            device_area_a.id: device_area_a,
            device_has_label1.id: device_has_label1,
            device_has_label2.id: device_has_label2,
            device_has_labels.id: device_has_labels,
        },
    )

    entity_in_own_area = RegistryEntryWithDefaults(
        entity_id="light.in_own_area",
        unique_id="in-own-area-id",
        platform="test",
        area_id="own-area",
    )
    config_entity_in_own_area = RegistryEntryWithDefaults(
        entity_id="light.config_in_own_area",
        unique_id="config-in-own-area-id",
        platform="test",
        area_id="own-area",
        entity_category=EntityCategory.CONFIG,
    )
    hidden_entity_in_own_area = RegistryEntryWithDefaults(
        entity_id="light.hidden_in_own_area",
        unique_id="hidden-in-own-area-id",
        platform="test",
        area_id="own-area",
        hidden_by=er.RegistryEntryHider.USER,
    )
    entity_in_area = RegistryEntryWithDefaults(
        entity_id="light.in_area",
        unique_id="in-area-id",
        platform="test",
        device_id=device_in_area.id,
    )
    config_entity_in_area = RegistryEntryWithDefaults(
        entity_id="light.config_in_area",
        unique_id="config-in-area-id",
        platform="test",
        device_id=device_in_area.id,
        entity_category=EntityCategory.CONFIG,
    )
    hidden_entity_in_area = RegistryEntryWithDefaults(
        entity_id="light.hidden_in_area",
        unique_id="hidden-in-area-id",
        platform="test",
        device_id=device_in_area.id,
        hidden_by=er.RegistryEntryHider.USER,
    )
    entity_in_other_area = RegistryEntryWithDefaults(
        entity_id="light.in_other_area",
        unique_id="in-area-a-id",
        platform="test",
        device_id=device_in_area.id,
        area_id="other-area",
    )
    entity_assigned_to_area = RegistryEntryWithDefaults(
        entity_id="light.assigned_to_area",
        unique_id="assigned-area-id",
        platform="test",
        device_id=device_in_area.id,
        area_id="test-area",
    )
    entity_no_area = RegistryEntryWithDefaults(
        entity_id="light.no_area",
        unique_id="no-area-id",
        platform="test",
        device_id=device_no_area.id,
    )
    config_entity_no_area = RegistryEntryWithDefaults(
        entity_id="light.config_no_area",
        unique_id="config-no-area-id",
        platform="test",
        device_id=device_no_area.id,
        entity_category=EntityCategory.CONFIG,
    )
    hidden_entity_no_area = RegistryEntryWithDefaults(
        entity_id="light.hidden_no_area",
        unique_id="hidden-no-area-id",
        platform="test",
        device_id=device_no_area.id,
        hidden_by=er.RegistryEntryHider.USER,
    )
    entity_diff_area = RegistryEntryWithDefaults(
        entity_id="light.diff_area",
        unique_id="diff-area-id",
        platform="test",
        device_id=device_diff_area.id,
    )
    entity_in_area_a = RegistryEntryWithDefaults(
        entity_id="light.in_area_a",
        unique_id="in-area-a-id",
        platform="test",
        device_id=device_area_a.id,
        area_id="area-a",
    )
    entity_in_area_b = RegistryEntryWithDefaults(
        entity_id="light.in_area_b",
        unique_id="in-area-b-id",
        platform="test",
        device_id=device_area_a.id,
        area_id="area-b",
    )
    entity_with_my_label = RegistryEntryWithDefaults(
        entity_id="light.with_my_label",
        unique_id="with_my_label",
        platform="test",
        labels={"my-label"},
    )
    hidden_entity_with_my_label = RegistryEntryWithDefaults(
        entity_id="light.hidden_with_my_label",
        unique_id="hidden_with_my_label",
        platform="test",
        labels={"my-label"},
        hidden_by=er.RegistryEntryHider.USER,
    )
    config_entity_with_my_label = RegistryEntryWithDefaults(
        entity_id="light.config_with_my_label",
        unique_id="config_with_my_label",
        platform="test",
        labels={"my-label"},
        entity_category=EntityCategory.CONFIG,
    )
    diag_entity_with_my_label = RegistryEntryWithDefaults(
        entity_id="light.diag_with_my_label",
        unique_id="diag_with_my_label",
        platform="test",
        labels={"my-label"},
        entity_category=EntityCategory.DIAGNOSTIC,
    )
    entity_with_label1_from_device = RegistryEntryWithDefaults(
        entity_id="light.with_label1_from_device",
        unique_id="with_label1_from_device",
        platform="test",
        device_id=device_has_label1.id,
    )
    entity_with_label1_from_device_and_different_area = RegistryEntryWithDefaults(
        entity_id="light.with_label1_from_device_diff_area",
        unique_id="with_label1_from_device_diff_area",
        platform="test",
        device_id=device_has_label1.id,
        area_id=area_in_floor_a.id,
    )
    entity_with_label1_and_label2_from_device = RegistryEntryWithDefaults(
        entity_id="light.with_label1_and_label2_from_device",
        unique_id="with_label1_and_label2_from_device",
        platform="test",
        labels={"label1"},
        device_id=device_has_label2.id,
    )
    entity_with_labels_from_device = RegistryEntryWithDefaults(
        entity_id="light.with_labels_from_device",
        unique_id="with_labels_from_device",
        platform="test",
        device_id=device_has_labels.id,
    )
    mock_registry(
        hass,
        {
            entity_in_own_area.entity_id: entity_in_own_area,
            config_entity_in_own_area.entity_id: config_entity_in_own_area,
            hidden_entity_in_own_area.entity_id: hidden_entity_in_own_area,
            entity_in_area.entity_id: entity_in_area,
            config_entity_in_area.entity_id: config_entity_in_area,
            hidden_entity_in_area.entity_id: hidden_entity_in_area,
            entity_in_other_area.entity_id: entity_in_other_area,
            entity_assigned_to_area.entity_id: entity_assigned_to_area,
            entity_no_area.entity_id: entity_no_area,
            config_entity_no_area.entity_id: config_entity_no_area,
            hidden_entity_no_area.entity_id: hidden_entity_no_area,
            entity_diff_area.entity_id: entity_diff_area,
            entity_in_area_a.entity_id: entity_in_area_a,
            entity_in_area_b.entity_id: entity_in_area_b,
            config_entity_with_my_label.entity_id: config_entity_with_my_label,
            diag_entity_with_my_label.entity_id: diag_entity_with_my_label,
            entity_with_label1_and_label2_from_device.entity_id: (
                entity_with_label1_and_label2_from_device
            ),
            entity_with_label1_from_device.entity_id: entity_with_label1_from_device,
            entity_with_label1_from_device_and_different_area.entity_id: (
                entity_with_label1_from_device_and_different_area
            ),
            entity_with_labels_from_device.entity_id: entity_with_labels_from_device,
            entity_with_my_label.entity_id: entity_with_my_label,
            hidden_entity_with_my_label.entity_id: hidden_entity_with_my_label,
        },
    )


@pytest.mark.parametrize(
    ("selector_config", "expand_group", "expected_selected"),
    [
        (
            {
                TargetKey.ENTITY_ID: ENTITY_MATCH_NONE,
                TargetKey.AREA_ID: ENTITY_MATCH_NONE,
                TargetKey.FLOOR_ID: ENTITY_MATCH_NONE,
                TargetKey.LABEL_ID: ENTITY_MATCH_NONE,
            },
            False,
            target.SelectedEntities(),
        ),
        (
            {TargetKey.ENTITY_ID: "light.bowl"},
            False,
            target.SelectedEntities(referenced={"light.bowl"}),
        ),
        (
            {TargetKey.ENTITY_ID: "group.test"},
            True,
            target.SelectedEntities(referenced={"light.ceiling", "light.kitchen"}),
        ),
        (
            {TargetKey.ENTITY_ID: "group.test"},
            False,
            target.SelectedEntities(referenced={"group.test"}),
        ),
        (
            {TargetKey.AREA_ID: "own-area"},
            False,
            target.SelectedEntities(
                indirectly_referenced={"light.in_own_area"},
                referenced_areas={"own-area"},
                missing_areas={"own-area"},
            ),
        ),
        (
            {TargetKey.AREA_ID: "test-area"},
            False,
            target.SelectedEntities(
                indirectly_referenced={
                    "light.in_area",
                    "light.assigned_to_area",
                },
                referenced_areas={"test-area"},
                referenced_devices={"device-test-area"},
            ),
        ),
        (
            {TargetKey.AREA_ID: ["test-area", "diff-area"]},
            False,
            target.SelectedEntities(
                indirectly_referenced={
                    "light.in_area",
                    "light.diff_area",
                    "light.assigned_to_area",
                },
                referenced_areas={"test-area", "diff-area"},
                referenced_devices={"device-diff-area", "device-test-area"},
                missing_areas={"diff-area"},
            ),
        ),
        (
            {TargetKey.DEVICE_ID: "device-no-area-id"},
            False,
            target.SelectedEntities(
                indirectly_referenced={"light.no_area"},
                referenced_devices={"device-no-area-id"},
            ),
        ),
        (
            {TargetKey.DEVICE_ID: "device-area-a-id"},
            False,
            target.SelectedEntities(
                indirectly_referenced={"light.in_area_a", "light.in_area_b"},
                referenced_devices={"device-area-a-id"},
            ),
        ),
        (
            {TargetKey.FLOOR_ID: "test-floor"},
            False,
            target.SelectedEntities(
                indirectly_referenced={"light.in_area", "light.assigned_to_area"},
                referenced_devices={"device-test-area"},
                referenced_areas={"test-area"},
                missing_floors={"test-floor"},
            ),
        ),
        (
            {TargetKey.FLOOR_ID: ["test-floor", "floor-a"]},
            False,
            target.SelectedEntities(
                indirectly_referenced={
                    "light.in_area",
                    "light.assigned_to_area",
                    "light.in_area_a",
                    "light.with_label1_from_device_diff_area",
                },
                referenced_devices={"device-area-a-id", "device-test-area"},
                referenced_areas={"area-a", "test-area"},
                missing_floors={"floor-a", "test-floor"},
            ),
        ),
        (
            {TargetKey.LABEL_ID: "my-label"},
            False,
            target.SelectedEntities(
                indirectly_referenced={
                    "light.with_my_label",
                    "light.config_with_my_label",
                    "light.diag_with_my_label",
                },
                missing_labels={"my-label"},
            ),
        ),
        (
            {TargetKey.LABEL_ID: "label1"},
            False,
            target.SelectedEntities(
                indirectly_referenced={
                    "light.with_label1_from_device",
                    "light.with_label1_from_device_diff_area",
                    "light.with_labels_from_device",
                    "light.with_label1_and_label2_from_device",
                },
                referenced_devices={"device-has-label1-id", "device-has-labels-id"},
                missing_labels={"label1"},
            ),
        ),
        (
            {TargetKey.LABEL_ID: ["label2"]},
            False,
            target.SelectedEntities(
                indirectly_referenced={
                    "light.with_labels_from_device",
                    "light.with_label1_and_label2_from_device",
                },
                referenced_devices={"device-has-label2-id", "device-has-labels-id"},
                missing_labels={"label2"},
            ),
        ),
        (
            {TargetKey.LABEL_ID: ["label_area"]},
            False,
            target.SelectedEntities(
                indirectly_referenced={"light.with_labels_from_device"},
                referenced_devices={"device-has-labels-id"},
                referenced_areas={"area-with-labels"},
                missing_labels={"label_area"},
            ),
        ),
    ],
)
@pytest.mark.usefixtures("registries_mock")
async def test_extract_referenced_entity_ids(
    hass: HomeAssistant,
    selector_config: ConfigType,
    expand_group: bool,
    expected_selected: target.SelectedEntities,
) -> None:
    """Test extract_entity_ids method."""
    hass.states.async_set("light.Bowl", STATE_ON)
    hass.states.async_set("light.Ceiling", STATE_OFF)
    hass.states.async_set("light.Kitchen", STATE_OFF)

    assert await async_setup_component(hass, "group", {})
    await hass.async_block_till_done()
    await Group.async_create_group(
        hass,
        "test",
        created_by_service=False,
        entity_ids=["light.Ceiling", "light.Kitchen"],
        icon=None,
        mode=None,
        object_id=None,
        order=None,
        context=None,
    )

    target_selection = target.TargetSelection(selector_config)
    assert (
        target.async_extract_referenced_entity_ids(
            hass, target_selection, expand_group=expand_group
        )
        == expected_selected
    )


@pytest.mark.parametrize(
    ("selector_config", "expand_group", "expected_selected"),
    [
        # An exclude block on its own doesn't target anything
        (
            {CONF_EXCLUDE: {TargetKey.ENTITY_ID: "light.bowl"}},
            False,
            target.SelectedEntities(),
        ),
        # Excludes win over explicitly referenced entities
        (
            {
                TargetKey.ENTITY_ID: ["light.bowl", "light.kitchen"],
                CONF_EXCLUDE: {TargetKey.ENTITY_ID: "light.kitchen"},
            },
            False,
            target.SelectedEntities(referenced={"light.bowl"}),
        ),
        # Groups in the exclude block are expanded like the included entities
        (
            {
                TargetKey.ENTITY_ID: "group.test",
                CONF_EXCLUDE: {TargetKey.ENTITY_ID: "group.test"},
            },
            True,
            target.SelectedEntities(),
        ),
        (
            {
                TargetKey.ENTITY_ID: ["light.bowl", "light.kitchen"],
                CONF_EXCLUDE: {TargetKey.ENTITY_ID: "group.test"},
            },
            True,
            target.SelectedEntities(referenced={"light.bowl"}),
        ),
        (
            {
                TargetKey.ENTITY_ID: ["group.test", "light.kitchen"],
                CONF_EXCLUDE: {TargetKey.ENTITY_ID: "group.test"},
            },
            False,
            target.SelectedEntities(referenced={"light.kitchen"}),
        ),
        (
            {
                TargetKey.AREA_ID: "test-area",
                CONF_EXCLUDE: {TargetKey.ENTITY_ID: "light.in_area"},
            },
            False,
            target.SelectedEntities(
                indirectly_referenced={"light.assigned_to_area"},
                referenced_areas={"test-area"},
                referenced_devices={"device-test-area"},
            ),
        ),
        (
            {
                TargetKey.AREA_ID: "test-area",
                CONF_EXCLUDE: {TargetKey.DEVICE_ID: "device-test-area"},
            },
            False,
            target.SelectedEntities(referenced_areas={"test-area"}),
        ),
        (
            {
                TargetKey.FLOOR_ID: ["test-floor", "floor-a"],
                CONF_EXCLUDE: {TargetKey.AREA_ID: "area-a"},
            },
            False,
            target.SelectedEntities(
                indirectly_referenced={"light.in_area", "light.assigned_to_area"},
                referenced_devices={"device-test-area"},
                referenced_areas={"test-area"},
                missing_floors={"floor-a", "test-floor"},
            ),
        ),
        (
            {
                TargetKey.AREA_ID: ["test-area", "area-a"],
                CONF_EXCLUDE: {TargetKey.FLOOR_ID: "floor-a"},
            },
            False,
            target.SelectedEntities(
                indirectly_referenced={"light.in_area", "light.assigned_to_area"},
                referenced_devices={"device-test-area"},
                referenced_areas={"test-area"},
            ),
        ),
        (
            {
                TargetKey.LABEL_ID: "label1",
                CONF_EXCLUDE: {TargetKey.LABEL_ID: "label2"},
            },
            False,
            target.SelectedEntities(
                indirectly_referenced={
                    "light.with_label1_from_device",
                    "light.with_label1_from_device_diff_area",
                },
                referenced_devices={"device-has-label1-id"},
                missing_labels={"label1"},
            ),
        ),
        # Hidden entities are excluded by an area, device or label
        (
            {
                TargetKey.ENTITY_ID: "light.hidden_in_area",
                CONF_EXCLUDE: {TargetKey.AREA_ID: "test-area"},
            },
            False,
            target.SelectedEntities(),
        ),
        (
            {
                TargetKey.ENTITY_ID: "light.hidden_in_area",
                CONF_EXCLUDE: {TargetKey.DEVICE_ID: "device-test-area"},
            },
            False,
            target.SelectedEntities(),
        ),
        (
            {
                TargetKey.ENTITY_ID: "light.hidden_with_my_label",
                CONF_EXCLUDE: {TargetKey.LABEL_ID: "my-label"},
            },
            False,
            target.SelectedEntities(),
        ),
        # Missing items in the exclude block are not reported
        (
            {
                TargetKey.AREA_ID: "test-area",
                CONF_EXCLUDE: {
                    TargetKey.AREA_ID: "missing-area",
                    TargetKey.DEVICE_ID: "missing-device",
                    TargetKey.ENTITY_ID: "light.missing",
                    TargetKey.FLOOR_ID: "missing-floor",
                    TargetKey.LABEL_ID: "missing-label",
                },
            },
            False,
            target.SelectedEntities(
                indirectly_referenced={"light.in_area", "light.assigned_to_area"},
                referenced_areas={"test-area"},
                referenced_devices={"device-test-area"},
            ),
        ),
    ],
)
@pytest.mark.usefixtures("registries_mock")
async def test_extract_referenced_entity_ids_exclude(
    hass: HomeAssistant,
    selector_config: ConfigType,
    expand_group: bool,
    expected_selected: target.SelectedEntities,
) -> None:
    """Test entities matched by the exclude block are removed."""
    assert await async_setup_component(hass, "group", {})
    await hass.async_block_till_done()
    await Group.async_create_group(
        hass,
        "test",
        created_by_service=False,
        entity_ids=["light.Ceiling", "light.Kitchen"],
        icon=None,
        mode=None,
        object_id=None,
        order=None,
        context=None,
    )

    target_selection = target.TargetSelection(selector_config)
    assert (
        target.async_extract_referenced_entity_ids(
            hass, target_selection, expand_group=expand_group
        )
        == expected_selected
    )


@pytest.mark.usefixtures("registries_mock")
async def test_extract_referenced_entity_ids_exclude_non_primary(
    hass: HomeAssistant,
) -> None:
    """Test excluding an area also excludes its config entities."""
    target_selection = target.TargetSelection(
        {
            TargetKey.DEVICE_ID: "device-test-area",
            CONF_EXCLUDE: {TargetKey.AREA_ID: "test-area"},
        }
    )
    selected = target.async_extract_referenced_entity_ids(
        hass, target_selection, expand_group=False, primary_entities_only=False
    )
    assert selected.indirectly_referenced == {"light.in_other_area"}


@pytest.mark.parametrize(
    ("config", "expected_excluded"),
    [
        ({TargetKey.ENTITY_ID: "all"}, set()),
        ({TargetKey.ENTITY_ID: "all", CONF_EXCLUDE: {}}, set()),
        (
            {
                TargetKey.ENTITY_ID: "all",
                CONF_EXCLUDE: {TargetKey.AREA_ID: "test-area"},
            },
            {
                "light.in_area",
                "light.config_in_area",
                "light.hidden_in_area",
                "light.assigned_to_area",
            },
        ),
    ],
)
@pytest.mark.usefixtures("registries_mock")
async def test_extract_excluded_entity_ids(
    hass: HomeAssistant, config: ConfigType, expected_excluded: set[str]
) -> None:
    """Test extracting the entities matched by the exclude block."""
    assert (
        target.async_extract_excluded_entity_ids(hass, target.TargetSelection(config))
        == expected_excluded
    )


@pytest.mark.usefixtures("registries_mock")
async def test_explain_target(hass: HomeAssistant) -> None:
    """Test explaining what each exclude takes out of each targeted item."""
    target_selection = target.TargetSelection(
        {
            TargetKey.ENTITY_ID: ["light.hidden_in_area"],
            TargetKey.DEVICE_ID: "device-no-area-id",
            TargetKey.AREA_ID: "test-area",
            CONF_EXCLUDE: {
                TargetKey.ENTITY_ID: ["light.no_area", "light.kitchen"],
                TargetKey.DEVICE_ID: "device-test-area",
            },
        }
    )
    assert target.async_explain_target(
        hass, target_selection
    ) == target.TargetExplanation(
        includes=[
            target.TargetIncludeEntities(
                "entity", "light.hidden_in_area", {"light.hidden_in_area"}
            ),
            target.TargetIncludeEntities(
                "device",
                "device-no-area-id",
                {"light.no_area"},
                referenced_devices={"device-no-area-id"},
            ),
            # The areas and devices an item reaches, so the frontend can
            # narrow it like it does the item's own row
            target.TargetIncludeEntities(
                "area",
                "test-area",
                {"light.in_area", "light.assigned_to_area"},
                referenced_areas={"test-area"},
                referenced_devices={"device-test-area"},
            ),
        ],
        excludes=[
            # Takes nothing out of any item, so it has no effect
            target.ExcludeEffect("entity", "light.kitchen"),
            target.ExcludeEffect(
                "entity",
                "light.no_area",
                removed=[
                    target.TargetItemEntities(
                        "device", "device-no-area-id", {"light.no_area"}
                    )
                ],
            ),
            # Excludes resolve hidden entities, and one exclude can take
            # entities out of several items
            target.ExcludeEffect(
                "device",
                "device-test-area",
                removed=[
                    target.TargetItemEntities(
                        "entity", "light.hidden_in_area", {"light.hidden_in_area"}
                    ),
                    target.TargetItemEntities(
                        "area",
                        "test-area",
                        {"light.in_area", "light.assigned_to_area"},
                    ),
                ],
            ),
        ],
    )


@pytest.mark.usefixtures("registries_mock")
async def test_explain_target_without_exclude(hass: HomeAssistant) -> None:
    """Test explaining a target selection without an exclude block."""
    assert target.async_explain_target(
        hass, target.TargetSelection({TargetKey.DEVICE_ID: "device-no-area-id"})
    ) == target.TargetExplanation(
        includes=[
            target.TargetIncludeEntities(
                "device",
                "device-no-area-id",
                {"light.no_area"},
                referenced_devices={"device-no-area-id"},
            )
        ],
        excludes=[],
    )


@pytest.mark.usefixtures("registries_mock")
async def test_explain_target_all_entities(hass: HomeAssistant) -> None:
    """Test explaining an exclude when all entities are targeted."""
    hass.states.async_set("light.in_area", STATE_ON)
    explanation = target.async_explain_target(
        hass,
        target.TargetSelection(
            {TargetKey.ENTITY_ID: "all", CONF_EXCLUDE: {TargetKey.AREA_ID: "test-area"}}
        ),
    )
    assert explanation.includes == [
        target.TargetIncludeEntities(
            "entity",
            "all",
            {"light.bowl", "light.ceiling", "light.kitchen", "light.in_area"},
        )
    ]
    assert explanation.excludes == [
        target.ExcludeEffect(
            "area",
            "test-area",
            removed=[target.TargetItemEntities("entity", "all", {"light.in_area"})],
        )
    ]


@pytest.mark.parametrize(
    ("expand_group", "expected_removed"),
    [
        # The targeted group is replaced by its members
        (
            True,
            [
                target.TargetItemEntities(
                    "entity", "light.direct_group", {"light.no_area"}
                )
            ],
        ),
        # The targeted group stays, so excluding a member takes nothing out
        (False, []),
    ],
)
@pytest.mark.usefixtures("registries_mock")
async def test_explain_target_expand_group(
    hass: HomeAssistant,
    expand_group: bool,
    expected_removed: list[target.TargetItemEntities],
) -> None:
    """Test a targeted group is resolved like a call to the target does."""
    platform = MockEntityPlatform(hass, domain="light", platform_name="test")
    direct_group = MockEntity(entity_id="light.direct_group", unique_id="direct")
    direct_group.group = GenericGroup(direct_group, ["light.no_area"])
    await platform.async_add_entities([direct_group])
    await hass.async_block_till_done()

    explanation = target.async_explain_target(
        hass,
        target.TargetSelection(
            {
                TargetKey.ENTITY_ID: "light.direct_group",
                CONF_EXCLUDE: {TargetKey.ENTITY_ID: "light.no_area"},
            }
        ),
        expand_group=expand_group,
    )
    assert explanation.excludes == [
        target.ExcludeEffect("entity", "light.no_area", removed=expected_removed)
    ]


@pytest.mark.parametrize(
    ("selector_config", "non_primary_entities"),
    [
        ({TargetKey.AREA_ID: "own-area"}, {"light.config_in_own_area"}),
        ({TargetKey.DEVICE_ID: "device-no-area-id"}, {"light.config_no_area"}),
        ({TargetKey.AREA_ID: "test-area"}, {"light.config_in_area"}),
    ],
)
@pytest.mark.usefixtures("registries_mock")
async def test_extract_referenced_entity_ids_primary_entities_only(
    hass: HomeAssistant,
    selector_config: ConfigType,
    non_primary_entities: set[str],
) -> None:
    """Test primary_entities_only controls config/diagnostic entity inclusion."""
    target_selection = target.TargetSelection(selector_config)

    selected_primary = target.async_extract_referenced_entity_ids(
        hass, target_selection, expand_group=False, primary_entities_only=True
    )
    selected_all = target.async_extract_referenced_entity_ids(
        hass, target_selection, expand_group=False, primary_entities_only=False
    )

    assert (
        selected_all.indirectly_referenced
        == selected_primary.indirectly_referenced | non_primary_entities
    )
    assert non_primary_entities.isdisjoint(selected_primary.indirectly_referenced)


async def test_async_track_target_selector_state_change_event_empty_selector(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test async_track_target_selector_state_change_event with empty selector."""

    @callback
    def state_change_callback(event):
        """Handle state change events."""

    with pytest.raises(HomeAssistantError) as excinfo:
        await target.async_track_target_selector_state_change_event(
            hass, {}, state_change_callback
        )
    assert str(excinfo.value) == (
        "Target selector {} does not have any selectors defined"
    )


async def test_async_track_target_selector_state_change_event(
    hass: HomeAssistant,
) -> None:
    """Test async_track_target_selector_state_change_event with multiple targets."""
    events: list[target.TargetStateChangedData] = []

    @callback
    def state_change_callback(event: target.TargetStateChangedData):
        """Handle state change events."""
        events.append(event)

    last_state = STATE_OFF

    async def set_states_and_check_events(
        entities_to_set_state: list[str], entities_to_assert_change: list[str]
    ) -> None:
        """Toggle the state entities and check for events."""
        nonlocal last_state
        last_state = STATE_ON if last_state == STATE_OFF else STATE_OFF
        await set_states_and_check_target_events(
            hass, events, last_state, entities_to_set_state, entities_to_assert_change
        )

    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    device_reg = dr.async_get(hass)
    device_entry = device_reg.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "device_1")},
    )

    untargeted_device_entry = device_reg.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "area_device")},
    )

    entity_reg = er.async_get(hass)
    device_entity = entity_reg.async_get_or_create(
        domain="light",
        platform="test",
        unique_id="device_light",
        device_id=device_entry.id,
    ).entity_id

    untargeted_device_entity = entity_reg.async_get_or_create(
        domain="light",
        platform="test",
        unique_id="area_device_light",
        device_id=untargeted_device_entry.id,
    ).entity_id

    untargeted_entity = entity_reg.async_get_or_create(
        domain="light",
        platform="test",
        unique_id="untargeted_light",
    ).entity_id

    targeted_entity = "light.test_light"

    targeted_entities = [targeted_entity, device_entity]
    await set_states_and_check_events(targeted_entities, [])

    label = lr.async_get(hass).async_create("Test Label").label_id
    area = ar.async_get(hass).async_create("Test Area").id
    floor = fr.async_get(hass).async_create("Test Floor").floor_id

    selector_config = {
        TargetKey.ENTITY_ID: targeted_entity,
        TargetKey.DEVICE_ID: device_entry.id,
        TargetKey.AREA_ID: area,
        TargetKey.FLOOR_ID: floor,
        TargetKey.LABEL_ID: label,
    }
    unsub = await target.async_track_target_selector_state_change_event(
        hass, selector_config, state_change_callback
    )

    # Test directly targeted entity and device
    await set_states_and_check_events(targeted_entities, targeted_entities)

    # Add new entity to the targeted device -> should trigger on state change
    device_entity_2 = entity_reg.async_get_or_create(
        domain="light",
        platform="test",
        unique_id="device_light_2",
        device_id=device_entry.id,
    ).entity_id

    targeted_entities = [targeted_entity, device_entity, device_entity_2]
    await set_states_and_check_events(targeted_entities, targeted_entities)

    # Test untargeted entity -> should not trigger
    await set_states_and_check_events(
        [*targeted_entities, untargeted_entity], targeted_entities
    )

    # Add label to untargeted entity -> should trigger now
    entity_reg.async_update_entity(untargeted_entity, labels={label})
    await set_states_and_check_events(
        [*targeted_entities, untargeted_entity], [*targeted_entities, untargeted_entity]
    )

    # Remove label from untargeted entity -> should not trigger anymore
    entity_reg.async_update_entity(untargeted_entity, labels={})
    await set_states_and_check_events(
        [*targeted_entities, untargeted_entity], targeted_entities
    )

    # Add area to untargeted entity -> should trigger now
    entity_reg.async_update_entity(untargeted_entity, area_id=area)
    await set_states_and_check_events(
        [*targeted_entities, untargeted_entity], [*targeted_entities, untargeted_entity]
    )

    # Remove area from untargeted entity -> should not trigger anymore
    entity_reg.async_update_entity(untargeted_entity, area_id=None)
    await set_states_and_check_events(
        [*targeted_entities, untargeted_entity], targeted_entities
    )

    # Add area to untargeted device -> should trigger on state change
    device_reg.async_update_device(untargeted_device_entry.id, area_id=area)
    await set_states_and_check_events(
        [*targeted_entities, untargeted_device_entity],
        [*targeted_entities, untargeted_device_entity],
    )

    # Remove area from untargeted device -> should not trigger anymore
    device_reg.async_update_device(untargeted_device_entry.id, area_id=None)
    await set_states_and_check_events(
        [*targeted_entities, untargeted_device_entity], targeted_entities
    )

    # Set the untargeted area on the untargeted entity -> should not trigger
    untracked_area = ar.async_get(hass).async_create("Untargeted Area").id
    entity_reg.async_update_entity(untargeted_entity, area_id=untracked_area)
    await set_states_and_check_events(
        [*targeted_entities, untargeted_entity], targeted_entities
    )

    # Set targeted floor on the untargeted area -> should trigger now
    ar.async_get(hass).async_update(untracked_area, floor_id=floor)
    await set_states_and_check_events(
        [*targeted_entities, untargeted_entity],
        [*targeted_entities, untargeted_entity],
    )

    # Remove untargeted area from targeted floor -> should not trigger anymore
    ar.async_get(hass).async_update(untracked_area, floor_id=None)
    await set_states_and_check_events(
        [*targeted_entities, untargeted_entity], targeted_entities
    )

    # After unsubscribing, changes should not trigger
    unsub()
    await set_states_and_check_events(targeted_entities, [])


async def test_async_track_target_selector_state_change_event_filter(
    hass: HomeAssistant,
) -> None:
    """Test async_track_target_selector_state_change_event with entity filter."""
    events: list[target.TargetStateChangedData] = []

    filtered_entity = ""

    @callback
    def entity_filter(entity_ids: set[str]) -> set[str]:
        return {entity_id for entity_id in entity_ids if entity_id != filtered_entity}

    @callback
    def state_change_callback(event: target.TargetStateChangedData):
        """Handle state change events."""
        events.append(event)

    last_state = STATE_OFF

    async def set_states_and_check_events(
        entities_to_set_state: list[str], entities_to_assert_change: list[str]
    ) -> None:
        """Toggle the state entities and check for events."""
        nonlocal last_state
        last_state = STATE_ON if last_state == STATE_OFF else STATE_OFF
        await set_states_and_check_target_events(
            hass, events, last_state, entities_to_set_state, entities_to_assert_change
        )

    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    entity_reg = er.async_get(hass)

    label = lr.async_get(hass).async_create("Test Label").label_id
    label_entity = entity_reg.async_get_or_create(
        domain="light",
        platform="test",
        unique_id="label_light",
    ).entity_id
    entity_reg.async_update_entity(label_entity, labels={label})

    targeted_entity = "light.test_light"

    targeted_entities = [targeted_entity, label_entity]
    await set_states_and_check_events(targeted_entities, [])

    selector_config = {
        TargetKey.ENTITY_ID: targeted_entity,
        TargetKey.LABEL_ID: label,
    }
    unsub = await target.async_track_target_selector_state_change_event(
        hass, selector_config, state_change_callback, entity_filter
    )

    await set_states_and_check_events(
        targeted_entities, [targeted_entity, label_entity]
    )

    filtered_entity = targeted_entity
    # Fire an event so that the targeted entities are re-evaluated
    hass.bus.async_fire(
        er.EVENT_ENTITY_REGISTRY_UPDATED,
        {
            "action": "update",
            "entity_id": "light.other",
            "changes": {},
        },
    )
    await set_states_and_check_events([targeted_entity, label_entity], [label_entity])

    filtered_entity = label_entity
    # Fire an event so that the targeted entities are re-evaluated
    hass.bus.async_fire(
        er.EVENT_ENTITY_REGISTRY_UPDATED,
        {
            "action": "update",
            "entity_id": "light.other",
            "changes": {},
        },
    )
    await set_states_and_check_events(
        [targeted_entity, label_entity], [targeted_entity]
    )

    unsub()


async def test_async_track_target_selector_state_change_event_on_entities_update(
    hass: HomeAssistant,
) -> None:
    """Test on_entities_update callback reports added and removed entities."""
    entity_updates: list[tuple[set[str], set[str], set[str]]] = []

    @callback
    def state_change_callback(event: target.TargetStateChangedData) -> None:
        """Handle state change events."""

    @callback
    def on_entities_update(
        added: set[str],
        removed: set[str],
        entity_states: Mapping[str, State | None],
    ) -> None:
        """Track entity set changes."""
        entity_updates.append((added, removed, set(entity_states)))

    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    entity_reg = er.async_get(hass)
    label_reg = lr.async_get(hass)
    label = label_reg.async_create("Track Test")

    entity_a = entity_reg.async_get_or_create(
        domain="light", platform="test", unique_id="track_a"
    )
    entity_b = entity_reg.async_get_or_create(
        domain="light", platform="test", unique_id="track_b"
    )

    # entity_a starts with the label
    entity_reg.async_update_entity(entity_a.entity_id, labels={label.label_id})

    hass.states.async_set(entity_a.entity_id, STATE_ON)
    hass.states.async_set(entity_b.entity_id, STATE_ON)
    await hass.async_block_till_done()

    unsub = await target.async_track_target_selector_state_change_event(
        hass,
        {TargetKey.LABEL_ID: label.label_id},
        state_change_callback,
        on_entities_update=on_entities_update,
    )

    # Initial setup fires on_entities_update with all entities as "added".
    # The states mapping covers the currently targeted entities.
    assert len(entity_updates) == 1
    assert entity_updates[-1] == ({entity_a.entity_id}, set(), {entity_a.entity_id})
    entity_updates.clear()

    # Add label to entity_b → added
    entity_reg.async_update_entity(entity_b.entity_id, labels={label.label_id})
    await hass.async_block_till_done()

    assert len(entity_updates) == 1
    assert entity_updates[-1] == (
        {entity_b.entity_id},
        set(),
        {entity_a.entity_id, entity_b.entity_id},
    )
    entity_updates.clear()

    # Remove label from entity_a → removed
    entity_reg.async_update_entity(entity_a.entity_id, labels=set())
    await hass.async_block_till_done()

    assert len(entity_updates) == 1
    assert entity_updates[-1] == (set(), {entity_a.entity_id}, {entity_b.entity_id})
    entity_updates.clear()

    # Remove label from entity_b → removed
    entity_reg.async_update_entity(entity_b.entity_id, labels=set())
    await hass.async_block_till_done()

    assert len(entity_updates) == 1
    assert entity_updates[-1] == (set(), {entity_b.entity_id}, set())
    entity_updates.clear()

    # Re-add both labels at once — entity_a first, then entity_b
    entity_reg.async_update_entity(entity_a.entity_id, labels={label.label_id})
    await hass.async_block_till_done()
    entity_reg.async_update_entity(entity_b.entity_id, labels={label.label_id})
    await hass.async_block_till_done()

    assert len(entity_updates) == 2
    assert entity_updates[0] == ({entity_a.entity_id}, set(), {entity_a.entity_id})
    assert entity_updates[1] == (
        {entity_b.entity_id},
        set(),
        {entity_a.entity_id, entity_b.entity_id},
    )
    entity_updates.clear()

    # After unsubscribing, no more callbacks
    unsub()
    entity_reg.async_update_entity(entity_a.entity_id, labels=set())
    await hass.async_block_till_done()
    assert len(entity_updates) == 0


async def test_async_track_target_selector_state_change_event_exclude(
    hass: HomeAssistant,
) -> None:
    """Test entities matching the exclude block are tracked dynamically."""
    entity_updates: list[tuple[set[str], set[str], set[str]]] = []

    @callback
    def state_change_callback(event: target.TargetStateChangedData) -> None:
        """Handle state change events."""

    @callback
    def on_entities_update(
        added: set[str],
        removed: set[str],
        entity_states: Mapping[str, State | None],
    ) -> None:
        """Track entity set changes."""
        entity_updates.append((added, removed, set(entity_states)))

    entity_reg = er.async_get(hass)
    label_reg = lr.async_get(hass)
    label = label_reg.async_create("Lights")
    excluded_label = label_reg.async_create("Excluded")

    entity_a = entity_reg.async_get_or_create(
        domain="light", platform="test", unique_id="track_a"
    )
    entity_b = entity_reg.async_get_or_create(
        domain="light", platform="test", unique_id="track_b"
    )
    entity_reg.async_update_entity(entity_a.entity_id, labels={label.label_id})
    entity_reg.async_update_entity(entity_b.entity_id, labels={label.label_id})

    hass.states.async_set(entity_a.entity_id, STATE_ON)
    hass.states.async_set(entity_b.entity_id, STATE_ON)
    await hass.async_block_till_done()

    unsub = await target.async_track_target_selector_state_change_event(
        hass,
        {
            TargetKey.LABEL_ID: label.label_id,
            CONF_EXCLUDE: {TargetKey.LABEL_ID: excluded_label.label_id},
        },
        state_change_callback,
        on_entities_update=on_entities_update,
    )

    assert entity_updates == [
        (
            {entity_a.entity_id, entity_b.entity_id},
            set(),
            {entity_a.entity_id, entity_b.entity_id},
        )
    ]
    entity_updates.clear()

    # Adding the excluded label removes the entity from the target
    entity_reg.async_update_entity(
        entity_b.entity_id, labels={label.label_id, excluded_label.label_id}
    )
    await hass.async_block_till_done()

    assert entity_updates == [(set(), {entity_b.entity_id}, {entity_a.entity_id})]
    entity_updates.clear()

    # Removing the excluded label adds it back
    entity_reg.async_update_entity(entity_b.entity_id, labels={label.label_id})
    await hass.async_block_till_done()

    assert entity_updates == [
        (
            {entity_b.entity_id},
            set(),
            {entity_a.entity_id, entity_b.entity_id},
        )
    ]

    unsub()


async def test_async_track_target_selector_cancels_update_task_on_unsubscribe(
    hass: HomeAssistant,
) -> None:
    """Unsubscribing cancels an in-flight registry-driven update task."""
    started = asyncio.Event()
    release = asyncio.Event()  # intentionally never set
    cancelled = False

    @callback
    def state_change_callback(event: target.TargetStateChangedData) -> None:
        """Handle state change events."""

    async def on_entities_update(
        added: set[str],
        removed: set[str],
        entity_states: Mapping[str, State | None],
    ) -> None:
        nonlocal cancelled
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled = True
            raise

    entity_reg = er.async_get(hass)
    label_reg = lr.async_get(hass)
    label = label_reg.async_create("Cancel Test")
    entity = entity_reg.async_get_or_create(
        domain="light", platform="test", unique_id="cancel_a"
    )
    hass.states.async_set(entity.entity_id, STATE_ON)
    await hass.async_block_till_done()

    # No entity has the label yet, so the awaited initial update does not fire.
    unsub = await target.async_track_target_selector_state_change_event(
        hass,
        {TargetKey.LABEL_ID: label.label_id},
        state_change_callback,
        on_entities_update=on_entities_update,
    )

    # Registry change starts the update task, which blocks indefinitely.
    entity_reg.async_update_entity(entity.entity_id, labels={label.label_id})
    await started.wait()

    # Unsubscribing cancels the in-flight task.
    unsub()
    await asyncio.sleep(0)

    assert cancelled is True

    # Drain (a no-op once cancelled; releases the task if cancellation regressed).
    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_async_track_target_selector_no_on_entities_update(
    hass: HomeAssistant,
) -> None:
    """Test that on_entities_update is optional and defaults to no callback."""
    events: list[target.TargetStateChangedData] = []

    @callback
    def state_change_callback(event: target.TargetStateChangedData) -> None:
        events.append(event)

    entity_id = "light.test_no_callback"
    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()

    # No on_entities_update — should work without errors
    unsub = await target.async_track_target_selector_state_change_event(
        hass,
        {TargetKey.ENTITY_ID: entity_id},
        state_change_callback,
    )

    hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()
    assert len(events) == 1

    unsub()


COMPOSITE_ID = "composite0000000000000000000000"


@pytest.mark.parametrize("load_registries", [False])
async def test_target_trickle_down_to_splits(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Targeting the legacy id reaches the split devices' entities."""
    entry_a = MockConfigEntry(domain="domain_a")
    entry_a.add_to_hass(hass)
    entry_b = MockConfigEntry(domain="domain_b")
    entry_b.add_to_hass(hass)
    hass_storage[dr.STORAGE_KEY] = {
        "version": 1,
        "minor_version": 10,
        "data": {
            "devices": [
                {
                    "area_id": "area_1",
                    "config_entries": [entry_a.entry_id, entry_b.entry_id],
                    "config_entries_subentries": {
                        entry_a.entry_id: [None],
                        entry_b.entry_id: [None],
                    },
                    "configuration_url": None,
                    "connections": [["mac", "12:34:56:ab:cd:ef"]],
                    "created_at": "1970-01-01T00:00:00+00:00",
                    "disabled_by": None,
                    "entry_type": None,
                    "hw_version": None,
                    "id": COMPOSITE_ID,
                    "identifiers": [["domain_a", "1"], ["domain_b", "1"]],
                    "labels": ["lab"],
                    "manufacturer": "man",
                    "model": "mod",
                    "name": "composite",
                    "model_id": None,
                    "modified_at": "1970-01-01T00:00:00+00:00",
                    "name_by_user": "custom name",
                    "primary_config_entry": entry_a.entry_id,
                    "serial_number": "SERIAL",
                    "sw_version": None,
                    "via_device_id": None,
                }
            ],
            "deleted_devices": [],
        },
    }
    hass_storage[er.STORAGE_KEY] = {
        "version": 1,
        "minor_version": 1,
        "data": {
            "entities": [
                {
                    "entity_id": "sensor.a",
                    "platform": "domain_a",
                    "unique_id": "a",
                    "config_entry_id": entry_a.entry_id,
                    "device_id": COMPOSITE_ID,
                },
                {
                    "entity_id": "sensor.b",
                    "platform": "domain_b",
                    "unique_id": "b",
                    "config_entry_id": entry_b.entry_id,
                    "device_id": COMPOSITE_ID,
                },
            ]
        },
    }

    dr.async_setup(hass)
    await ar.async_load(hass)
    await dr.async_load(hass)
    await er.async_load(hass)
    device_registry = dr.async_get(hass)

    selected = target.async_extract_referenced_entity_ids(
        hass, target.TargetSelection({"device_id": COMPOSITE_ID})
    )
    assert COMPOSITE_ID not in selected.missing_devices
    splits = {
        d.id
        for d in device_registry.async_get_devices_for_composite_device_id(COMPOSITE_ID)
    }
    # The composite id resolves to its splits only; it is not itself referenced (it is not
    # a real device), so a device-id consumer does not act on the same device twice.
    assert selected.referenced_devices == splits
    assert COMPOSITE_ID not in selected.referenced_devices
    assert selected.indirectly_referenced == {"sensor.a", "sensor.b"}

    # A child of a split device is reached too, matching a direct device target
    split_a = next(
        d
        for d in device_registry.async_get_devices_for_composite_device_id(COMPOSITE_ID)
        if d.config_entry_id == entry_a.entry_id
    )
    child = device_registry.async_get_or_create_child(
        config_entry_id=entry_a.entry_id,
        identifiers={("domain_a", "child")},
        parent_device_id=split_a.id,
        name="Child",
    )
    entity_registry = er.async_get(hass)
    child_entity = entity_registry.async_get_or_create(
        "sensor",
        "domain_a",
        "child",
        config_entry=entry_a,
        device_id=child.id,
    ).entity_id

    selected = target.async_extract_referenced_entity_ids(
        hass, target.TargetSelection({"device_id": COMPOSITE_ID})
    )
    assert selected.referenced_devices == splits | {child.id}
    assert selected.indirectly_referenced == {"sensor.a", "sensor.b", child_entity}


@pytest.fixture
def child_device_setup(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
    label_registry: lr.LabelRegistry,
) -> dict[str, str]:
    """Create a parent device with child devices and entities.

    The parent is in the garage with the label strip_label. Outlet 1 inherits the
    parent's area, outlet 2 has its own area (garden) and label (outlet_label).
    """
    for area_name in ("Attic", "Garage", "Garden"):
        area_registry.async_create(area_name)
    for label_name in ("Outlet label", "Strip label"):
        label_registry.async_create(label_name)
    config_entry = MockConfigEntry(title=None)
    config_entry.add_to_hass(hass)
    parent = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "strip")},
        name="Power strip",
    )
    device_registry.async_update_device(
        parent.id, area_id="garage", labels={"strip_label"}
    )
    outlet_1 = device_registry.async_get_or_create_child(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "strip_outlet_1")},
        parent_device_id=parent.id,
        name="Outlet 1",
    )
    outlet_2 = device_registry.async_get_or_create_child(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "strip_outlet_2")},
        parent_device_id=parent.id,
        name="Outlet 2",
    )
    device_registry.async_update_child_device(
        outlet_2.id, area_id="garden", labels={"outlet_label"}
    )

    entity_ids: dict[str, str] = {}
    for key, object_id, device_id in (
        ("strip_switch", "strip", parent.id),
        ("outlet_1_switch", "outlet_1", outlet_1.id),
        ("outlet_2_switch", "outlet_2", outlet_2.id),
    ):
        entity_ids[key] = entity_registry.async_get_or_create(
            "switch",
            "test",
            object_id,
            config_entry=config_entry,
            device_id=device_id,
            suggested_object_id=object_id,
        ).entity_id
    # An entity on outlet 1 with an explicitly set area
    own_area_entry = entity_registry.async_get_or_create(
        "sensor",
        "test",
        "outlet_1_energy",
        config_entry=config_entry,
        device_id=outlet_1.id,
        original_name="Energy",
        suggested_object_id="outlet_1_energy",
    )
    entity_registry.async_update_entity(own_area_entry.entity_id, area_id="attic")
    entity_ids["outlet_1_energy"] = own_area_entry.entity_id

    return {
        "parent": parent.id,
        "outlet_1": outlet_1.id,
        "outlet_2": outlet_2.id,
        **entity_ids,
    }


async def test_extract_parent_device_includes_child_devices(
    hass: HomeAssistant,
    child_device_setup: dict[str, str],
) -> None:
    """Test targeting a parent device expands to its child devices' entities."""
    ids = child_device_setup

    selected = target.async_extract_referenced_entity_ids(
        hass, target.TargetSelection({"device_id": ids["parent"]})
    )
    assert selected.referenced_devices == {
        ids["parent"],
        ids["outlet_1"],
        ids["outlet_2"],
    }
    assert selected.indirectly_referenced == {
        ids["strip_switch"],
        ids["outlet_1_switch"],
        ids["outlet_2_switch"],
        ids["outlet_1_energy"],
    }

    # Targeting a child device directly targets only the child device
    selected = target.async_extract_referenced_entity_ids(
        hass, target.TargetSelection({"device_id": ids["outlet_1"]})
    )
    assert selected.referenced_devices == {ids["outlet_1"]}
    assert selected.indirectly_referenced == {
        ids["outlet_1_switch"],
        ids["outlet_1_energy"],
    }


async def test_extract_area_with_child_devices(
    hass: HomeAssistant,
    child_device_setup: dict[str, str],
) -> None:
    """Test area targeting includes child devices by effective area."""
    ids = child_device_setup

    # The garage contains the parent and the inheriting child device; the entity
    # with its own area and the child device with its own area are not included
    selected = target.async_extract_referenced_entity_ids(
        hass, target.TargetSelection({"area_id": "garage"})
    )
    assert selected.referenced_devices == {ids["parent"], ids["outlet_1"]}
    assert selected.indirectly_referenced == {
        ids["strip_switch"],
        ids["outlet_1_switch"],
    }

    # The garden contains only the child device with that area set explicitly
    selected = target.async_extract_referenced_entity_ids(
        hass, target.TargetSelection({"area_id": "garden"})
    )
    assert selected.referenced_devices == {ids["outlet_2"]}
    assert selected.indirectly_referenced == {ids["outlet_2_switch"]}


async def test_extract_label_with_child_devices(
    hass: HomeAssistant,
    child_device_setup: dict[str, str],
) -> None:
    """Test a labeled parent device expands to its child devices when targeting.

    Labels are not inherited by child devices, but a labeled parent is targeted like
    a directly targeted device, so its children are included. A labeled child
    targets only that child.
    """
    ids = child_device_setup

    selected = target.async_extract_referenced_entity_ids(
        hass, target.TargetSelection({"label_id": "strip_label"})
    )
    assert selected.referenced_devices == {
        ids["parent"],
        ids["outlet_1"],
        ids["outlet_2"],
    }
    assert selected.indirectly_referenced == {
        ids["strip_switch"],
        ids["outlet_1_switch"],
        ids["outlet_2_switch"],
        ids["outlet_1_energy"],
    }

    # A label on a child device targets only the child device
    selected = target.async_extract_referenced_entity_ids(
        hass, target.TargetSelection({"label_id": "outlet_label"})
    )
    assert selected.referenced_devices == {ids["outlet_2"]}
    assert selected.indirectly_referenced == {ids["outlet_2_switch"]}


MOISTURE_SENSOR = "binary_sensor.moisture"
PROBLEM_SENSOR = "binary_sensor.problem"
AREA_SENSOR = "binary_sensor.area"
SWITCH = "switch.switch"
UNKNOWN_SENSOR = "binary_sensor.unknown"


def _moisture_filter(hass: HomeAssistant) -> Callable[[set[str]], set[str]]:
    """Return an entity filter which keeps moisture binary sensors."""

    def entity_filter(entities: set[str]) -> set[str]:
        return filter_by_domain_specs(
            hass, {"binary_sensor": DomainSpec(device_class="moisture")}, entities
        )

    return entity_filter


@pytest.fixture
def mismatch_entities(hass: HomeAssistant, entity_registry: er.EntityRegistry) -> None:
    """Register the entities used by the target mismatch tests."""
    area = ar.async_get(hass).async_create("Kitchen")
    for entity_id, device_class in (
        (MOISTURE_SENSOR, "moisture"),
        (PROBLEM_SENSOR, "problem"),
        (AREA_SENSOR, "problem"),
        (SWITCH, None),
    ):
        domain, object_id = entity_id.split(".")
        entity_registry.async_get_or_create(
            domain,
            "test",
            object_id,
            suggested_object_id=object_id,
            original_device_class=device_class,
        )
    entity_registry.async_update_entity(AREA_SENSOR, area_id=area.id)


@pytest.mark.usefixtures("mismatch_entities")
@pytest.mark.parametrize(
    ("target_config", "expected"),
    [
        pytest.param({TargetKey.ENTITY_ID: [MOISTURE_SENSOR]}, set(), id="matching"),
        pytest.param(
            {TargetKey.ENTITY_ID: [MOISTURE_SENSOR, PROBLEM_SENSOR]},
            {PROBLEM_SENSOR},
            id="other_device_class",
        ),
        pytest.param({TargetKey.ENTITY_ID: [SWITCH]}, {SWITCH}, id="other_domain"),
        pytest.param({TargetKey.ENTITY_ID: [UNKNOWN_SENSOR]}, set(), id="unknown"),
        pytest.param({TargetKey.AREA_ID: ["kitchen"]}, set(), id="area"),
        pytest.param(
            {
                TargetKey.ENTITY_ID: [PROBLEM_SENSOR, SWITCH],
                CONF_EXCLUDE: {TargetKey.ENTITY_ID: [SWITCH]},
            },
            {PROBLEM_SENSOR},
            id="excluded",
        ),
        pytest.param(
            {
                TargetKey.ENTITY_ID: [PROBLEM_SENSOR, AREA_SENSOR],
                CONF_EXCLUDE: {TargetKey.AREA_ID: ["kitchen"]},
            },
            {PROBLEM_SENSOR},
            id="excluded_by_area",
        ),
        pytest.param({TargetKey.ENTITY_ID: ENTITY_MATCH_ALL}, set(), id="all"),
    ],
)
async def test_async_track_target_mismatch_initial(
    hass: HomeAssistant, target_config: ConfigType, expected: set[str]
) -> None:
    """Test the mismatched entities reported when tracking starts."""
    reports: list[set[str]] = []

    unsub = target.async_track_target_mismatch(
        hass,
        target.TargetSelection(target_config),
        _moisture_filter(hass),
        reports.append,
    )

    assert reports == [expected]
    unsub()


@pytest.mark.usefixtures("mismatch_entities")
async def test_async_track_target_mismatch_registry_changes(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test mismatches are reported again when the registry changes."""
    reports: list[set[str]] = []

    unsub = target.async_track_target_mismatch(
        hass,
        target.TargetSelection(
            {TargetKey.ENTITY_ID: [MOISTURE_SENSOR, UNKNOWN_SENSOR, AREA_SENSOR]}
        ),
        _moisture_filter(hass),
        reports.append,
    )
    assert reports == [{AREA_SENSOR}]

    entity_registry.async_update_entity(MOISTURE_SENSOR, device_class="problem")
    await hass.async_block_till_done()
    assert reports[1:] == [{AREA_SENSOR, MOISTURE_SENSOR}]

    # Changes which don't change the mismatch are not reported
    entity_registry.async_update_entity(MOISTURE_SENSOR, name="Leak")
    await hass.async_block_till_done()
    assert len(reports) == 2

    entity_registry.async_update_entity(MOISTURE_SENSOR, device_class=None)
    await hass.async_block_till_done()
    assert reports[2:] == [{AREA_SENSOR}]

    entity_registry.async_get_or_create(
        "binary_sensor",
        "test",
        "unknown",
        suggested_object_id="unknown",
        original_device_class="problem",
    )
    await hass.async_block_till_done()
    assert reports[3:] == [{AREA_SENSOR, UNKNOWN_SENSOR}]

    entity_registry.async_remove(AREA_SENSOR)
    await hass.async_block_till_done()
    assert reports[4:] == [{UNKNOWN_SENSOR}]

    unsub()
    entity_registry.async_remove(UNKNOWN_SENSOR)
    await hass.async_block_till_done()
    assert len(reports) == 5


async def test_async_track_target_mismatch_state_changes(hass: HomeAssistant) -> None:
    """Test mismatches of entities without a registry entry follow their state."""
    reports: list[set[str]] = []

    unsub = target.async_track_target_mismatch(
        hass,
        target.TargetSelection({TargetKey.ENTITY_ID: [UNKNOWN_SENSOR]}),
        _moisture_filter(hass),
        reports.append,
    )
    assert reports == [set()]

    hass.states.async_set(UNKNOWN_SENSOR, STATE_OFF, {"device_class": "moisture"})
    await hass.async_block_till_done()
    assert len(reports) == 1

    hass.states.async_set(UNKNOWN_SENSOR, STATE_OFF, {"device_class": "problem"})
    await hass.async_block_till_done()
    assert reports[1:] == [{UNKNOWN_SENSOR}]

    # A state change which keeps the device class is not rechecked
    hass.states.async_set(UNKNOWN_SENSOR, STATE_ON, {"device_class": "problem"})
    await hass.async_block_till_done()
    assert len(reports) == 2

    hass.states.async_remove(UNKNOWN_SENSOR)
    await hass.async_block_till_done()
    assert reports[2:] == [set()]

    unsub()
    hass.states.async_set(UNKNOWN_SENSOR, STATE_OFF, {"device_class": "problem"})
    await hass.async_block_till_done()
    assert len(reports) == 3


async def test_async_track_target_mismatch_supported_features(
    hass: HomeAssistant,
) -> None:
    """Test mismatches are rechecked when the supported features change."""
    reports: list[set[str]] = []

    def entity_filter(entities: set[str]) -> set[str]:
        return {
            entity_id
            for entity_id in entities
            if get_supported_features(hass, entity_id) & 1
        }

    hass.states.async_set(UNKNOWN_SENSOR, STATE_OFF, {"supported_features": 1})
    unsub = target.async_track_target_mismatch(
        hass,
        target.TargetSelection({TargetKey.ENTITY_ID: [UNKNOWN_SENSOR]}),
        entity_filter,
        reports.append,
    )
    assert reports == [set()]

    hass.states.async_set(UNKNOWN_SENSOR, STATE_OFF, {"supported_features": 2})
    await hass.async_block_till_done()
    assert reports[1:] == [{UNKNOWN_SENSOR}]

    unsub()
