"""Tests for the Concord232 alarm control panel platform."""

import datetime as dt
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
import requests

from homeassistant.components.alarm_control_panel import (
    DOMAIN as ALARM_DOMAIN,
    AlarmControlPanelEntityStateAttribute,
    AlarmControlPanelService,
    AlarmControlPanelServiceArgument,
    AlarmControlPanelState,
)
from homeassistant.components.concord232.alarm_control_panel import SCAN_INTERVAL
from homeassistant.components.concord232.const import MODE_SILENT
from homeassistant.const import (
    CONF_CODE,
    CONF_MODE,
    CONF_NAME,
    STATE_UNKNOWN,
    TargetKey,
)
from homeassistant.core import HomeAssistant

from .conftest import setup_integration

ENTITY_ID = "alarm_control_panel.localhost"


@pytest.mark.parametrize(
    ("arming_level", "expected"),
    [
        ("Off", AlarmControlPanelState.DISARMED),
        ("Stay/Home", AlarmControlPanelState.ARMED_HOME),
        ("Away", AlarmControlPanelState.ARMED_AWAY),
    ],
)
async def test_alarm_state(
    hass: HomeAssistant,
    mock_concord232_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    arming_level: str,
    expected: AlarmControlPanelState,
) -> None:
    """Test the panel state maps from the partition arming level."""
    mock_concord232_client.list_partitions.return_value = [
        {"arming_level": arming_level}
    ]
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == expected


async def test_state_updates_on_poll(
    hass: HomeAssistant,
    mock_concord232_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the panel state follows the polled partition state."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(ENTITY_ID).state == AlarmControlPanelState.DISARMED

    mock_concord232_client.list_partitions.return_value = [{"arming_level": "Away"}]
    freezer.tick(SCAN_INTERVAL + dt.timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(ENTITY_ID).state == AlarmControlPanelState.ARMED_AWAY


async def test_connection_error_keeps_last_state(
    hass: HomeAssistant,
    mock_concord232_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the panel keeps its last state when the server stops answering."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(ENTITY_ID).state == AlarmControlPanelState.DISARMED

    mock_concord232_client.list_partitions.side_effect = (
        requests.exceptions.ConnectionError("boom")
    )
    freezer.tick(SCAN_INTERVAL + dt.timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(ENTITY_ID).state == AlarmControlPanelState.DISARMED
    assert "Unable to connect to" in caplog.text


@pytest.mark.parametrize(
    ("service", "expected_args"),
    [
        (AlarmControlPanelService.ARM_HOME, ("stay",)),
        (AlarmControlPanelService.ARM_AWAY, ("away",)),
    ],
)
async def test_arm_services(
    hass: HomeAssistant,
    mock_concord232_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    service: str,
    expected_args: tuple[str, ...],
) -> None:
    """Test arming without a configured code."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        ALARM_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_concord232_client.arm.assert_called_once_with(*expected_args)


async def test_arm_home_silent_mode(
    hass: HomeAssistant,
    mock_concord232_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the silent option is passed through when arming home."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, options={CONF_MODE: MODE_SILENT}
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        ALARM_DOMAIN,
        AlarmControlPanelService.ARM_HOME,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_concord232_client.arm.assert_called_once_with("stay", "silent")


async def test_disarm(
    hass: HomeAssistant,
    mock_concord232_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test disarming passes the code to the client."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        ALARM_DOMAIN,
        AlarmControlPanelService.DISARM,
        {TargetKey.ENTITY_ID: ENTITY_ID, AlarmControlPanelServiceArgument.CODE: "1234"},
        blocking=True,
    )
    mock_concord232_client.disarm.assert_called_once_with("1234")


@pytest.mark.parametrize(
    ("service", "client_method"),
    [
        (AlarmControlPanelService.ARM_HOME, "arm"),
        (AlarmControlPanelService.ARM_AWAY, "arm"),
        (AlarmControlPanelService.DISARM, "disarm"),
    ],
)
@pytest.mark.parametrize(
    ("code", "command_sent"),
    [
        ("1234", True),
        ("9999", False),
    ],
)
async def test_code_validation(
    hass: HomeAssistant,
    mock_concord232_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    service: str,
    client_method: str,
    code: str,
    command_sent: bool,
) -> None:
    """Test a configured code gates every command."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, options={CONF_CODE: "1234"}
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        ALARM_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: ENTITY_ID, AlarmControlPanelServiceArgument.CODE: code},
        blocking=True,
    )
    assert getattr(mock_concord232_client, client_method).called is command_sent


async def test_no_partitions_reports_unknown(
    hass: HomeAssistant,
    mock_concord232_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the panel state is unknown when the server reports no partitions."""
    mock_concord232_client.list_partitions.return_value = []
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNKNOWN


@pytest.mark.usefixtures("mock_concord232_client")
@pytest.mark.parametrize(
    ("options", "code_arm_required"),
    [
        ({}, False),
        ({CONF_CODE: ""}, False),
        ({CONF_CODE: "1234"}, True),
    ],
)
async def test_code_arm_required_follows_options(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    options: dict[str, str],
    code_arm_required: bool,
) -> None:
    """Test the panel asks for a code to arm only when one is configured."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, options=options)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert (
        state.attributes[AlarmControlPanelEntityStateAttribute.CODE_ARM_REQUIRED]
        is code_arm_required
    )


@pytest.mark.usefixtures("mock_concord232_client")
@pytest.mark.parametrize(
    ("options", "entity_id"),
    [
        ({}, ENTITY_ID),
        ({CONF_NAME: "Test Alarm"}, "alarm_control_panel.test_alarm"),
    ],
)
async def test_renaming_entry_keeps_entity_id(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    options: dict[str, str],
    entity_id: str,
) -> None:
    """Test the panel is not named after the entry title, which can change."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, options=options)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id) is not None

    # Renaming the entry in the UI reloads it
    hass.config_entries.async_update_entry(mock_config_entry, title="Renamed")
    await hass.async_block_till_done()

    assert mock_config_entry.title == "Renamed"
    assert hass.states.async_entity_ids(ALARM_DOMAIN) == [entity_id]
