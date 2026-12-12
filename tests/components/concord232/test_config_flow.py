"""Tests for the Concord232 config flow."""

import asyncio
from datetime import timedelta
import threading
from types import ModuleType
from typing import Any
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
import requests

from homeassistant.components.alarm_control_panel import (
    DOMAIN as ALARM_DOMAIN,
    AlarmControlPanelEntityStateAttribute,
    AlarmControlPanelService,
    AlarmControlPanelServiceArgument,
)
from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.concord232 import (
    DATA_CONNECT_JOBS,
    DATA_YAML_IMPORTS,
    IMPORT_DEBOUNCE,
    alarm_control_panel,
    async_import_yaml,
    binary_sensor,
)
from homeassistant.components.concord232.const import (
    CONF_EXCLUDE_ZONES,
    CONF_PLATFORMS,
    CONF_ZONE_TYPES,
    DEFAULT_PORT,
    DOMAIN,
    MODE_AUDIBLE,
    MODE_SILENT,
)
from homeassistant.config_entries import SOURCE_IMPORT, SOURCE_USER
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    CONF_CODE,
    CONF_ENTITY_NAMESPACE,
    CONF_HOST,
    CONF_MODE,
    CONF_NAME,
    CONF_PLATFORM,
    CONF_PORT,
    CONF_SCAN_INTERVAL,
    EVENT_HOMEASSISTANT_STOP,
    TargetKey,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import finish_yaml_import, import_yaml, setup_integration

USER_INPUT = {CONF_HOST: "localhost", CONF_PORT: DEFAULT_PORT}
ALARM_YAML = {
    CONF_HOST: "localhost",
    CONF_PORT: DEFAULT_PORT,
    CONF_NAME: "Test Alarm",
    CONF_CODE: "1234",
    CONF_MODE: MODE_SILENT,
}
ALARM_ONLY = ["alarm_control_panel"]
SENSORS_ONLY = ["binary_sensor"]
BOTH_PLATFORMS = ["alarm_control_panel", "binary_sensor"]


@pytest.mark.usefixtures("mock_concord232_client")
async def test_user_flow(hass: HomeAssistant) -> None:
    """Test a successful user flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "localhost"
    assert result["data"] == USER_INPUT


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(requests.exceptions.ConnectionError("boom"), id="connection"),
        pytest.param(KeyError("partitions"), id="json_without_partitions"),
        pytest.param(TypeError("list indices"), id="json_not_an_object"),
    ],
)
async def test_user_flow_cannot_connect_recovers(
    hass: HomeAssistant, mock_concord232_client: MagicMock, error: Exception
) -> None:
    """Test an unreachable or foreign server shows an error and can recover."""
    mock_concord232_client.list_partitions.side_effect = error
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    mock_concord232_client.list_partitions.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_server_does_not_answer_recovers(
    hass: HomeAssistant, hanging_server: threading.Event
) -> None:
    """Test a server that never answers shows an error instead of hanging."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    hanging_server.set()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_form_retries_and_import_share_one_executor_job(
    hass: HomeAssistant,
    hanging_server: threading.Event,
    mock_concord232_client_class: MagicMock,
) -> None:
    """Test connection checks do not each block a thread on a hanging server."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    for _ in range(3):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "cannot_connect"}

    # The import of the same server waits for the job of the form as well
    await import_yaml(hass, ALARM_YAML)
    assert not hass.config_entries.async_entries(DOMAIN)

    # Every job creates its own client: only the first submission started one
    assert mock_concord232_client_class.call_count == 1
    assert len(hass.data[DATA_CONNECT_JOBS]) == 1

    # The job is released once the server answers and the next check connects
    job = hass.data[DATA_CONNECT_JOBS]["localhost", DEFAULT_PORT]
    hanging_server.set()
    await job
    await hass.async_block_till_done()
    assert not hass.data[DATA_CONNECT_JOBS]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    # One more job for this check and one for the setup of the new entry
    assert mock_concord232_client_class.call_count == 3
    assert not hass.data[DATA_CONNECT_JOBS]


async def test_user_flow_checks_the_zones_endpoint(
    hass: HomeAssistant, mock_concord232_client: MagicMock
) -> None:
    """Test the user flow validates the zones the entry setup will load."""
    mock_concord232_client.list_zones.side_effect = KeyError("zones")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    mock_concord232_client.list_zones.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_import_checks_the_endpoints_of_its_platforms(
    hass: HomeAssistant, mock_concord232_client: MagicMock
) -> None:
    """Test the import validates the zones only when it sets up sensors."""
    mock_concord232_client.list_zones.side_effect = KeyError("zones")
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={**USER_INPUT, CONF_HOST: "sensors.local"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"

    mock_concord232_client.list_zones.reset_mock(side_effect=True)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=ALARM_YAML
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    mock_concord232_client.list_zones.assert_not_called()


async def test_yaml_import_of_server_that_does_not_answer(
    hass: HomeAssistant,
    hanging_server: threading.Event,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a server that never answers fails the import and frees its lock."""
    await import_yaml(hass, ALARM_YAML, {**USER_INPUT, CONF_EXCLUDE_ZONES: [2]})

    assert not hass.config_entries.async_entries(DOMAIN)
    assert issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_cannot_connect_localhost_5007"
    )
    assert not hass.data[DATA_YAML_IMPORTS]["localhost", DEFAULT_PORT].lock.locked()

    # A later import of the same server is not stuck behind the failed one
    hanging_server.set()
    await import_yaml(hass, ALARM_YAML, {**USER_INPUT, CONF_EXCLUDE_ZONES: [2]})

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].data == {**USER_INPUT, CONF_PLATFORMS: BOTH_PLATFORMS}
    assert not issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_cannot_connect_localhost_5007"
    )


@pytest.mark.usefixtures("mock_concord232_client")
async def test_user_flow_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the same host and port cannot be added twice."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_concord232_client")
async def test_import_flow(hass: HomeAssistant) -> None:
    """Test importing YAML platform configuration."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={
            CONF_HOST: "localhost",
            CONF_PORT: DEFAULT_PORT,
            CONF_NAME: "Test Alarm",
            CONF_CODE: "1234",
            CONF_MODE: MODE_SILENT,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Test Alarm"
    assert result["data"] == {**USER_INPUT, CONF_PLATFORMS: ALARM_ONLY}
    assert result["options"] == {
        CONF_NAME: "Test Alarm",
        CONF_CODE: "1234",
        CONF_MODE: MODE_SILENT,
    }


async def test_import_flow_cannot_connect(
    hass: HomeAssistant, mock_concord232_client: MagicMock
) -> None:
    """Test the import flow aborts when the server is unreachable."""
    mock_concord232_client.list_partitions.side_effect = (
        requests.exceptions.ConnectionError("boom")
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={CONF_HOST: "localhost", CONF_PORT: DEFAULT_PORT},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


@pytest.mark.usefixtures("mock_concord232_client")
async def test_import_flow_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the import flow aborts for an already configured server."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={CONF_HOST: "localhost", CONF_PORT: DEFAULT_PORT},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_concord232_client")
async def test_yaml_alarm_platform_creates_entry_and_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test alarm-only YAML imports the alarm panel and creates an issue."""
    assert await async_setup_component(
        hass,
        ALARM_DOMAIN,
        {
            ALARM_DOMAIN: {
                CONF_PLATFORM: DOMAIN,
                CONF_HOST: "localhost",
                CONF_PORT: DEFAULT_PORT,
            }
        },
    )
    await finish_yaml_import(hass)

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].data == {**USER_INPUT, CONF_PLATFORMS: ALARM_ONLY}
    assert issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )
    # The YAML schema's default name names the panel and titles the entry.
    # The YAML configured no zone sensors, so the entry creates none
    assert hass.states.get("alarm_control_panel.concord232") is not None
    assert not hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)


@pytest.mark.usefixtures("mock_concord232_client")
async def test_yaml_sensor_platform_creates_no_alarm_panel(
    hass: HomeAssistant,
) -> None:
    """Test sensor-only YAML does not gain an alarm panel without a code."""
    assert await async_setup_component(
        hass,
        BINARY_SENSOR_DOMAIN,
        {BINARY_SENSOR_DOMAIN: {CONF_PLATFORM: DOMAIN, CONF_HOST: "localhost"}},
    )
    await finish_yaml_import(hass)

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].data == {**USER_INPUT, CONF_PLATFORMS: SENSORS_ONLY}
    assert hass.states.get("binary_sensor.front_door") is not None
    assert not hass.states.async_entity_ids(ALARM_DOMAIN)

    # Reloading does not add the panel either
    await hass.config_entries.async_reload(entries[0].entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.front_door") is not None
    assert not hass.states.async_entity_ids(ALARM_DOMAIN)

    # The options only configure the panel, so there are none to change
    assert entries[0].supports_options
    result = await hass.config_entries.options.async_init(entries[0].entry_id)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_alarm_panel"

    assert await hass.config_entries.async_unload(entries[0].entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.front_door") is None


async def test_failed_alarm_import_leaves_sensor_entry_without_panel(
    hass: HomeAssistant, mock_concord232_client: MagicMock
) -> None:
    """Test a sensor import after a failed alarm import creates no panel.

    The panel's code was never imported, so a panel would be unprotected.
    """
    mock_concord232_client.list_partitions.side_effect = (
        requests.exceptions.ConnectionError("boom")
    )
    await import_yaml(hass, ALARM_YAML)
    assert not hass.config_entries.async_entries(DOMAIN)

    mock_concord232_client.list_partitions.side_effect = None
    await import_yaml(hass, {**USER_INPUT, CONF_EXCLUDE_ZONES: [2]})
    await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].data[CONF_PLATFORMS] == SENSORS_ONLY
    assert hass.states.get("binary_sensor.front_door") is not None
    assert not hass.states.async_entity_ids(ALARM_DOMAIN)


@pytest.mark.usefixtures("mock_concord232_client")
async def test_later_alarm_import_adds_panel_with_its_yaml_code(
    hass: HomeAssistant, mock_concord232_client: MagicMock
) -> None:
    """Test alarm YAML added later adds the panel, protected by its code."""
    # A code and mode the entry stored while it had no panel must not strip
    # or replace the code, mode or name the alarm YAML asks for
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        title="localhost",
        data={**USER_INPUT, CONF_PLATFORMS: SENSORS_ONLY},
        options={CONF_CODE: "", CONF_MODE: MODE_AUDIBLE, CONF_EXCLUDE_ZONES: [2]},
    )
    await setup_integration(hass, entry)
    assert not hass.states.async_entity_ids(ALARM_DOMAIN)

    await import_yaml(hass, ALARM_YAML)
    await hass.async_block_till_done()

    assert entry.data == {**USER_INPUT, CONF_PLATFORMS: BOTH_PLATFORMS}
    assert entry.options == {
        CONF_NAME: "Test Alarm",
        CONF_CODE: "1234",
        CONF_MODE: MODE_SILENT,
        CONF_EXCLUDE_ZONES: [2],
    }
    assert hass.states.get("binary_sensor.front_door") is not None
    state = hass.states.get("alarm_control_panel.test_alarm")
    assert state is not None
    assert (
        state.attributes[AlarmControlPanelEntityStateAttribute.CODE_ARM_REQUIRED]
        is True
    )

    await hass.services.async_call(
        ALARM_DOMAIN,
        AlarmControlPanelService.ARM_AWAY,
        {
            TargetKey.ENTITY_ID: "alarm_control_panel.test_alarm",
            AlarmControlPanelServiceArgument.CODE: "9999",
        },
        blocking=True,
    )
    mock_concord232_client.arm.assert_not_called()


@pytest.mark.usefixtures("mock_concord232_client")
async def test_options_support_follows_a_later_alarm_import(
    hass: HomeAssistant,
) -> None:
    """Test a sensor-only entry offers the options once its panel is imported."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        title="localhost",
        data={**USER_INPUT, CONF_PLATFORMS: SENSORS_ONLY},
    )
    await setup_integration(hass, entry)

    # The config entry caches this answer, so it must not depend on the panel
    assert entry.supports_options
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_alarm_panel"

    await import_yaml(hass, ALARM_YAML)
    assert entry.data == {**USER_INPUT, CONF_PLATFORMS: BOTH_PLATFORMS}

    assert entry.supports_options
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"


@pytest.mark.usefixtures("mock_concord232_client")
async def test_later_alarm_import_drops_stale_code_and_mode(
    hass: HomeAssistant, mock_concord232_client: MagicMock
) -> None:
    """Test a code stored without a panel does not gate a panel without code."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        title="localhost",
        data={**USER_INPUT, CONF_PLATFORMS: SENSORS_ONLY},
        options={CONF_CODE: "9999", CONF_MODE: MODE_SILENT, CONF_EXCLUDE_ZONES: [2]},
    )
    await setup_integration(hass, entry)

    # As the alarm platform schema passes a panel without code and mode
    await import_yaml(
        hass, {**USER_INPUT, CONF_NAME: "Test Alarm", CONF_MODE: MODE_AUDIBLE}
    )

    assert entry.data == {**USER_INPUT, CONF_PLATFORMS: BOTH_PLATFORMS}
    assert entry.options == {
        CONF_NAME: "Test Alarm",
        CONF_MODE: MODE_AUDIBLE,
        CONF_EXCLUDE_ZONES: [2],
    }
    state = hass.states.get("alarm_control_panel.test_alarm")
    assert state is not None
    assert (
        state.attributes[AlarmControlPanelEntityStateAttribute.CODE_ARM_REQUIRED]
        is False
    )

    await hass.services.async_call(
        ALARM_DOMAIN,
        AlarmControlPanelService.ARM_HOME,
        {TargetKey.ENTITY_ID: "alarm_control_panel.test_alarm"},
        blocking=True,
    )
    mock_concord232_client.arm.assert_called_once_with("stay")


@pytest.mark.usefixtures("mock_concord232_client")
async def test_later_sensor_import_adds_zone_sensors(hass: HomeAssistant) -> None:
    """Test sensor YAML added later adds the zone sensors to the entry."""
    await import_yaml(hass, ALARM_YAML)
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert hass.states.get("alarm_control_panel.test_alarm") is not None
    assert not hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)

    await import_yaml(hass, {**USER_INPUT, CONF_EXCLUDE_ZONES: [2]})
    await hass.async_block_till_done()

    assert entry.data == {**USER_INPUT, CONF_PLATFORMS: BOTH_PLATFORMS}
    assert hass.states.get("alarm_control_panel.test_alarm") is not None
    assert hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN) == [
        "binary_sensor.front_door"
    ]


async def test_yaml_platform_import_cannot_connect_issue(
    hass: HomeAssistant,
    mock_concord232_client: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a failed YAML import creates the cannot-connect issue."""
    mock_concord232_client.list_partitions.side_effect = (
        requests.exceptions.ConnectionError("boom")
    )
    assert await async_setup_component(
        hass,
        BINARY_SENSOR_DOMAIN,
        {
            BINARY_SENSOR_DOMAIN: {
                CONF_PLATFORM: DOMAIN,
                CONF_HOST: "localhost",
                CONF_PORT: DEFAULT_PORT,
            }
        },
    )
    await finish_yaml_import(hass)

    assert not hass.config_entries.async_entries(DOMAIN)
    assert issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_cannot_connect_localhost_5007"
    )


@pytest.mark.usefixtures("mock_concord232_client")
async def test_options_flow(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the options flow sets code and mode."""
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.supports_options

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_CODE: "1234", CONF_MODE: MODE_SILENT}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options == {CONF_CODE: "1234", CONF_MODE: MODE_SILENT}


async def test_options_change_takes_effect_without_manual_reload(
    hass: HomeAssistant,
    mock_concord232_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test saving options reloads the entry so the panel picks them up."""
    await setup_integration(hass, mock_config_entry)

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_MODE: MODE_SILENT}
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        ALARM_DOMAIN,
        AlarmControlPanelService.ARM_HOME,
        {TargetKey.ENTITY_ID: "alarm_control_panel.localhost"},
        blocking=True,
    )
    mock_concord232_client.arm.assert_called_once_with("stay", "silent")


async def test_empty_code_option_means_no_code(
    hass: HomeAssistant,
    mock_concord232_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an empty code option allows codeless arming."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, options={CONF_CODE: ""})
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        ALARM_DOMAIN,
        AlarmControlPanelService.ARM_AWAY,
        {TargetKey.ENTITY_ID: "alarm_control_panel.localhost"},
        blocking=True,
    )
    mock_concord232_client.arm.assert_called_once_with("away")


@pytest.mark.usefixtures("mock_concord232_client")
async def test_second_import_merges_alarm_options(hass: HomeAssistant) -> None:
    """Test the alarm platform's import enriches the entry the other created."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={CONF_HOST: "localhost", CONF_PORT: DEFAULT_PORT},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={
            CONF_HOST: "localhost",
            CONF_PORT: DEFAULT_PORT,
            CONF_NAME: "Test Alarm",
            CONF_CODE: "1234",
            CONF_MODE: MODE_SILENT,
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].data == {**USER_INPUT, CONF_PLATFORMS: BOTH_PLATFORMS}
    assert entries[0].options == {
        CONF_NAME: "Test Alarm",
        CONF_CODE: "1234",
        CONF_MODE: MODE_SILENT,
    }
    assert entries[0].title == "Test Alarm"


@pytest.mark.usefixtures("mock_concord232_client")
async def test_import_alongside_other_server_creates_second_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test importing a second server coexists with an unrelated entry."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={CONF_HOST: "otherhost", CONF_PORT: DEFAULT_PORT},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(hass.config_entries.async_entries(DOMAIN)) == 2


@pytest.mark.usefixtures("mock_concord232_client")
async def test_import_does_not_overwrite_user_entry_options(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test stale YAML never overwrites options on a user-configured entry."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, options={CONF_CODE: "5678", CONF_MODE: MODE_AUDIBLE}
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={
            CONF_HOST: "localhost",
            CONF_PORT: DEFAULT_PORT,
            CONF_CODE: "1234",
            CONF_MODE: MODE_SILENT,
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.options == {CONF_CODE: "5678", CONF_MODE: MODE_AUDIBLE}


@pytest.mark.usefixtures("mock_concord232_client")
async def test_user_flow_rejects_invalid_port(hass: HomeAssistant) -> None:
    """Test an out-of-range port is rejected by the schema."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with pytest.raises(InvalidData):
        await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "localhost", CONF_PORT: -1}
        )


@pytest.mark.usefixtures("mock_concord232_client")
async def test_import_carries_zone_options(hass: HomeAssistant) -> None:
    """Test exclude_zones and zone_types survive the YAML import."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={
            CONF_HOST: "localhost",
            CONF_PORT: DEFAULT_PORT,
            CONF_EXCLUDE_ZONES: [2],
            CONF_ZONE_TYPES: {1: "door"},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"] == {
        CONF_EXCLUDE_ZONES: [2],
        CONF_ZONE_TYPES: {"1": "door"},
    }


async def test_import_recovery_clears_cannot_connect_issue(
    hass: HomeAssistant,
    mock_concord232_client: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a successful import removes the earlier failed-import issue."""
    mock_concord232_client.list_partitions.side_effect = (
        requests.exceptions.ConnectionError("boom")
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={CONF_HOST: "localhost", CONF_PORT: DEFAULT_PORT},
    )
    assert result["reason"] == "cannot_connect"
    assert issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_cannot_connect_localhost_5007"
    )

    mock_concord232_client.list_partitions.side_effect = None
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={CONF_HOST: "localhost", CONF_PORT: DEFAULT_PORT},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert not issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_cannot_connect_localhost_5007"
    )
    assert issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )


@pytest.mark.usefixtures("mock_concord232_client")
async def test_options_flow_preserves_zone_options(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test saving code and mode keeps the imported zone settings."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={CONF_EXCLUDE_ZONES: [2], CONF_ZONE_TYPES: {"1": "door"}},
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_CODE: "1234", CONF_MODE: MODE_SILENT}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options == {
        CONF_CODE: "1234",
        CONF_MODE: MODE_SILENT,
        CONF_EXCLUDE_ZONES: [2],
        CONF_ZONE_TYPES: {"1": "door"},
    }


@pytest.mark.usefixtures("mock_concord232_client")
async def test_stale_yaml_does_not_overwrite_later_changes(hass: HomeAssistant) -> None:
    """Test YAML left in place cannot undo options or title changed later."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        title="My Alarm",
        data={**USER_INPUT, CONF_PLATFORMS: ALARM_ONLY},
        options={CONF_NAME: "Old Name", CONF_CODE: "5678", CONF_MODE: MODE_AUDIBLE},
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={
            CONF_HOST: "localhost",
            CONF_PORT: DEFAULT_PORT,
            CONF_NAME: "Test Alarm",
            CONF_CODE: "1234",
            CONF_MODE: MODE_SILENT,
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data == {**USER_INPUT, CONF_PLATFORMS: ALARM_ONLY}
    assert entry.options == {
        CONF_NAME: "Old Name",
        CONF_CODE: "5678",
        CONF_MODE: MODE_AUDIBLE,
    }
    assert entry.title == "My Alarm"


async def test_failed_import_issue_is_scoped_per_server(
    hass: HomeAssistant,
    mock_concord232_client: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test one server importing does not clear another server's failure."""
    mock_concord232_client.list_partitions.side_effect = (
        requests.exceptions.ConnectionError("boom")
    )
    await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={CONF_HOST: "deadhost", CONF_PORT: DEFAULT_PORT},
    )
    assert issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_cannot_connect_deadhost_5007"
    )

    mock_concord232_client.list_partitions.side_effect = None
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={CONF_HOST: "localhost", CONF_PORT: DEFAULT_PORT},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_cannot_connect_deadhost_5007"
    )


@pytest.mark.usefixtures("mock_concord232_client")
async def test_cleared_code_survives_reimport(hass: HomeAssistant) -> None:
    """Test clearing the code in options is not undone by stale YAML."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        title="localhost",
        data={CONF_HOST: "localhost", CONF_PORT: DEFAULT_PORT},
        options={CONF_CODE: "5678", CONF_MODE: MODE_AUDIBLE},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_MODE: MODE_AUDIBLE}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_CODE] == ""

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={
            CONF_HOST: "localhost",
            CONF_PORT: DEFAULT_PORT,
            CONF_CODE: "5678",
            CONF_MODE: MODE_AUDIBLE,
        },
    )
    assert result["reason"] == "already_configured"
    assert entry.options[CONF_CODE] == ""


@pytest.mark.usefixtures("mock_concord232_client")
async def test_concurrent_platform_imports_create_one_entry(
    hass: HomeAssistant,
) -> None:
    """Test simultaneous platform imports merge into a single entry."""
    await import_yaml(
        hass,
        {
            CONF_HOST: "localhost",
            CONF_PORT: DEFAULT_PORT,
            CONF_NAME: "Test Alarm",
            CONF_CODE: "1234",
            CONF_MODE: MODE_SILENT,
        },
        {CONF_HOST: "localhost", CONF_PORT: DEFAULT_PORT},
    )

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].title == "Test Alarm"
    assert entries[0].data == {**USER_INPUT, CONF_PLATFORMS: BOTH_PLATFORMS}
    assert entries[0].options == {
        CONF_NAME: "Test Alarm",
        CONF_CODE: "1234",
        CONF_MODE: MODE_SILENT,
    }


@pytest.mark.usefixtures("mock_concord232_client")
@pytest.mark.parametrize("host", ["bad host", "localhost:5007", "https://localhost"])
async def test_user_flow_invalid_host_recovers(hass: HomeAssistant, host: str) -> None:
    """Test a malformed host shows an error and the flow can recover."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: host, CONF_PORT: DEFAULT_PORT}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_host"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@callback
def _async_pass_import_debounce(hass: HomeAssistant) -> None:
    """Start the import of the queued YAML blocks without waiting for it."""
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=IMPORT_DEBOUNCE + 1)
    )


HOST_SPELLINGS = ["LocalHost", "localhost.", "http://localhost", "http://LOCALHOST/"]


@pytest.mark.usefixtures("mock_concord232_client")
@pytest.mark.parametrize("host", HOST_SPELLINGS)
async def test_user_flow_normalizes_host(hass: HomeAssistant, host: str) -> None:
    """Test the entry stores the normalized host, so respellings match it."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: host, CONF_PORT: DEFAULT_PORT}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "localhost"
    assert result["data"] == USER_INPUT

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: host, CONF_PORT: DEFAULT_PORT}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_concord232_client")
@pytest.mark.parametrize("host", HOST_SPELLINGS)
async def test_yaml_platforms_spelling_host_differently_share_entry(
    hass: HomeAssistant, host: str
) -> None:
    """Test both platforms import into one entry when they respell the host."""
    assert await async_setup_component(
        hass,
        ALARM_DOMAIN,
        {ALARM_DOMAIN: {CONF_PLATFORM: DOMAIN, CONF_HOST: "localhost"}},
    )
    assert await async_setup_component(
        hass,
        BINARY_SENSOR_DOMAIN,
        {
            BINARY_SENSOR_DOMAIN: {
                CONF_PLATFORM: DOMAIN,
                CONF_HOST: host,
                CONF_PORT: DEFAULT_PORT,
                CONF_EXCLUDE_ZONES: [2],
            }
        },
    )
    await finish_yaml_import(hass)

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].data == {**USER_INPUT, CONF_PLATFORMS: BOTH_PLATFORMS}
    assert entries[0].options[CONF_EXCLUDE_ZONES] == [2]
    assert len(hass.states.async_entity_ids(ALARM_DOMAIN)) == 1
    assert hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN) == [
        "binary_sensor.front_door"
    ]


@pytest.mark.usefixtures("mock_concord232_client")
async def test_import_invalid_host_creates_issue(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test a malformed YAML host fails the import with its own issue."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={CONF_HOST: "bad host", CONF_PORT: DEFAULT_PORT},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "invalid_host"
    issue = issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_invalid_host_bad host_5007"
    )
    assert issue is not None
    assert issue.translation_key == "deprecated_yaml_import_issue_invalid_host"
    assert issue.translation_placeholders == {"host": "bad host", "port": "5007"}
    assert not hass.config_entries.async_entries(DOMAIN)


@pytest.mark.usefixtures("mock_concord232_client")
@pytest.mark.parametrize(
    ("import_data", "expected_options"),
    [
        pytest.param(
            {CONF_EXCLUDE_ZONES: [1], CONF_ZONE_TYPES: {2: "window"}},
            {
                CONF_CODE: "5678",
                CONF_EXCLUDE_ZONES: [1],
                CONF_ZONE_TYPES: {"2": "window"},
            },
            id="sensor_yaml_changed",
        ),
        pytest.param(
            {CONF_EXCLUDE_ZONES: [], CONF_ZONE_TYPES: {}},
            {CONF_CODE: "5678"},
            id="sensor_yaml_emptied",
        ),
        pytest.param(
            {CONF_NAME: "Test Alarm", CONF_CODE: "1234"},
            {
                CONF_NAME: "Test Alarm",
                CONF_CODE: "5678",
                CONF_EXCLUDE_ZONES: [2],
                CONF_ZONE_TYPES: {"1": "door"},
            },
            id="alarm_yaml_leaves_zone_options",
        ),
    ],
)
async def test_reimport_follows_sensor_yaml_zone_options(
    hass: HomeAssistant,
    import_data: dict[str, Any],
    expected_options: dict[str, Any],
) -> None:
    """Test zone options track the binary sensor YAML on every import."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        title="My Alarm",
        data=USER_INPUT,
        options={
            CONF_CODE: "5678",
            CONF_EXCLUDE_ZONES: [2],
            CONF_ZONE_TYPES: {"1": "door"},
        },
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data={**USER_INPUT, **import_data}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.options == expected_options


@pytest.mark.usefixtures("mock_concord232_client")
async def test_second_yaml_alarm_for_same_server_warns(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a second YAML alarm panel for one server is ignored and reported."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=ALARM_YAML
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert "Ignoring YAML alarm control panel" not in caplog.text

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={**ALARM_YAML, CONF_HOST: "LOCALHOST", CONF_NAME: "Second Alarm"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert "Ignoring YAML alarm control panel Second Alarm" in caplog.text

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].title == "Test Alarm"
    # The dropped panel is also reported where the user will see it
    issue = issue_registry.async_get_issue(
        DOMAIN, "yaml_alarm_panel_not_imported_localhost_5007_Second Alarm"
    )
    assert issue is not None
    assert issue.translation_key == "yaml_alarm_panel_not_imported"
    assert issue.translation_placeholders == {
        "name": "Second Alarm",
        "host": "localhost",
        "port": "5007",
    }


async def test_second_yaml_alarm_imports_after_first_failed(
    hass: HomeAssistant,
    mock_concord232_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an alarm panel whose import failed does not block the next one."""
    mock_concord232_client.list_partitions.side_effect = (
        requests.exceptions.ConnectionError("boom")
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=ALARM_YAML
    )
    assert result["reason"] == "cannot_connect"

    mock_concord232_client.list_partitions.side_effect = None
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=ALARM_YAML
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert "Ignoring YAML alarm control panel" not in caplog.text


async def test_user_flow_accepts_bracketed_ipv6(
    hass: HomeAssistant, mock_concord232_client_class: MagicMock
) -> None:
    """Test an IPv6 literal works with or without its brackets."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "[::1]", CONF_PORT: DEFAULT_PORT}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: "::1", CONF_PORT: DEFAULT_PORT}
    mock_concord232_client_class.assert_any_call("http://[::1]:5007")


async def test_slow_server_does_not_block_import_of_another_server(
    hass: HomeAssistant, mock_concord232_client_class: MagicMock
) -> None:
    """Test the import lock only serializes imports of the same server."""
    release = threading.Event()
    slow_client = MagicMock()

    def _answer_late() -> list[dict[str, str]]:
        release.wait(10)
        return [{"arming_level": "Off"}]

    slow_client.list_partitions.side_effect = _answer_late
    slow_client.list_zones.return_value = []
    reachable_client = mock_concord232_client_class.return_value
    mock_concord232_client_class.side_effect = lambda url: (
        slow_client if "slow.local" in url else reachable_client
    )

    # As when a YAML platform imports: the integration is already set up, so
    # setting up the new entry does not wait for the pending import flows
    await setup_integration(
        hass,
        MockConfigEntry(
            domain=DOMAIN, data={CONF_HOST: "other.local", CONF_PORT: DEFAULT_PORT}
        ),
    )

    async_import_yaml(hass, {CONF_HOST: "slow.local", CONF_PORT: DEFAULT_PORT})
    async_import_yaml(hass, USER_INPUT)
    _async_pass_import_debounce(hass)
    try:
        # Waiting for all tasks would wait for the slow server too
        async with asyncio.timeout(5):
            while len(hass.config_entries.async_entries(DOMAIN)) < 2:
                await asyncio.sleep(0.01)

        entries = hass.config_entries.async_entries(DOMAIN)
        assert [entry.data[CONF_HOST] for entry in entries] == [
            "other.local",
            "localhost",
        ]
    finally:
        release.set()

    await hass.async_block_till_done()
    entries = hass.config_entries.async_entries(DOMAIN)
    assert [entry.data[CONF_HOST] for entry in entries] == [
        "other.local",
        "localhost",
        "slow.local",
    ]


@pytest.mark.usefixtures("mock_concord232_client")
async def test_yaml_sensor_blocks_for_same_server_are_aggregated(
    hass: HomeAssistant,
) -> None:
    """Test two binary sensor YAML blocks for one server keep all their zones.

    Each block used to create its own sensors, so a zone excluded by only
    one of the blocks still had a sensor.
    """
    assert await async_setup_component(
        hass,
        BINARY_SENSOR_DOMAIN,
        {
            BINARY_SENSOR_DOMAIN: [
                {
                    CONF_PLATFORM: DOMAIN,
                    CONF_HOST: "localhost",
                    CONF_EXCLUDE_ZONES: [2],
                    CONF_ZONE_TYPES: {1: "window"},
                },
                {
                    CONF_PLATFORM: DOMAIN,
                    CONF_HOST: "localhost",
                    CONF_EXCLUDE_ZONES: [1],
                },
            ]
        },
    )
    await finish_yaml_import(hass)

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].options == {CONF_ZONE_TYPES: {"1": "window"}}
    front_door = hass.states.get("binary_sensor.front_door")
    assert front_door is not None
    assert front_door.attributes["device_class"] == "window"
    assert hass.states.get("binary_sensor.hall_motion") is not None


@pytest.mark.usefixtures("mock_concord232_client")
@pytest.mark.parametrize(
    ("blocks", "expected_options"),
    [
        pytest.param(
            [
                {CONF_EXCLUDE_ZONES: [2, 1, 3], CONF_ZONE_TYPES: {}},
                {CONF_EXCLUDE_ZONES: [1, 2], CONF_ZONE_TYPES: {}},
            ],
            [{CONF_EXCLUDE_ZONES: [1, 2, 3]}, {CONF_EXCLUDE_ZONES: [1, 2]}],
            id="zone_excluded_by_every_block_stays_excluded",
        ),
        pytest.param(
            [
                {CONF_EXCLUDE_ZONES: [], CONF_ZONE_TYPES: {1: "door"}},
                {CONF_EXCLUDE_ZONES: [], CONF_ZONE_TYPES: {1: "window", 2: "motion"}},
            ],
            [
                {CONF_ZONE_TYPES: {"1": "door"}},
                {CONF_ZONE_TYPES: {"1": "door", "2": "motion"}},
            ],
            id="first_device_class_wins",
        ),
        pytest.param(
            [
                {CONF_EXCLUDE_ZONES: [1], CONF_ZONE_TYPES: {1: "window"}},
                {CONF_EXCLUDE_ZONES: [], CONF_ZONE_TYPES: {}},
            ],
            [{CONF_EXCLUDE_ZONES: [1]}, {}],
            id="device_class_of_excluded_zone_is_dropped",
        ),
    ],
)
async def test_reimport_aggregates_current_sensor_yaml_blocks(
    hass: HomeAssistant,
    blocks: list[dict[str, Any]],
    expected_options: list[dict[str, Any]],
) -> None:
    """Test the aggregate is rebuilt from the YAML blocks of this start.

    The options stored by an earlier start are not part of it, so editing
    the YAML and restarting takes effect.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        title="My Alarm",
        data=USER_INPUT,
        options={
            CONF_CODE: "5678",
            CONF_EXCLUDE_ZONES: [4],
            CONF_ZONE_TYPES: {"3": "smoke"},
        },
    )
    entry.add_to_hass(hass)

    for block, expected in zip(blocks, expected_options, strict=True):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_IMPORT}, data={**USER_INPUT, **block}
        )
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "already_configured"
        assert entry.options == {CONF_CODE: "5678", **expected}


@pytest.mark.usefixtures("mock_concord232_client")
async def test_sensor_blocks_of_other_server_are_not_aggregated(
    hass: HomeAssistant,
) -> None:
    """Test each server aggregates only its own binary sensor YAML blocks."""
    for host, exclude in (("localhost", [1]), ("other.local", [2])):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_IMPORT},
            data={
                CONF_HOST: host,
                CONF_PORT: DEFAULT_PORT,
                CONF_EXCLUDE_ZONES: exclude,
            },
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["options"] == {CONF_EXCLUDE_ZONES: exclude}


TWO_SENSOR_BLOCKS = [
    {
        CONF_PLATFORM: DOMAIN,
        CONF_HOST: "localhost",
        CONF_EXCLUDE_ZONES: [2, 3],
        CONF_ZONE_TYPES: {1: "window"},
    },
    {CONF_PLATFORM: DOMAIN, CONF_HOST: "localhost", CONF_EXCLUDE_ZONES: [1, 3]},
]
TWO_SENSOR_BLOCKS_OPTIONS = {
    CONF_EXCLUDE_ZONES: [3],
    CONF_ZONE_TYPES: {"1": "window"},
}


async def _async_set_up_yaml_blocks(
    hass: HomeAssistant, platform: ModuleType, blocks: list[dict[str, Any]]
) -> None:
    """Set up the YAML blocks of a platform the way its entity component does.

    After a restart the entry of the server can be loaded before the YAML
    platforms are set up. The entity component validates each block and
    starts all their setups together.
    """
    for block in blocks:
        hass.async_create_task(
            platform.async_setup_platform(
                hass, platform.PLATFORM_SCHEMA(block), MagicMock()
            )
        )
    await finish_yaml_import(hass)


@pytest.mark.usefixtures("mock_concord232_client")
async def test_first_import_of_sensor_blocks_sets_up_entry_once(
    hass: HomeAssistant, mock_concord232_client_class: MagicMock
) -> None:
    """Test the entry is created with the options of all blocks combined."""
    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as mock_reload:
        assert await async_setup_component(
            hass, BINARY_SENSOR_DOMAIN, {BINARY_SENSOR_DOMAIN: TWO_SENSOR_BLOCKS}
        )
        await finish_yaml_import(hass)

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].options == TWO_SENSOR_BLOCKS_OPTIONS
    mock_reload.assert_not_called()
    # One client to validate the import and one for the entry
    assert mock_concord232_client_class.call_count == 2


@pytest.mark.usefixtures("mock_concord232_client")
async def test_restart_with_unchanged_sensor_blocks_does_not_reload(
    hass: HomeAssistant,
) -> None:
    """Test several sensor blocks do not reload the entry on every start."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        title="localhost",
        data={**USER_INPUT, CONF_PLATFORMS: SENSORS_ONLY},
        options=TWO_SENSOR_BLOCKS_OPTIONS,
    )
    await setup_integration(hass, entry)

    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as mock_reload:
        await _async_set_up_yaml_blocks(hass, binary_sensor, TWO_SENSOR_BLOCKS)

    mock_reload.assert_not_called()
    assert entry.data == {**USER_INPUT, CONF_PLATFORMS: SENSORS_ONLY}
    assert entry.options == TWO_SENSOR_BLOCKS_OPTIONS
    assert (
        hass.states.get("binary_sensor.front_door").attributes[ATTR_DEVICE_CLASS]
        == "window"
    )


@pytest.mark.usefixtures("mock_concord232_client")
async def test_restart_with_changed_sensor_blocks_reloads_once(
    hass: HomeAssistant,
) -> None:
    """Test edited sensor blocks are applied with a single reload."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        title="localhost",
        data={**USER_INPUT, CONF_PLATFORMS: SENSORS_ONLY},
        options={CONF_EXCLUDE_ZONES: [1], CONF_ZONE_TYPES: {"2": "occupancy"}},
    )
    await setup_integration(hass, entry)
    assert hass.states.get("binary_sensor.front_door") is None

    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as mock_reload:
        await _async_set_up_yaml_blocks(hass, binary_sensor, TWO_SENSOR_BLOCKS)

    mock_reload.assert_called_once_with(entry.entry_id)
    assert entry.options == TWO_SENSOR_BLOCKS_OPTIONS
    assert (
        hass.states.get("binary_sensor.front_door").attributes[ATTR_DEVICE_CLASS]
        == "window"
    )
    assert (
        hass.states.get("binary_sensor.hall_motion").attributes[ATTR_DEVICE_CLASS]
        == "motion"
    )


@pytest.mark.usefixtures("mock_concord232_client")
async def test_restart_with_unchanged_yaml_of_both_platforms_does_not_reload(
    hass: HomeAssistant,
) -> None:
    """Test unchanged alarm and sensor YAML leave the entry as it is."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        title="Test Alarm",
        data={**USER_INPUT, CONF_PLATFORMS: BOTH_PLATFORMS},
        options={
            CONF_NAME: "Test Alarm",
            CONF_CODE: "1234",
            CONF_MODE: MODE_SILENT,
            **TWO_SENSOR_BLOCKS_OPTIONS,
        },
    )
    await setup_integration(hass, entry)

    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as mock_reload:
        await _async_set_up_yaml_blocks(
            hass, alarm_control_panel, [{CONF_PLATFORM: DOMAIN, **ALARM_YAML}]
        )
        await _async_set_up_yaml_blocks(hass, binary_sensor, TWO_SENSOR_BLOCKS)

    mock_reload.assert_not_called()
    assert entry.title == "Test Alarm"
    assert entry.options == {
        CONF_NAME: "Test Alarm",
        CONF_CODE: "1234",
        CONF_MODE: MODE_SILENT,
        **TWO_SENSOR_BLOCKS_OPTIONS,
    }
    assert hass.states.get("alarm_control_panel.test_alarm") is not None


async def _async_set_up_yaml_blocks_apart(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    blocks: list[tuple[ModuleType, dict[str, Any]]],
) -> None:
    """Set up YAML blocks whose platforms take different times to set up.

    The setup of a platform crosses several suspensions, and the entity
    components of the two platforms are set up at different moments. Time
    passes between the blocks, in total more than the import debounce, but
    never the full debounce without a new block.
    """
    for platform, block in blocks:
        hass.async_create_task(
            platform.async_setup_platform(
                hass, platform.PLATFORM_SCHEMA(block), MagicMock()
            )
        )
        for _ in range(5):
            await asyncio.sleep(0)
        # async_fire_time_changed fires timers that are due within 0.5 s
        freezer.tick(timedelta(seconds=IMPORT_DEBOUNCE - 0.6))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()


ALARM_AND_SENSOR_BLOCKS_APART = [
    (binary_sensor, TWO_SENSOR_BLOCKS[0]),
    (alarm_control_panel, {CONF_PLATFORM: DOMAIN, **ALARM_YAML}),
    (binary_sensor, TWO_SENSOR_BLOCKS[1]),
]
ALARM_AND_SENSOR_BLOCKS_OPTIONS = {
    CONF_NAME: "Test Alarm",
    CONF_CODE: "1234",
    CONF_MODE: MODE_SILENT,
    **TWO_SENSOR_BLOCKS_OPTIONS,
}


@pytest.mark.usefixtures("mock_concord232_client")
async def test_first_import_of_blocks_arriving_apart_creates_entry_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_concord232_client_class: MagicMock,
) -> None:
    """Test blocks that arrive with time between them import together."""
    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as mock_reload:
        await _async_set_up_yaml_blocks_apart(
            hass, freezer, ALARM_AND_SENSOR_BLOCKS_APART
        )
        # The wait started again with every block
        assert not hass.config_entries.async_entries(DOMAIN)
        mock_concord232_client_class.assert_not_called()

        freezer.tick(timedelta(seconds=IMPORT_DEBOUNCE))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].title == "Test Alarm"
    assert entries[0].data == {**USER_INPUT, CONF_PLATFORMS: BOTH_PLATFORMS}
    assert entries[0].options == ALARM_AND_SENSOR_BLOCKS_OPTIONS
    mock_reload.assert_not_called()
    # One client to validate the import and one for the entry
    assert mock_concord232_client_class.call_count == 2


@pytest.mark.usefixtures("mock_concord232_client")
@pytest.mark.parametrize(
    ("stored_options", "reloads"),
    [
        pytest.param(ALARM_AND_SENSOR_BLOCKS_OPTIONS, 0, id="unchanged_yaml"),
        pytest.param(
            {
                **ALARM_AND_SENSOR_BLOCKS_OPTIONS,
                CONF_EXCLUDE_ZONES: [1],
                CONF_ZONE_TYPES: {"2": "occupancy"},
            },
            1,
            id="changed_yaml",
        ),
    ],
)
async def test_restart_with_blocks_arriving_apart_reloads_at_most_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    stored_options: dict[str, Any],
    reloads: int,
) -> None:
    """Test blocks that arrive apart are merged into the entry in one go."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        title="Test Alarm",
        data={**USER_INPUT, CONF_PLATFORMS: BOTH_PLATFORMS},
        options=stored_options,
    )
    await setup_integration(hass, entry)

    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as mock_reload:
        await _async_set_up_yaml_blocks_apart(
            hass, freezer, ALARM_AND_SENSOR_BLOCKS_APART
        )
        assert entry.options == stored_options
        mock_reload.assert_not_called()

        freezer.tick(timedelta(seconds=IMPORT_DEBOUNCE))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert mock_reload.call_count == reloads
    assert entry.options == ALARM_AND_SENSOR_BLOCKS_OPTIONS
    assert (
        hass.states.get("binary_sensor.front_door").attributes[ATTR_DEVICE_CLASS]
        == "window"
    )
    assert hass.states.get("alarm_control_panel.test_alarm") is not None


async def test_blocks_arriving_during_a_slow_import_are_merged_once(
    hass: HomeAssistant, mock_concord232_client: MagicMock
) -> None:
    """Test blocks queued behind a running import flow share the next flow."""
    release = threading.Event()

    def _answer_late() -> list[dict[str, str]]:
        release.wait(10)
        return [{"arming_level": "Off"}]

    mock_concord232_client.list_partitions.side_effect = _answer_late

    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as mock_reload:
        try:
            async_import_yaml(hass, binary_sensor.PLATFORM_SCHEMA(TWO_SENSOR_BLOCKS[0]))
            _async_pass_import_debounce(hass)
            async with asyncio.timeout(5):
                while not mock_concord232_client.list_partitions.called:
                    await asyncio.sleep(0.01)

            # Each of these blocks passes the debounce while the first import
            # flow still waits for the server
            for block in (
                alarm_control_panel.PLATFORM_SCHEMA(
                    {CONF_PLATFORM: DOMAIN, **ALARM_YAML}
                ),
                binary_sensor.PLATFORM_SCHEMA(TWO_SENSOR_BLOCKS[1]),
            ):
                async_import_yaml(hass, block)
                _async_pass_import_debounce(hass)
                await asyncio.sleep(0)
            assert not hass.config_entries.async_entries(DOMAIN)
        finally:
            release.set()
        await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].data == {**USER_INPUT, CONF_PLATFORMS: BOTH_PLATFORMS}
    assert entries[0].options == ALARM_AND_SENSOR_BLOCKS_OPTIONS
    # The first flow created the entry, the second merged both later blocks
    mock_reload.assert_called_once_with(entries[0].entry_id)


@pytest.mark.usefixtures("mock_concord232_client")
async def test_stopping_home_assistant_drops_the_pending_import(
    hass: HomeAssistant,
) -> None:
    """Test blocks that still wait for the debounce are not imported on stop."""
    async_import_yaml(hass, USER_INPUT)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    await finish_yaml_import(hass)
    assert not hass.config_entries.async_entries(DOMAIN)


@pytest.mark.usefixtures("mock_concord232_client")
@pytest.mark.parametrize(
    ("alarm_keys", "sensor_keys", "expected_keys", "log"),
    [
        pytest.param(
            {CONF_SCAN_INTERVAL: 30},
            {CONF_ENTITY_NAMESPACE: "house", CONF_SCAN_INTERVAL: 60},
            "`entity_namespace`, `scan_interval`",
            "sets entity_namespace and scan_interval, which no longer applies",
            id="both_keys_across_platforms",
        ),
        pytest.param(
            {},
            {CONF_SCAN_INTERVAL: 60},
            "`scan_interval`",
            "sets scan_interval, which no longer applies",
            id="scan_interval_of_one_block",
        ),
        pytest.param(
            {CONF_ENTITY_NAMESPACE: "house"},
            {},
            "`entity_namespace`",
            "sets entity_namespace, which no longer applies",
            id="entity_namespace_of_one_block",
        ),
    ],
)
async def test_yaml_namespace_and_scan_interval_raise_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    caplog: pytest.LogCaptureFixture,
    alarm_keys: dict[str, Any],
    sensor_keys: dict[str, Any],
    expected_keys: str,
    log: str,
) -> None:
    """Test YAML options that no longer apply are reported once per server."""
    assert await async_setup_component(
        hass,
        ALARM_DOMAIN,
        {ALARM_DOMAIN: {CONF_PLATFORM: DOMAIN, **ALARM_YAML, **alarm_keys}},
    )
    assert await async_setup_component(
        hass,
        BINARY_SENSOR_DOMAIN,
        {
            BINARY_SENSOR_DOMAIN: [
                {CONF_PLATFORM: DOMAIN, CONF_HOST: "localhost", **sensor_keys},
                {CONF_PLATFORM: DOMAIN, CONF_HOST: "other.local"},
            ]
        },
    )
    await finish_yaml_import(hass)

    issue = issue_registry.async_get_issue(
        DOMAIN, "yaml_options_not_applied_localhost_5007"
    )
    assert issue is not None
    assert issue.translation_key == "yaml_options_not_applied"
    assert issue.translation_placeholders == {
        "host": "localhost",
        "port": "5007",
        "keys": expected_keys,
    }
    assert log in caplog.text
    # The server whose YAML does not set these options has no issue
    assert not issue_registry.async_get_issue(
        DOMAIN, "yaml_options_not_applied_other.local_5007"
    )
    assert "other.local:5007 sets" not in caplog.text

    # The import itself is not affected, the entities are not namespaced
    assert len(hass.config_entries.async_entries(DOMAIN)) == 2
    assert hass.states.get("alarm_control_panel.test_alarm") is not None
    assert hass.states.get("binary_sensor.front_door") is not None


@pytest.mark.usefixtures("mock_concord232_client")
async def test_two_yaml_alarms_set_up_together_import_the_first(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test two alarm panels for one server in the same YAML import one."""
    assert await async_setup_component(
        hass,
        ALARM_DOMAIN,
        {
            ALARM_DOMAIN: [
                {CONF_PLATFORM: DOMAIN, **ALARM_YAML},
                {CONF_PLATFORM: DOMAIN, **ALARM_YAML, CONF_NAME: "Second Alarm"},
            ]
        },
    )
    await finish_yaml_import(hass)

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].options[CONF_NAME] == "Test Alarm"
    assert hass.states.async_entity_ids(ALARM_DOMAIN) == [
        "alarm_control_panel.test_alarm"
    ]
    assert issue_registry.async_get_issue(
        DOMAIN, "yaml_alarm_panel_not_imported_localhost_5007_Second Alarm"
    )


@pytest.mark.usefixtures("mock_concord232_client")
@pytest.mark.parametrize(
    ("yaml_mode", "expected"),
    [
        ("silent", MODE_SILENT),
        ("Silent", MODE_AUDIBLE),
        (" silent ", MODE_AUDIBLE),
        ("audible", MODE_AUDIBLE),
        ("loud", MODE_AUDIBLE),
        ("", MODE_AUDIBLE),
    ],
)
async def test_import_normalizes_mode(
    hass: HomeAssistant, yaml_mode: str, expected: str
) -> None:
    """Test the free-text YAML mode keeps arming the way it did in YAML.

    Only an exact "silent" armed silently.
    """
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={**ALARM_YAML, CONF_MODE: yaml_mode},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"][CONF_MODE] == expected


@pytest.mark.usefixtures("mock_concord232_client")
async def test_options_flow_preserves_panel_name(hass: HomeAssistant) -> None:
    """Test saving code and mode keeps the imported panel name and entity."""
    await import_yaml(hass, ALARM_YAML)
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]

    result = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_CODE: "4321", CONF_MODE: MODE_AUDIBLE}
    )
    await hass.async_block_till_done()

    assert entry.options == {
        CONF_NAME: "Test Alarm",
        CONF_CODE: "4321",
        CONF_MODE: MODE_AUDIBLE,
    }
    assert hass.states.get("alarm_control_panel.test_alarm") is not None
