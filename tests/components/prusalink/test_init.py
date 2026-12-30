"""Test setting up and unloading PrusaLink."""

from datetime import timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from httpx2 import ConnectError, ReadError
from pyprusalink.types import InvalidAuth, PrusaLinkError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.prusalink import DOMAIN
from homeassistant.components.prusalink.config_flow import PrusaLinkConfigFlow
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry, ConfigEntryState
from homeassistant.const import (
    CONF_API_KEY,
    CONF_HOST,
    CONF_PASSWORD,
    CONF_USERNAME,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    issue_registry as ir,
)
from homeassistant.util.dt import utcnow

pytestmark = pytest.mark.usefixtures("mock_api")


async def test_device_info(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    area_registry: ar.AreaRegistry,
) -> None:
    """Test device info is populated with serial and firmware."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_config_entry.entry_id), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.serial_number == "serial-1337"
    assert device.sw_version == "6.1.2+11023"

    # `location` from /api/v1/info is set as suggested_area; the device gets
    # placed in that area (created on the fly when not pre-existing).
    assert device.area_id is not None
    area = area_registry.async_get_area(device.area_id)
    assert area is not None
    assert area.name == "Workshop"


async def test_unloading(
    hass: HomeAssistant,
    mock_config_entry: ConfigEntry,
) -> None:
    """Test unloading prusalink."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    assert hass.states.async_entity_ids_count() > 0

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED

    for state in hass.states.async_all():
        assert state.state == "unavailable"


@pytest.mark.parametrize(
    "exception",
    [
        PrusaLinkError,
        ConnectError("All connection attempts failed"),
        ReadError("Read failed"),
    ],
)
async def test_failed_update(
    hass: HomeAssistant,
    mock_config_entry: ConfigEntry,
    exception: Exception | type[Exception],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test failed update marks prusalink unavailable."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    with (
        patch(
            "homeassistant.components.prusalink.PrusaLink.get_version",
            side_effect=exception,
        ),
        patch(
            "homeassistant.components.prusalink.PrusaLink.get_status",
            side_effect=exception,
        ),
        patch(
            "homeassistant.components.prusalink.PrusaLink.get_legacy_printer",
            side_effect=exception,
        ),
        patch(
            "homeassistant.components.prusalink.PrusaLink.get_job",
            side_effect=exception,
        ),
    ):
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=30), fire_all=True)
        await hass.async_block_till_done()

    for state in hass.states.async_all():
        assert state.state == "unavailable"
    assert "Unexpected error fetching" not in caplog.text


async def test_reauth_after_auth_failure_while_polling(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_status_idle: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test polling resumes after reauth when the printer rejects the login."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)

    with (
        patch(
            "homeassistant.components.prusalink.PrusaLink.get_status",
            side_effect=InvalidAuth,
        ),
        patch(
            "homeassistant.components.prusalink.PrusaLink.get_job",
            side_effect=InvalidAuth,
        ),
    ):
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id
    state = hass.states.get("sensor.workshop_mock_title")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    result = await hass.config_entries.flow.async_configure(
        flows[0]["flow_id"],
        {CONF_USERNAME: "new-user", CONF_PASSWORD: "new-password"},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    state = hass.states.get("sensor.workshop_mock_title")
    assert state is not None
    assert state.state == "idle"

    mock_get_status_idle["printer"]["state"] = "FINISHED"
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.workshop_mock_title")
    assert state is not None
    assert state.state == "finished"


async def test_migration_from_1_1_to_1_2(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test migrating from version 1 to 2."""
    data = {
        CONF_HOST: "http://prusaxl.local",
        CONF_API_KEY: "api-key",
    }
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=data,
        version=1,
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    config_entries = hass.config_entries.async_entries(DOMAIN)

    # Ensure that we have username, password after migration
    assert len(config_entries) == 1
    assert config_entries[0].data == {
        **data,
        CONF_USERNAME: "maker",
        CONF_PASSWORD: "api-key",
    }
    # Make sure that we don't have any issues
    assert len(issue_registry.issues) == 0


async def test_migration_from_1_1_to_1_2_outdated_firmware(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test migrating from version 1.1 to 1.2."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "http://prusaxl.local",
            CONF_API_KEY: "api-key",
        },
        version=1,
    )
    entry.add_to_hass(hass)

    with patch(
        "pyprusalink.PrusaLink.get_info",
        side_effect=InvalidAuth,  # Simulate firmware update required
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.minor_version == 1
    issue_id = f"firmware_5_1_required_{entry.entry_id}"
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.config_entry_id == entry.entry_id
    assert issue.translation_key == "firmware_5_1_required"

    # Reloading the integration with a working API (e.g. User updated firmware)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    # Integration should be running now, the issue should be gone
    assert entry.state is ConfigEntryState.LOADED
    assert entry.minor_version == 2
    assert (DOMAIN, issue_id) not in issue_registry.issues


async def test_outdated_firmware_issue_per_entry(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test each entry gets its own firmware issue, removed with the entry."""
    entries = [
        MockConfigEntry(
            domain=DOMAIN,
            title=f"Printer {host}",
            data={CONF_HOST: f"http://{host}.local", CONF_API_KEY: "api-key"},
            version=1,
        )
        for host in ("prusaxl", "prusamk4")
    ]
    for entry in entries:
        entry.add_to_hass(hass)

    with patch("pyprusalink.PrusaLink.get_info", side_effect=InvalidAuth):
        await hass.config_entries.async_setup(entries[0].entry_id)
        await hass.async_block_till_done()

    for entry in entries:
        issue = issue_registry.async_get_issue(
            DOMAIN, f"firmware_5_1_required_{entry.entry_id}"
        )
        assert issue is not None
        assert issue.config_entry_id == entry.entry_id
        assert issue.translation_placeholders is not None
        assert issue.translation_placeholders["entry_title"] == entry.title

    await hass.config_entries.async_remove(entries[0].entry_id)
    await hass.async_block_till_done()

    assert (
        DOMAIN,
        f"firmware_5_1_required_{entries[0].entry_id}",
    ) not in issue_registry.issues
    assert (
        DOMAIN,
        f"firmware_5_1_required_{entries[1].entry_id}",
    ) in issue_registry.issues


async def test_migration_fails_on_future_version(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test migrating fails on a version higher than the current one."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        version=PrusaLinkConfigFlow.VERSION + 1,
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.MIGRATION_ERROR
