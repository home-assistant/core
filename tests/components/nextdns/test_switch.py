"""Test switch of NextDNS integration."""

from datetime import timedelta
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import ClientError
from aiohttp.client_exceptions import ClientConnectorError
from freezegun.api import FrozenDateTimeFactory
from nextdns import ApiError, InvalidApiKeyError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion
from tenacity import RetryError

from homeassistant.components.automation import DOMAIN as AUTOMATION_DOMAIN
from homeassistant.components.nextdns.const import DOMAIN
from homeassistant.components.script import DOMAIN as SCRIPT_DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STARTED,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    Platform,
    TargetKey,
)
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component

from . import init_integration


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_switch(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    mock_nextdns_client: AsyncMock,
) -> None:
    """Test states of the switches."""
    with patch("homeassistant.components.nextdns.PLATFORMS", [Platform.SWITCH]):
        await init_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_switch_on(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nextdns_client: AsyncMock,
) -> None:
    """Test the switch can be turned on."""
    await init_integration(hass, mock_config_entry)

    state = hass.states.get("switch.fake_profile_block_page")
    assert state
    assert state.state == STATE_OFF

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: "switch.fake_profile_block_page"},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get("switch.fake_profile_block_page")
    assert state
    assert state.state == STATE_ON

    mock_nextdns_client.set_setting.assert_called_once()


async def test_switch_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nextdns_client: AsyncMock,
) -> None:
    """Test the switch can be turned on."""
    await init_integration(hass, mock_config_entry)

    state = hass.states.get("switch.fake_profile_web3")
    assert state
    assert state.state == STATE_ON

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: "switch.fake_profile_web3"},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get("switch.fake_profile_web3")
    assert state
    assert state.state == STATE_OFF

    mock_nextdns_client.set_setting.assert_called_once()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    "exc",
    [
        ApiError("API Error"),
        RetryError("Retry Error"),
        TimeoutError,
    ],
)
async def test_availability(
    hass: HomeAssistant,
    exc: Exception,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    mock_nextdns_client: AsyncMock,
) -> None:
    """Ensure we mark entities unavailable when service causes an error."""
    with patch("homeassistant.components.nextdns.PLATFORMS", [Platform.SWITCH]):
        await init_integration(hass, mock_config_entry)

    entity_entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    entity_ids = (entry.entity_id for entry in entity_entries)

    for entity_id in entity_ids:
        assert hass.states.get(entity_id).state != STATE_UNAVAILABLE

    mock_nextdns_client.set_setting.side_effect = exc

    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    for entity_id in entity_ids:
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    mock_nextdns_client.set_setting.side_effect = None

    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    for entity_id in entity_ids:
        assert hass.states.get(entity_id).state != STATE_UNAVAILABLE


@pytest.mark.parametrize(
    "exc",
    [
        ApiError(Mock()),
        TimeoutError,
        ClientConnectorError(Mock(), Mock()),
        ClientError,
    ],
)
async def test_switch_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nextdns_client: AsyncMock,
    exc: Exception,
) -> None:
    """Tests that the turn on/off service throws HomeAssistantError."""
    await init_integration(hass, mock_config_entry)

    mock_nextdns_client.set_setting.side_effect = exc

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: "switch.fake_profile_block_page"},
            blocking=True,
        )


async def test_switch_auth_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nextdns_client: AsyncMock,
) -> None:
    """Tests that the turn on/off action raises an error and starts re-auth flow."""
    await init_integration(hass, mock_config_entry)

    mock_nextdns_client.set_setting.side_effect = InvalidApiKeyError

    with pytest.raises(
        HomeAssistantError,
        match="Authentication failed for NextDNS, please update your API key",
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: "switch.fake_profile_block_page"},
            blocking=True,
        )

    assert mock_config_entry.state is ConfigEntryState.LOADED

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1

    flow = flows[0]
    assert flow.get("step_id") == "reauth_confirm"
    assert flow.get("handler") == DOMAIN

    assert "context" in flow
    assert flow["context"].get("source") == SOURCE_REAUTH
    assert flow["context"].get("entry_id") == mock_config_entry.entry_id


async def test_switch_set_setting_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nextdns_client: AsyncMock,
) -> None:
    """Tests that the turn on action raises an error when the API reports failure."""
    await init_integration(hass, mock_config_entry)

    mock_nextdns_client.set_setting.return_value = False

    state = hass.states.get("switch.fake_profile_block_page")
    assert state
    assert state.state == STATE_OFF

    with pytest.raises(
        HomeAssistantError,
        match="An error occurred while changing the setting for"
        " switch.fake_profile_block_page",
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: "switch.fake_profile_block_page"},
            blocking=True,
        )

    state = hass.states.get("switch.fake_profile_block_page")
    assert state
    assert state.state == STATE_OFF


DEPRECATED_KEYS = [
    "dga_protection",
    "idn_homograph_attacks_protection",
    "typosquatting_protection",
]


async def _setup_with_registry_entry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    key: str,
    disabled_by: er.RegistryEntryDisabler | None = None,
    device_id: str | None = None,
) -> str:
    """Pre-create a deprecated switch registry entry, set up and return its id."""
    mock_config_entry.add_to_hass(hass)
    entity_id = entity_registry.async_get_or_create(
        SWITCH_DOMAIN,
        DOMAIN,
        f"xyz12_{key}",
        config_entry=mock_config_entry,
        config_subentry_id=next(iter(mock_config_entry.subentries)),
        suggested_object_id=f"fake_profile_{key}",
        disabled_by=disabled_by,
        device_id=device_id,
    ).entity_id
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    return entity_id


@pytest.mark.parametrize("key", DEPRECATED_KEYS)
async def test_deprecated_switch_not_created(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_nextdns_client: AsyncMock,
    key: str,
) -> None:
    """Test the deprecated switch is not created without a registry entry."""
    await init_integration(hass, mock_config_entry)

    assert (
        entity_registry.async_get_entity_id(SWITCH_DOMAIN, DOMAIN, f"xyz12_{key}")
        is None
    )
    assert hass.states.get(f"switch.fake_profile_{key}") is None
    assert not issue_registry.issues


@pytest.mark.parametrize("key", DEPRECATED_KEYS)
async def test_deprecated_switch_issue(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_nextdns_client: AsyncMock,
    key: str,
) -> None:
    """Test an existing deprecated switch is kept and an issue is created."""
    entity_id = await _setup_with_registry_entry(
        hass, entity_registry, mock_config_entry, key
    )

    assert hass.states.get(entity_id) is not None
    issue = issue_registry.async_get_issue(DOMAIN, f"deprecated_entity_xyz12_{key}")
    assert issue is not None
    assert issue.translation_key == "deprecated_entity"
    assert issue.translation_placeholders == {"entity_id": entity_id}
    assert issue.breaks_in_ha_version == "2027.7.0"
    assert issue.severity is ir.IssueSeverity.WARNING
    assert not issue.is_fixable


@pytest.mark.parametrize("key", DEPRECATED_KEYS)
async def test_deprecated_switch_issue_used(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_nextdns_client: AsyncMock,
    key: str,
) -> None:
    """Test the issue lists the automations and scripts using the switch."""
    entity_id = f"switch.fake_profile_{key}"
    assert await async_setup_component(
        hass,
        AUTOMATION_DOMAIN,
        {
            AUTOMATION_DOMAIN: {
                "alias": "test_automation",
                "triggers": {"trigger": "state", "entity_id": entity_id},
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
                        "action": "switch.turn_off",
                        "target": {"entity_id": entity_id},
                    }
                }
            }
        },
    )

    await _setup_with_registry_entry(hass, entity_registry, mock_config_entry, key)

    issue = issue_registry.async_get_issue(DOMAIN, f"deprecated_entity_xyz12_{key}")
    assert issue is not None
    assert issue.translation_key == "deprecated_entity_used"
    assert issue.translation_placeholders == {
        "entity_id": entity_id,
        "items": "- `automation.test_automation`\n- `script.test_script`",
    }


@pytest.mark.parametrize("key", DEPRECATED_KEYS)
async def test_deprecated_switch_disabled_removed(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_nextdns_client: AsyncMock,
    key: str,
) -> None:
    """Test an unused deprecated switch disabled by the user is removed."""
    entity_id = await _setup_with_registry_entry(
        hass,
        entity_registry,
        mock_config_entry,
        key,
        disabled_by=er.RegistryEntryDisabler.USER,
    )

    assert entity_registry.async_get(entity_id) is None
    assert hass.states.get(entity_id) is None
    assert not issue_registry.issues


@pytest.mark.parametrize("key", DEPRECATED_KEYS)
@pytest.mark.usefixtures("mock_nextdns_client")
async def test_deprecated_switch_disabled_by_device_kept(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    key: str,
) -> None:
    """Test a deprecated switch disabled by its device is not removed."""
    mock_config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        config_subentry_id=next(iter(mock_config_entry.subentries)),
        identifiers={(DOMAIN, "xyz12")},
        disabled_by=dr.DeviceEntryDisabler.USER,
    )
    entity_id = await _setup_with_registry_entry(
        hass,
        entity_registry,
        mock_config_entry,
        key,
        disabled_by=er.RegistryEntryDisabler.DEVICE,
        device_id=device.id,
    )

    assert entity_registry.async_get(entity_id) is not None


@pytest.mark.parametrize("key", DEPRECATED_KEYS)
async def test_deprecated_switch_issue_lifecycle(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_nextdns_client: AsyncMock,
    key: str,
) -> None:
    """Test the issue survives a reload and is removed with the config entry."""
    await _setup_with_registry_entry(hass, entity_registry, mock_config_entry, key)
    issue_id = f"deprecated_entity_xyz12_{key}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.parametrize("key", DEPRECATED_KEYS)
@pytest.mark.usefixtures("mock_nextdns_client")
async def test_deprecated_switch_issue_removed_with_subentry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    key: str,
) -> None:
    """Test the issue is removed when the profile subentry is removed."""
    await _setup_with_registry_entry(hass, entity_registry, mock_config_entry, key)
    issue_id = f"deprecated_entity_xyz12_{key}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    subentry_id = next(iter(mock_config_entry.subentries))
    hass.config_entries.async_remove_subentry(mock_config_entry, subentry_id)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.usefixtures("mock_nextdns_client")
@pytest.mark.parametrize("key", DEPRECATED_KEYS)
async def test_deprecated_switch_issue_removed_when_disabled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    key: str,
) -> None:
    """Test the issue is deleted when the switch is disabled and removed."""
    entity_id = await _setup_with_registry_entry(
        hass, entity_registry, mock_config_entry, key
    )
    issue_id = f"deprecated_entity_xyz12_{key}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    entity_registry.async_update_entity(
        entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(entity_id) is None
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.usefixtures("mock_nextdns_client")
@pytest.mark.parametrize("key", DEPRECATED_KEYS)
async def test_deprecated_switch_issue_removed_when_entity_removed(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    key: str,
) -> None:
    """Test the issue is deleted when the user removes the switch by hand."""
    entity_id = await _setup_with_registry_entry(
        hass, entity_registry, mock_config_entry, key
    )
    assert issue_registry.issues

    entity_registry.async_remove(entity_id)
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(entity_id) is None
    assert not issue_registry.issues


@pytest.mark.usefixtures("mock_nextdns_client")
@pytest.mark.parametrize("key", DEPRECATED_KEYS)
async def test_deprecated_switch_issue_follows_renamed_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    key: str,
) -> None:
    """Test a renamed switch keeps a single issue with the new entity id."""
    entity_id = await _setup_with_registry_entry(
        hass, entity_registry, mock_config_entry, key
    )
    new_entity_id = f"switch.renamed_{key}"

    entity_registry.async_update_entity(entity_id, new_entity_id=new_entity_id)
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert len(issue_registry.issues) == 1
    issue = issue_registry.async_get_issue(DOMAIN, f"deprecated_entity_xyz12_{key}")
    assert issue is not None
    assert issue.translation_placeholders == {"entity_id": new_entity_id}


DEFERRED_KEY = "dga_protection"


async def _finish_startup(hass: HomeAssistant) -> None:
    """Finish Home Assistant startup."""
    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_nextdns_client")
async def test_deprecated_switch_disabled_used_kept_during_startup(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a disabled switch used by a late automation is kept during startup."""
    entity_id = f"switch.fake_profile_{DEFERRED_KEY}"
    hass.set_state(CoreState.starting)
    await _setup_with_registry_entry(
        hass,
        entity_registry,
        mock_config_entry,
        DEFERRED_KEY,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    assert entity_registry.async_get(entity_id) is not None
    assert not issue_registry.issues

    assert await async_setup_component(
        hass,
        AUTOMATION_DOMAIN,
        {
            AUTOMATION_DOMAIN: {
                "alias": "test_automation",
                "triggers": {"trigger": "state", "entity_id": entity_id},
                "actions": {"action": "notify.notify", "data": {}},
            }
        },
    )
    await _finish_startup(hass)

    assert entity_registry.async_get(entity_id) is not None
    issue = issue_registry.async_get_issue(
        DOMAIN, f"deprecated_entity_xyz12_{DEFERRED_KEY}"
    )
    assert issue is not None
    assert issue.translation_key == "deprecated_entity_used"
    assert issue.translation_placeholders == {
        "entity_id": entity_id,
        "items": "- `automation.test_automation`",
    }


@pytest.mark.usefixtures("mock_nextdns_client")
async def test_deprecated_switch_issue_after_startup(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the issue for an unused deprecated switch is created after startup."""
    hass.set_state(CoreState.starting)
    entity_id = await _setup_with_registry_entry(
        hass, entity_registry, mock_config_entry, DEFERRED_KEY
    )
    assert hass.states.get(entity_id) is not None
    assert not issue_registry.issues

    await _finish_startup(hass)

    issue = issue_registry.async_get_issue(
        DOMAIN, f"deprecated_entity_xyz12_{DEFERRED_KEY}"
    )
    assert issue is not None
    assert issue.translation_key == "deprecated_entity"


@pytest.mark.usefixtures("mock_nextdns_client")
async def test_deprecated_switch_disabled_removed_after_startup(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an unused disabled deprecated switch is removed after startup."""
    hass.set_state(CoreState.starting)
    entity_id = await _setup_with_registry_entry(
        hass,
        entity_registry,
        mock_config_entry,
        DEFERRED_KEY,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    assert entity_registry.async_get(entity_id) is not None

    await _finish_startup(hass)

    assert entity_registry.async_get(entity_id) is None
    assert not issue_registry.issues


@pytest.mark.usefixtures("mock_nextdns_client")
async def test_deprecated_switch_check_cancelled_on_unload(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test unloading the entry before startup finishes cancels the check."""
    hass.set_state(CoreState.starting)
    await _setup_with_registry_entry(
        hass, entity_registry, mock_config_entry, DEFERRED_KEY
    )
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)

    await _finish_startup(hass)

    assert not issue_registry.issues
