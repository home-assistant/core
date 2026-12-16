"""The tests for the Vacuum entity integration."""

from dataclasses import asdict
from types import ModuleType
from typing import Any

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockEntity,
    MockModule,
    import_and_test_deprecated_constant,
    import_and_test_deprecated_constant_enum,
    mock_integration,
    setup_test_component_platform,
)

from homeassistant.components import vacuum
from homeassistant.components.vacuum import (
    DOMAIN,
    StateVacuumEntity,
    VacuumActivity,
    VacuumEntityCapabilityAttribute,
    VacuumEntityFeature,
    VacuumService,
    VacuumServiceArgument,
)
from homeassistant.components.vacuum.services import _async_clean_area
from homeassistant.core import Context, HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er, issue_registry as ir

from . import (
    MockVacuum,
    MockVacuumWithCleanArea,
    help_async_setup_entry_init,
    help_async_unload_entry,
)


@pytest.mark.parametrize(
    ("service", "expected_state"),
    [
        (VacuumService.CLEAN_SPOT, VacuumActivity.CLEANING),
        (VacuumService.PAUSE, VacuumActivity.PAUSED),
        (VacuumService.RETURN_TO_BASE, VacuumActivity.RETURNING),
        (VacuumService.START, VacuumActivity.CLEANING),
        (VacuumService.STOP, VacuumActivity.IDLE),
    ],
)
async def test_state_services(
    hass: HomeAssistant, config_flow_fixture: None, service: str, expected_state: str
) -> None:
    """Test get vacuum service that affect state."""
    mock_vacuum = MockVacuum(
        name="Testing",
        entity_id="vacuum.testing",
    )
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=help_async_setup_entry_init,
            async_unload_entry=help_async_unload_entry,
        ),
    )
    setup_test_component_platform(hass, DOMAIN, [mock_vacuum], from_config_entry=True)
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    await hass.services.async_call(
        DOMAIN,
        service,
        {"entity_id": mock_vacuum.entity_id},
        blocking=True,
    )
    activity = hass.states.get(mock_vacuum.entity_id)

    assert activity.state == expected_state


async def test_fan_speed(hass: HomeAssistant, config_flow_fixture: None) -> None:
    """Test set vacuum fan speed."""
    mock_vacuum = MockVacuum(
        name="Testing",
        entity_id="vacuum.testing",
    )
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=help_async_setup_entry_init,
            async_unload_entry=help_async_unload_entry,
        ),
    )
    setup_test_component_platform(hass, DOMAIN, [mock_vacuum], from_config_entry=True)
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    config_entry = MockConfigEntry(domain="test", data={})
    config_entry.add_to_hass(hass)

    await hass.services.async_call(
        DOMAIN,
        VacuumService.SET_FAN_SPEED,
        {"entity_id": mock_vacuum.entity_id, "fan_speed": "high"},
        blocking=True,
    )

    assert mock_vacuum.fan_speed == "high"


async def test_locate(hass: HomeAssistant, config_flow_fixture: None) -> None:
    """Test vacuum locate."""

    calls = []

    class MockVacuumWithLocation(MockVacuum):
        def __init__(self, calls: list[str], **kwargs) -> None:
            super().__init__()
            self._attr_supported_features = (
                self.supported_features | VacuumEntityFeature.LOCATE
            )
            self._calls = calls

        def locate(self, **kwargs: Any) -> None:
            self._calls.append("locate")

    mock_vacuum = MockVacuumWithLocation(
        name="Testing", entity_id="vacuum.testing", calls=calls
    )
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=help_async_setup_entry_init,
            async_unload_entry=help_async_unload_entry,
        ),
    )
    setup_test_component_platform(hass, DOMAIN, [mock_vacuum], from_config_entry=True)
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    await hass.services.async_call(
        DOMAIN,
        VacuumService.LOCATE,
        {"entity_id": mock_vacuum.entity_id},
        blocking=True,
    )

    assert "locate" in calls


async def test_send_command(hass: HomeAssistant, config_flow_fixture: None) -> None:
    """Test Vacuum send command."""

    strings = []

    class MockVacuumWithSendCommand(MockVacuum):
        def __init__(self, strings: list[str], **kwargs) -> None:
            super().__init__()
            self._attr_supported_features = (
                self.supported_features | VacuumEntityFeature.SEND_COMMAND
            )
            self._strings = strings

        def send_command(
            self,
            command: str,
            params: dict[str, Any] | list[Any] | None = None,
            **kwargs: Any,
        ) -> None:
            if command == "add_str":
                self._strings.append(params["str"])

    mock_vacuum = MockVacuumWithSendCommand(
        name="Testing", entity_id="vacuum.testing", strings=strings
    )
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=help_async_setup_entry_init,
            async_unload_entry=help_async_unload_entry,
        ),
    )
    setup_test_component_platform(hass, DOMAIN, [mock_vacuum], from_config_entry=True)
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    await hass.services.async_call(
        DOMAIN,
        VacuumService.SEND_COMMAND,
        {
            "entity_id": mock_vacuum.entity_id,
            "command": "add_str",
            "params": {"str": "test"},
        },
        blocking=True,
    )

    assert "test" in strings


@pytest.mark.usefixtures("config_flow_fixture")
@pytest.mark.parametrize(
    ("area_mapping", "targeted_areas", "targeted_segments"),
    [
        (
            {"area_1": ["seg_1"], "area_2": ["seg_2", "seg_3"]},
            ["area_1", "area_2"],
            ["seg_1", "seg_2", "seg_3"],
        ),
        (
            {"area_1": ["seg_1", "seg_2"], "area_2": ["seg_2", "seg_3"]},
            ["area_1", "area_2"],
            ["seg_1", "seg_2", "seg_3"],
        ),
    ],
)
async def test_clean_area_service(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    area_mapping: dict[str, list[str]],
    targeted_areas: list[str],
    targeted_segments: list[str],
) -> None:
    """Test clean_area service calls async_clean_segments with correct segments."""
    mock_vacuum = MockVacuumWithCleanArea(name="Testing", entity_id="vacuum.testing")

    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=help_async_setup_entry_init,
            async_unload_entry=help_async_unload_entry,
        ),
    )
    setup_test_component_platform(hass, DOMAIN, [mock_vacuum], from_config_entry=True)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    entity_registry.async_update_entity_options(
        mock_vacuum.entity_id,
        DOMAIN,
        {
            "area_mapping": area_mapping,
            "last_seen_segments": [asdict(segment) for segment in mock_vacuum.segments],
        },
    )

    await hass.services.async_call(
        DOMAIN,
        VacuumService.CLEAN_AREA,
        {"entity_id": mock_vacuum.entity_id, "cleaning_area_id": targeted_areas},
        blocking=True,
    )

    assert len(mock_vacuum.clean_segments_calls) == 1
    assert mock_vacuum.clean_segments_calls[0][0] == targeted_segments


@pytest.mark.usefixtures("config_flow_fixture")
async def test_clean_area_not_configured(hass: HomeAssistant) -> None:
    """Test clean_area raises when area mapping is not configured."""
    mock_vacuum = MockVacuumWithCleanArea(name="Testing", entity_id="vacuum.testing")

    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=help_async_setup_entry_init,
            async_unload_entry=help_async_unload_entry,
        ),
    )
    setup_test_component_platform(hass, DOMAIN, [mock_vacuum], from_config_entry=True)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            VacuumService.CLEAN_AREA,
            {"entity_id": mock_vacuum.entity_id, "cleaning_area_id": ["area_1"]},
            blocking=True,
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "area_mapping_not_configured"
    assert exc_info.value.translation_placeholders == {
        "entity_id": mock_vacuum.entity_id
    }


@pytest.mark.usefixtures("config_flow_fixture")
@pytest.mark.parametrize(
    ("area_mapping", "targeted_areas", "cleaned_segments"),
    [
        ({}, ["area_2"], None),
        ({"area_1": ["seg_1"]}, ["area_2"], None),
        ({"area_1": ["seg_1", "seg_2"]}, ["area_1", "area_2"], ["seg_1", "seg_2"]),
    ],
)
async def test_clean_area_no_segments(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    area_mapping: dict[str, list[str]],
    targeted_areas: list[str],
    cleaned_segments: list[str] | None,
) -> None:
    """Test clean_area raises error when areas are not mapped to vacuum segments."""
    mock_vacuum = MockVacuumWithCleanArea(name="Testing", entity_id="vacuum.testing")
    mock_vacuum_2 = MockVacuumWithCleanArea(
        name="Testing 2",
        entity_id="vacuum.testing_2",
        unique_id="mock_vacuum_2_unique_id",
    )

    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=help_async_setup_entry_init,
            async_unload_entry=help_async_unload_entry,
        ),
    )
    setup_test_component_platform(
        hass, DOMAIN, [mock_vacuum, mock_vacuum_2], from_config_entry=True
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    entity_registry.async_update_entity_options(
        mock_vacuum.entity_id,
        DOMAIN,
        {
            "area_mapping": area_mapping,
            "last_seen_segments": [asdict(segment) for segment in mock_vacuum.segments],
        },
    )
    entity_registry.async_update_entity_options(
        mock_vacuum_2.entity_id,
        DOMAIN,
        {
            "area_mapping": {"area_3": ["seg_3"]},
            "last_seen_segments": [
                asdict(segment) for segment in mock_vacuum_2.segments
            ],
        },
    )

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            VacuumService.CLEAN_AREA,
            {
                "entity_id": [mock_vacuum.entity_id, mock_vacuum_2.entity_id],
                "cleaning_area_id": [*targeted_areas, "area_3"],
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "areas_not_mapped"
    assert exc_info.value.translation_placeholders == {"areas": "area_2"}

    if cleaned_segments is None:
        assert len(mock_vacuum.clean_segments_calls) == 0
    else:
        assert len(mock_vacuum.clean_segments_calls) == 1
        assert mock_vacuum.clean_segments_calls[0][0] == cleaned_segments

    assert len(mock_vacuum_2.clean_segments_calls) == 1
    assert mock_vacuum_2.clean_segments_calls[0][0] == ["seg_3"]


@pytest.mark.usefixtures("config_flow_fixture")
async def test_clean_area_methods_not_implemented(hass: HomeAssistant) -> None:
    """Test async_get_segments and async_clean_segments raise NotImplementedError."""

    class MockVacuumNoImpl(MockEntity, StateVacuumEntity):
        """Mock vacuum without implementations."""

        _attr_supported_features = (
            VacuumEntityFeature.STATE | VacuumEntityFeature.CLEAN_AREA
        )
        _attr_activity = VacuumActivity.DOCKED

    mock_vacuum = MockVacuumNoImpl(name="Testing", entity_id="vacuum.testing")

    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=help_async_setup_entry_init,
            async_unload_entry=help_async_unload_entry,
        ),
    )
    setup_test_component_platform(hass, DOMAIN, [mock_vacuum], from_config_entry=True)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(NotImplementedError):
        await mock_vacuum.async_get_segments()

    with pytest.raises(NotImplementedError):
        await mock_vacuum.async_clean_segments(["seg_1"])


async def test_clean_area_no_registry_entry(hass: HomeAssistant) -> None:
    """Test error handling when registry entry is not set."""
    mock_vacuum = MockVacuumWithCleanArea(name="Testing", entity_id="vacuum.testing")

    with pytest.raises(
        RuntimeError,
        match="Cannot access last_seen_segments, registry entry is not set",
    ):
        mock_vacuum.last_seen_segments  # noqa: B018

    call = ServiceCall(
        hass,
        DOMAIN,
        VacuumService.CLEAN_AREA,
        {"cleaning_area_id": ["area_1"]},
        context=Context(),
    )

    with pytest.raises(
        RuntimeError,
        match="Cannot perform area clean, registry entry is not set",
    ):
        await _async_clean_area([mock_vacuum], call)

    with pytest.raises(
        RuntimeError,
        match="Cannot create segments issue, registry entry is not set",
    ):
        mock_vacuum.async_create_segments_issue()

    with pytest.raises(
        RuntimeError,
        match="Cannot delete segments issue, registry entry is not set",
    ):
        mock_vacuum.async_delete_segments_issue()


@pytest.mark.usefixtures("config_flow_fixture")
async def test_last_seen_segments(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test last_seen_segments property."""
    mock_vacuum = MockVacuumWithCleanArea(name="Testing", entity_id="vacuum.testing")

    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=help_async_setup_entry_init,
            async_unload_entry=help_async_unload_entry,
        ),
    )
    setup_test_component_platform(hass, DOMAIN, [mock_vacuum], from_config_entry=True)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_vacuum.last_seen_segments is None

    entity_registry.async_update_entity_options(
        mock_vacuum.entity_id,
        DOMAIN,
        {
            "area_mapping": {},
            "last_seen_segments": [asdict(segment) for segment in mock_vacuum.segments],
        },
    )

    assert mock_vacuum.last_seen_segments == mock_vacuum.segments


@pytest.mark.usefixtures("config_flow_fixture")
async def test_segments_changed_issue(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test segments changed issue."""
    mock_vacuum = MockVacuumWithCleanArea(name="Testing", entity_id="vacuum.testing")

    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=help_async_setup_entry_init,
            async_unload_entry=help_async_unload_entry,
        ),
    )
    setup_test_component_platform(hass, DOMAIN, [mock_vacuum], from_config_entry=True)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    entity_entry = entity_registry.async_get(mock_vacuum.entity_id)

    entity_registry.async_update_entity_options(
        mock_vacuum.entity_id,
        DOMAIN,
        {
            "area_mapping": {"area_1": ["seg_1"]},
            "last_seen_segments": [asdict(segment) for segment in mock_vacuum.segments],
        },
    )
    await hass.async_block_till_done()

    mock_vacuum.async_create_segments_issue()

    issue_id = f"segments_changed_{entity_entry.id}"
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.severity == ir.IssueSeverity.WARNING
    assert issue.translation_key == "segments_changed"

    entity_registry.async_update_entity_options(
        mock_vacuum.entity_id,
        DOMAIN,
        {
            "area_mapping": {"area_1": ["seg_1"], "area_2": ["seg_new"]},
            "last_seen_segments": [
                {"id": "seg_1", "name": "Kitchen"},
                {"id": "seg_new", "name": "New Room"},
            ],
        },
    )
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.usefixtures("config_flow_fixture")
async def test_delete_segments_changed_issue(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test deleting the segments changed issue."""
    mock_vacuum = MockVacuumWithCleanArea(name="Testing", entity_id="vacuum.testing")

    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=help_async_setup_entry_init,
            async_unload_entry=help_async_unload_entry,
        ),
    )
    setup_test_component_platform(hass, DOMAIN, [mock_vacuum], from_config_entry=True)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    entity_entry = entity_registry.async_get(mock_vacuum.entity_id)
    issue_id = f"segments_changed_{entity_entry.id}"

    # Deleting when no issue exists is a no-op
    mock_vacuum.async_delete_segments_issue()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    # Simulates an issue left open by an entity instance removed in a reload
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="segments_changed",
        translation_placeholders={"entity_id": mock_vacuum.entity_id},
    )
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    mock_vacuum.async_delete_segments_issue()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.parametrize(
    "module",
    [
        pytest.param(vacuum, id="vacuum"),
        pytest.param(vacuum.const, id="vacuum.const"),
    ],
)
@pytest.mark.parametrize(
    ("replacement", "constant_prefix"),
    [
        pytest.param(VacuumServiceArgument.PARAMS, "ATTR_", id="ATTR_PARAMS"),
        pytest.param(VacuumService.CLEAN_AREA, "SERVICE_", id="SERVICE_CLEAN_AREA"),
        pytest.param(VacuumService.CLEAN_SPOT, "SERVICE_", id="SERVICE_CLEAN_SPOT"),
        pytest.param(VacuumService.LOCATE, "SERVICE_", id="SERVICE_LOCATE"),
        pytest.param(VacuumService.PAUSE, "SERVICE_", id="SERVICE_PAUSE"),
        pytest.param(
            VacuumService.RETURN_TO_BASE, "SERVICE_", id="SERVICE_RETURN_TO_BASE"
        ),
        pytest.param(VacuumService.SEND_COMMAND, "SERVICE_", id="SERVICE_SEND_COMMAND"),
        pytest.param(
            VacuumService.SET_FAN_SPEED, "SERVICE_", id="SERVICE_SET_FAN_SPEED"
        ),
        pytest.param(VacuumService.START, "SERVICE_", id="SERVICE_START"),
        pytest.param(VacuumService.STOP, "SERVICE_", id="SERVICE_STOP"),
    ],
)
def test_deprecated_constants(
    caplog: pytest.LogCaptureFixture,
    module: ModuleType,
    replacement: VacuumService | VacuumServiceArgument,
    constant_prefix: str,
) -> None:
    """Test deprecated constants."""
    import_and_test_deprecated_constant_enum(
        caplog, module, replacement, constant_prefix, "2028.2.0"
    )


@pytest.mark.parametrize(
    "module",
    [
        pytest.param(vacuum, id="vacuum"),
        pytest.param(vacuum.const, id="vacuum.const"),
    ],
)
def test_deprecated_constants_with_several_replacements(
    caplog: pytest.LogCaptureFixture,
    module: ModuleType,
) -> None:
    """Test deprecated constants with several replacements."""
    import_and_test_deprecated_constant(
        caplog,
        module,
        "ATTR_FAN_SPEED",
        "VacuumServiceArgument.FAN_SPEED or VacuumEntityStateAttribute.FAN_SPEED",
        VacuumServiceArgument.FAN_SPEED,
        "2028.2.0",
    )


@pytest.mark.parametrize(
    "replacement",
    [
        pytest.param(VacuumServiceArgument.COMMAND, id="ATTR_COMMAND"),
        pytest.param(
            VacuumEntityCapabilityAttribute.FAN_SPEED_LIST, id="ATTR_FAN_SPEED_LIST"
        ),
    ],
)
def test_deprecated_root_constants(
    caplog: pytest.LogCaptureFixture,
    replacement: VacuumEntityCapabilityAttribute | VacuumServiceArgument,
) -> None:
    """Test deprecated constants defined in the package root."""
    import_and_test_deprecated_constant_enum(
        caplog, vacuum, replacement, "ATTR_", "2028.2.0"
    )
