"""Test the repairs of the Alert integration."""

from collections.abc import Awaitable, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    async_fire_time_changed,
    async_mock_service,
    mock_restore_cache,
)
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.alert import ALERT_SCHEMA
from homeassistant.components.alert.const import DOMAIN
from homeassistant.components.alert.migration import create_suggestion
from homeassistant.config import async_hass_config_yaml
from homeassistant.const import STATE_IDLE, STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, ServiceCall, State
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util.yaml import dump, load_yaml

from . import async_settle

ALERT_ENTITY = "alert.garage_door"
AUTOMATION_ENTITY = "automation.garage_is_open"
AUTOMATION_ID = "alert_garage_door"
WATCHED_ENTITY = "binary_sensor.garage_door"
SUGGESTED_ISSUE = "suggested_automation_garage_door"
REMOVE_ISSUE = "remove_alert_garage_door"
ALERT_CONFIG = {
    "name": "Garage is open",
    "entity_id": WATCHED_ENTITY,
    "done_message": "Garage is closed",
    "repeat": 30,
    "can_acknowledge": False,
    "notifiers": ["phone"],
}
EXISTING_AUTOMATION = {"id": "other", "alias": "Other", "triggers": [], "actions": []}

type SetupConfig = Callable[..., Awaitable[None]]
type FixIssue = Callable[[], Awaitable[dict[str, Any]]]


@pytest.fixture
def phone_calls(hass: HomeAssistant) -> list[ServiceCall]:
    """Mock the notifier."""
    return async_mock_service(hass, "notify", "phone")


@pytest.fixture
def automations_file(hass: HomeAssistant, tmp_path: Path) -> Path:
    """Use a temporary configuration folder and return the path of its automations."""
    hass.config.config_dir = str(tmp_path)
    path = tmp_path / "automations.yaml"
    path.write_text(dump([EXISTING_AUTOMATION]), encoding="utf-8")
    return path


@pytest.fixture
def setup_config(hass: HomeAssistant, automations_file: Path) -> SetupConfig:
    """Return a function to set up Home Assistant from a configuration file."""

    async def _setup(
        alert: dict[str, Any] | None = None,
        automation: str = "automation: !include automations.yaml",
    ) -> None:
        alerts = {DOMAIN: {"garage_door": ALERT_CONFIG | (alert or {})}}
        automations_file.with_name("configuration.yaml").write_text(
            f"{automation}\n{dump(alerts)}", encoding="utf-8"
        )
        config = await async_hass_config_yaml(hass)
        assert await async_setup_component(hass, "homeassistant", {})
        assert await async_setup_component(hass, "repairs", {})
        if "automation" in config:
            assert await async_setup_component(hass, "automation", config)
        assert await async_setup_component(hass, DOMAIN, config)
        await hass.async_block_till_done()

    return _setup


@pytest.fixture
def fix_issue(hass: HomeAssistant, hass_client: ClientSessionGenerator) -> FixIssue:
    """Return a function to confirm the repair flow."""

    async def _fix() -> dict[str, Any]:
        client = await hass_client()
        result = await start_repair_fix_flow(client, DOMAIN, SUGGESTED_ISSUE)
        assert result["type"] == FlowResultType.FORM
        return await process_repair_fix_flow(client, result["flow_id"], {})

    return _fix


def _messages(calls: list[ServiceCall]) -> list[str]:
    """Return the messages that were sent."""
    return [call.data["message"] for call in calls]


async def _async_wait(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Move the time to the next notification."""
    freezer.tick(timedelta(minutes=30, seconds=1))
    async_fire_time_changed(hass)
    await async_settle()


@pytest.mark.parametrize(
    ("alert", "step_id", "placeholders"),
    [
        pytest.param({}, "confirm", {}, id="no_acknowledge"),
        pytest.param(
            {"can_acknowledge": True},
            "confirm_acknowledge",
            {
                "helper_name": "Garage door acknowledged",
                "helper_entity_id": "input_boolean.garage_door_acknowledged",
            },
            id="acknowledge",
        ),
    ],
)
@pytest.mark.usefixtures("phone_calls")
async def test_replace_alert(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    automations_file: Path,
    setup_config: SetupConfig,
    alert: dict[str, Any],
    step_id: str,
    placeholders: dict[str, str],
) -> None:
    """Test the flow creates the automation and asks to remove the alert."""
    await setup_config(alert)
    assert hass.states.get(ALERT_ENTITY).state == STATE_IDLE

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, SUGGESTED_ISSUE)
    assert result["step_id"] == step_id
    suggestion = create_suggestion("garage_door", ALERT_SCHEMA(ALERT_CONFIG | alert))
    assert result["description_placeholders"] == {
        "name": "Garage is open",
        "entity_id": ALERT_ENTITY,
        "automation": suggestion["automation"],
        **placeholders,
    }
    assert load_yaml(automations_file) == [EXISTING_AUTOMATION]

    result = await process_repair_fix_flow(client, result["flow_id"], {})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["description_placeholders"] == {
        "entity_id": ALERT_ENTITY,
        "automation_url": "/config/automation/edit/alert_garage_door",
    }
    await hass.async_block_till_done()

    automations = load_yaml(automations_file)
    assert [item["id"] for item in automations] == ["other", AUTOMATION_ID]
    assert hass.states.get(AUTOMATION_ENTITY).state == STATE_ON
    assert hass.states.get(ALERT_ENTITY) is None

    assert issue_registry.async_get_issue(DOMAIN, SUGGESTED_ISSUE) is None
    issue = issue_registry.async_get_issue(DOMAIN, REMOVE_ISSUE)
    assert issue.breaks_in_ha_version == "2027.7.0"
    assert not issue.is_fixable
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.translation_key == "remove_alert"
    assert issue.translation_placeholders == {
        "name": "Garage is open",
        "entity_id": ALERT_ENTITY,
        "automation_url": "/config/automation/edit/alert_garage_door",
    }


async def test_no_duplicate_notifications(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    phone_calls: list[ServiceCall],
    setup_config: SetupConfig,
    fix_issue: FixIssue,
) -> None:
    """Test only the automation sends notifications after the alert is replaced."""
    await setup_config()
    await fix_issue()

    hass.states.async_set(WATCHED_ENTITY, STATE_ON)
    await _async_wait(hass, freezer)
    hass.states.async_set(WATCHED_ENTITY, STATE_OFF)
    await async_settle()

    assert _messages(phone_calls) == [
        "Garage is open",
        "Garage is open",
        "Garage is closed",
    ]


@pytest.mark.parametrize(
    ("acknowledge", "messages"),
    [
        pytest.param(False, ["Garage is open"] * 3 + ["Garage is closed"], id="active"),
        pytest.param(True, ["Garage is open"], id="acknowledged"),
    ],
)
async def test_replace_active_alert(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    phone_calls: list[ServiceCall],
    setup_config: SetupConfig,
    fix_issue: FixIssue,
    acknowledge: bool,
    messages: list[str],
) -> None:
    """Test the automation takes over an active alert, unless it is acknowledged."""
    hass.states.async_set(WATCHED_ENTITY, STATE_ON)
    await setup_config({"can_acknowledge": True})
    await hass.services.async_call(
        DOMAIN,
        "turn_off" if acknowledge else "turn_on",
        {"entity_id": ALERT_ENTITY},
        blocking=True,
    )
    await fix_issue()
    await async_settle()

    await _async_wait(hass, freezer)
    hass.states.async_set(WATCHED_ENTITY, STATE_OFF)
    await async_settle()
    assert _messages(phone_calls) == messages


@pytest.mark.parametrize(
    "automation",
    [
        pytest.param("", id="no_automation"),
        pytest.param("automation: []", id="no_include"),
    ],
)
@pytest.mark.usefixtures("phone_calls")
async def test_automations_not_loaded(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    automations_file: Path,
    setup_config: SetupConfig,
    fix_issue: FixIssue,
    automation: str,
) -> None:
    """Test the alert is kept when automations.yaml is not loaded."""
    await setup_config(automation=automation)

    result = await fix_issue()
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "not_loaded"
    await hass.async_block_till_done()

    assert load_yaml(automations_file) == [EXISTING_AUTOMATION]
    assert hass.states.get(ALERT_ENTITY).state == STATE_IDLE
    assert issue_registry.async_get_issue(DOMAIN, SUGGESTED_ISSUE)
    assert issue_registry.async_get_issue(DOMAIN, REMOVE_ISSUE) is None


@pytest.mark.usefixtures("phone_calls")
async def test_reload_fails(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    automations_file: Path,
    setup_config: SetupConfig,
) -> None:
    """Test the alert is kept when the configuration can't be loaded."""
    await setup_config()
    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, SUGGESTED_ISSUE)
    automations_file.with_name("configuration.yaml").write_text(
        "automation: !include missing.yaml", encoding="utf-8"
    )

    result = await process_repair_fix_flow(client, result["flow_id"], {})
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "not_loaded"
    await hass.async_block_till_done()

    assert load_yaml(automations_file) == [EXISTING_AUTOMATION]
    assert hass.states.get(ALERT_ENTITY).state == STATE_IDLE


@pytest.mark.parametrize(
    ("configuration", "reason"),
    [
        pytest.param(
            "alert: !include missing.yaml", "configuration_not_readable", id="invalid"
        ),
        pytest.param(
            "homeassistant: {packages: []}",
            "configuration_not_readable",
            id="invalid_packages",
        ),
        pytest.param("", "configuration_changed", id="removed"),
        pytest.param("alert: []", "configuration_changed", id="no_mapping"),
        pytest.param(
            "alert: {garage_door: {}}", "configuration_changed", id="invalid_alert"
        ),
    ],
)
@pytest.mark.usefixtures("phone_calls")
async def test_invalid_configuration(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    automations_file: Path,
    setup_config: SetupConfig,
    configuration: str,
    reason: str,
) -> None:
    """Test the alert is kept when its configuration can't be used."""
    await setup_config()
    automations_file.with_name("configuration.yaml").write_text(
        configuration, encoding="utf-8"
    )

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, SUGGESTED_ISSUE)
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == reason
    assert hass.states.get(ALERT_ENTITY).state == STATE_IDLE
    assert issue_registry.async_get_issue(DOMAIN, SUGGESTED_ISSUE)


@pytest.mark.usefixtures("phone_calls")
async def test_current_configuration(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    automations_file: Path,
    setup_config: SetupConfig,
) -> None:
    """Test the automation is based on the configuration that was checked."""
    await setup_config({"message": "Old"})
    automations_file.with_name("configuration.yaml").write_text(
        dump({DOMAIN: {"garage_door": ALERT_CONFIG | {"message": "New"}}}),
        encoding="utf-8",
    )

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, SUGGESTED_ISSUE)
    assert result["type"] == FlowResultType.FORM
    automation = result["description_placeholders"]["automation"]
    assert "message: New" in automation
    assert "message: Old" not in automation


@pytest.mark.usefixtures("phone_calls")
async def test_configuration_missing(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    automations_file: Path,
    setup_config: SetupConfig,
) -> None:
    """Test the automation is not shown when the configuration doesn't exist."""
    await setup_config()
    automations_file.with_name("configuration.yaml").unlink()

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, SUGGESTED_ISSUE)
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "configuration_not_readable"


@pytest.mark.usefixtures("phone_calls")
async def test_alert_in_package(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    automations_file: Path,
) -> None:
    """Test an alert that is configured in a package can be replaced."""
    alerts = {DOMAIN: {"garage_door": ALERT_CONFIG}}
    automations_file.with_name("configuration.yaml").write_text(
        dump({"homeassistant": {"packages": {"garage": alerts}}}), encoding="utf-8"
    )
    assert await async_setup_component(hass, "repairs", {})
    assert await async_setup_component(hass, DOMAIN, await async_hass_config_yaml(hass))

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, SUGGESTED_ISSUE)
    assert result["type"] == FlowResultType.FORM


@pytest.mark.parametrize("function", ["_read", "_write"])
@pytest.mark.usefixtures("phone_calls")
async def test_automations_file_error(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    automations_file: Path,
    setup_config: SetupConfig,
    fix_issue: FixIssue,
    function: str,
) -> None:
    """Test the alert is kept when automations.yaml can't be read or written."""
    await setup_config()

    with patch(
        f"homeassistant.helpers.config_editor.{function}",
        side_effect=HomeAssistantError("Failed"),
    ):
        result = await fix_issue()
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "not_loaded"

    assert load_yaml(automations_file) == [EXISTING_AUTOMATION]
    assert hass.states.get(ALERT_ENTITY).state == STATE_IDLE
    assert issue_registry.async_get_issue(DOMAIN, SUGGESTED_ISSUE)


@pytest.mark.parametrize(
    "option",
    [
        pytest.param("message: !secret text", id="template"),
        pytest.param("data: {actions: [{url: !secret text}]}", id="nested"),
        pytest.param("data: {!secret text : value}", id="key"),
        pytest.param("data: {chat_id: !secret number}", id="number"),
        pytest.param("can_acknowledge: !secret boolean", id="boolean"),
    ],
)
@pytest.mark.usefixtures("phone_calls")
async def test_secrets(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    automations_file: Path,
    option: str,
) -> None:
    """Test the values of secrets are not shown or copied to automations.yaml."""
    automations_file.with_name("secrets.yaml").write_text(
        "text: my secret\nnumber: 987654\nboolean: false\n", encoding="utf-8"
    )
    automations_file.with_name("configuration.yaml").write_text(
        f"{dump({DOMAIN: {'garage_door': ALERT_CONFIG}})}    {option}\n",
        encoding="utf-8",
    )
    assert await async_setup_component(hass, "repairs", {})
    assert await async_setup_component(hass, DOMAIN, await async_hass_config_yaml(hass))

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, SUGGESTED_ISSUE)
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "uses_secrets"
    assert "my secret" not in str(result)
    assert "987654" not in str(result)

    assert load_yaml(automations_file) == [EXISTING_AUTOMATION]
    assert hass.states.get(ALERT_ENTITY).state == STATE_IDLE
    issue = issue_registry.async_get_issue(DOMAIN, SUGGESTED_ISSUE)
    assert issue.data == {"object_id": "garage_door"}


@pytest.mark.usefixtures("phone_calls")
async def test_invalid_automation(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    automations_file: Path,
    setup_config: SetupConfig,
    fix_issue: FixIssue,
) -> None:
    """Test the alert is kept when its configuration is not valid in an automation."""
    await setup_config({"data": {"text": "{{ invalid"}})

    result = await fix_issue()
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "invalid_automation"

    assert load_yaml(automations_file) == [EXISTING_AUTOMATION]
    assert hass.states.get(ALERT_ENTITY).state == STATE_IDLE
    assert issue_registry.async_get_issue(DOMAIN, SUGGESTED_ISSUE)


@pytest.mark.usefixtures("phone_calls")
async def test_missing_actions(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    automations_file: Path,
    setup_config: SetupConfig,
) -> None:
    """Test the user creates the automation when notification actions don't exist."""
    alert = {"notifiers": ["phone", "tablet", "My TV"]}
    await setup_config(alert)
    suggestion = create_suggestion("garage_door", ALERT_SCHEMA(ALERT_CONFIG | alert))

    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, SUGGESTED_ISSUE)
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "missing_actions"
    assert result["description_placeholders"] == {
        "name": "Garage is open",
        "entity_id": ALERT_ENTITY,
        "actions": "`notify.tablet`, `notify.My TV`",
        "automation": suggestion["automation"],
    }

    assert load_yaml(automations_file) == [EXISTING_AUTOMATION]
    assert hass.states.get(ALERT_ENTITY).state == STATE_IDLE
    assert issue_registry.async_get_issue(DOMAIN, SUGGESTED_ISSUE)
    assert issue_registry.async_get_issue(DOMAIN, REMOVE_ISSUE) is None


@pytest.mark.usefixtures("phone_calls")
async def test_action_removed_before_confirming(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    automations_file: Path,
    setup_config: SetupConfig,
) -> None:
    """Test the actions are checked again when the user confirms."""
    await setup_config()
    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, SUGGESTED_ISSUE)
    assert result["type"] == FlowResultType.FORM

    hass.services.async_remove("notify", "phone")
    result = await process_repair_fix_flow(client, result["flow_id"], {})
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "missing_actions"
    assert load_yaml(automations_file) == [EXISTING_AUTOMATION]


@pytest.mark.usefixtures("phone_calls")
async def test_existing_automation_is_kept(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    automations_file: Path,
    setup_config: SetupConfig,
    fix_issue: FixIssue,
) -> None:
    """Test an automation that was created before is turned on without changing it."""
    mock_restore_cache(hass, [State("automation.changed_by_the_user", STATE_OFF)])
    await setup_config()
    automations = [
        EXISTING_AUTOMATION,
        EXISTING_AUTOMATION | {"id": AUTOMATION_ID, "alias": "Changed by the user"},
    ]
    automations_file.write_text(dump(automations), encoding="utf-8")

    result = await fix_issue()
    assert result["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    assert load_yaml(automations_file) == automations
    assert hass.states.get("automation.changed_by_the_user").state == STATE_ON
    assert hass.states.get(ALERT_ENTITY) is None
    assert issue_registry.async_get_issue(DOMAIN, REMOVE_ISSUE)


@pytest.mark.usefixtures("phone_calls")
async def test_fix_twice(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    automations_file: Path,
    setup_config: SetupConfig,
) -> None:
    """Test confirming two open flows creates one automation."""
    await setup_config()
    client = await hass_client()
    flows = [
        await start_repair_fix_flow(client, DOMAIN, SUGGESTED_ISSUE) for _ in range(2)
    ]
    for flow in flows:
        result = await process_repair_fix_flow(client, flow["flow_id"], {})
        assert result["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    automations = load_yaml(automations_file)
    assert [item["id"] for item in automations] == ["other", AUTOMATION_ID]


async def test_restart_with_replaced_alert(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    automations_file: Path,
    setup_config: SetupConfig,
) -> None:
    """Test a replaced alert is not set up when it is still in the configuration."""
    automations = [
        EXISTING_AUTOMATION | {"id": AUTOMATION_ID, "alias": "Garage is open"}
    ]
    automations_file.write_text(dump(automations), encoding="utf-8")
    await setup_config()

    assert hass.states.get(AUTOMATION_ENTITY).state == STATE_ON
    assert hass.states.get(ALERT_ENTITY) is None
    assert issue_registry.async_get_issue(DOMAIN, "deprecated_integration")
    assert issue_registry.async_get_issue(DOMAIN, REMOVE_ISSUE)
    assert issue_registry.async_get_issue(DOMAIN, SUGGESTED_ISSUE) is None


@pytest.mark.usefixtures("phone_calls")
async def test_restart_with_invalid_automation(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    automations_file: Path,
    setup_config: SetupConfig,
    fix_issue: FixIssue,
) -> None:
    """Test the alert is kept when the automation that replaces it is not valid."""
    automations = [
        EXISTING_AUTOMATION
        | {
            "id": AUTOMATION_ID,
            "alias": "Garage is open",
            "triggers": [{"trigger": "invalid"}],
        }
    ]
    automations_file.write_text(dump(automations), encoding="utf-8")
    await setup_config()

    assert hass.states.get(AUTOMATION_ENTITY).state == STATE_UNAVAILABLE
    assert hass.states.get(ALERT_ENTITY).state == STATE_IDLE
    assert issue_registry.async_get_issue(DOMAIN, REMOVE_ISSUE) is None

    result = await fix_issue()
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "not_loaded"
    await hass.async_block_till_done()

    assert load_yaml(automations_file) == automations
    assert hass.states.get(ALERT_ENTITY).state == STATE_IDLE
    assert issue_registry.async_get_issue(DOMAIN, SUGGESTED_ISSUE)


async def test_restart_with_removed_automation(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    setup_config: SetupConfig,
) -> None:
    """Test the alert is set up when its automation only exists in the registry."""
    entity_registry.async_get_or_create(
        "automation", "automation", AUTOMATION_ID, object_id_base="garage_is_open"
    )
    hass.states.async_set(
        AUTOMATION_ENTITY, STATE_UNAVAILABLE, {"id": AUTOMATION_ID, "restored": True}
    )
    await setup_config()

    assert hass.states.get(ALERT_ENTITY).state == STATE_IDLE
    assert issue_registry.async_get_issue(DOMAIN, SUGGESTED_ISSUE)
    assert issue_registry.async_get_issue(DOMAIN, REMOVE_ISSUE) is None
