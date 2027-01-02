"""Test the Blink binary sensor platform."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.automation import DOMAIN as AUTOMATION_DOMAIN
from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.blink.const import DOMAIN
from homeassistant.components.script import DOMAIN as SCRIPT_DOMAIN
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.setup import async_setup_component

ENTITY_ID = "binary_sensor.camera_1_camera_armed"
UNIQUE_ID = "12345-motion_enabled"
ISSUE_ID = "deprecated_camera_armed_12345"


async def _setup_with_registry_entry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    disabled_by: er.RegistryEntryDisabler | None = None,
) -> None:
    """Pre-create the camera armed registry entry and set up the integration."""
    mock_config_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        BINARY_SENSOR_DOMAIN,
        DOMAIN,
        UNIQUE_ID,
        config_entry=mock_config_entry,
        suggested_object_id="camera_1_camera_armed",
        disabled_by=disabled_by,
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_blink_api", "mock_blink_auth_api")
async def test_camera_armed_not_created(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the camera armed sensor is not created without a registry entry."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert (
        entity_registry.async_get_entity_id(BINARY_SENSOR_DOMAIN, DOMAIN, UNIQUE_ID)
        is None
    )
    assert not issue_registry.issues


@pytest.mark.usefixtures("mock_blink_api", "mock_blink_auth_api")
async def test_camera_armed_issue(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an enabled camera armed sensor is kept and an issue is created."""
    await _setup_with_registry_entry(hass, entity_registry, mock_config_entry)

    assert hass.states.get(ENTITY_ID) is not None
    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert issue is not None
    assert issue.translation_key == "deprecated_camera_armed"
    assert issue.translation_placeholders == {"entity_id": ENTITY_ID}
    assert issue.breaks_in_ha_version == "2027.7.0"
    assert issue.severity is ir.IssueSeverity.WARNING
    assert not issue.is_fixable


@pytest.mark.parametrize(
    "disabled_by",
    [
        pytest.param(None, id="enabled"),
        pytest.param(er.RegistryEntryDisabler.INTEGRATION, id="disabled"),
    ],
)
@pytest.mark.usefixtures("mock_blink_api", "mock_blink_auth_api")
async def test_camera_armed_issue_used(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    disabled_by: er.RegistryEntryDisabler | None,
) -> None:
    """Test the issue lists the automations and scripts using the sensor."""
    assert await async_setup_component(
        hass,
        AUTOMATION_DOMAIN,
        {
            AUTOMATION_DOMAIN: {
                "alias": "test_automation",
                "triggers": {"trigger": "state", "entity_id": ENTITY_ID},
                "actions": {"action": "notify.notify", "data": {}},
            }
        },
    )
    assert await async_setup_component(
        hass,
        SCRIPT_DOMAIN,
        {
            SCRIPT_DOMAIN: {
                "test_script": {
                    "sequence": {
                        "condition": "state",
                        "entity_id": ENTITY_ID,
                        "state": "on",
                    }
                }
            }
        },
    )

    await _setup_with_registry_entry(
        hass, entity_registry, mock_config_entry, disabled_by
    )

    assert entity_registry.async_get(ENTITY_ID) is not None
    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert issue is not None
    assert issue.translation_key == "deprecated_camera_armed_used"
    assert issue.translation_placeholders == {
        "entity_id": ENTITY_ID,
        "items": "- `automation.test_automation`\n- `script.test_script`",
    }


@pytest.mark.parametrize(
    "disabled_by",
    [er.RegistryEntryDisabler.INTEGRATION, er.RegistryEntryDisabler.USER],
)
@pytest.mark.usefixtures("mock_blink_api", "mock_blink_auth_api")
async def test_camera_armed_disabled_removed(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    disabled_by: er.RegistryEntryDisabler,
) -> None:
    """Test an unused disabled camera armed sensor is removed."""
    await _setup_with_registry_entry(
        hass, entity_registry, mock_config_entry, disabled_by
    )

    assert entity_registry.async_get(ENTITY_ID) is None
    assert not issue_registry.issues


@pytest.mark.usefixtures("mock_blink_api", "mock_blink_auth_api")
async def test_camera_armed_issue_lifecycle(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the issue survives a reload and is removed when the sensor is disabled."""
    await _setup_with_registry_entry(hass, entity_registry, mock_config_entry)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is not None

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is not None

    entity_registry.async_update_entity(
        ENTITY_ID, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()

    assert entity_registry.async_get(ENTITY_ID) is None
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None


@pytest.mark.usefixtures("mock_blink_api", "mock_blink_auth_api")
async def test_camera_armed_issue_removed_with_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the issue is removed when the sensor is deleted from the registry."""
    await _setup_with_registry_entry(hass, entity_registry, mock_config_entry)
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is not None

    entity_registry.async_remove(ENTITY_ID)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None


@pytest.mark.usefixtures("mock_blink_api", "mock_blink_auth_api")
async def test_camera_armed_issue_after_startup(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the issue is created once Home Assistant has started."""
    hass.set_state(CoreState.starting)
    await _setup_with_registry_entry(hass, entity_registry, mock_config_entry)
    assert hass.states.get(ENTITY_ID) is not None
    assert not issue_registry.issues

    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert issue is not None
    assert issue.translation_key == "deprecated_camera_armed"


@pytest.mark.parametrize(
    ("battery", "expected"),
    [(None, False), ("ok", True)],
)
@pytest.mark.usefixtures("mock_blink_api", "mock_blink_auth_api")
async def test_battery_created_only_when_supported(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    camera: MagicMock,
    battery: str | None,
    expected: bool,
) -> None:
    """Test the battery sensor is created only when the camera reports it."""
    camera.attributes = {**camera.attributes, "battery": battery}
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        BINARY_SENSOR_DOMAIN, DOMAIN, "12345-battery"
    )
    assert (entity_id is not None) is expected


@pytest.mark.parametrize(("online", "removed"), [(True, True), (False, False)])
@pytest.mark.usefixtures("mock_blink_api", "mock_blink_auth_api")
async def test_battery_registry_cleanup(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    camera: MagicMock,
    online: bool,
    removed: bool,
) -> None:
    """Test a stale battery entry is removed only for online cameras."""
    camera.online = online
    camera.attributes = {**camera.attributes, "battery": None}
    mock_config_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        BINARY_SENSOR_DOMAIN,
        DOMAIN,
        "12345-battery",
        config_entry=mock_config_entry,
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        BINARY_SENSOR_DOMAIN, DOMAIN, "12345-battery"
    )
    assert (entity_id is None) is removed
