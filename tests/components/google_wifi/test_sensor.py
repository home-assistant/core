"""The tests for the Google Wifi sensor platform."""

from datetime import timedelta
import logging
from typing import Any
from unittest.mock import patch

import aiohttp
from googlewifiapi.exception import GoogleWifiException, GoogleWifiResponseError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.automation import DOMAIN as AUTOMATION_DOMAIN
from homeassistant.components.google_wifi import const
from homeassistant.components.script import DOMAIN as SCRIPT_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_FRIENDLY_NAME,
    CONF_HOST,
    EVENT_HOMEASSISTANT_STARTED,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, CoreState, HomeAssistant
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .const import (
    DEFAULT_RESPONSE,
    LEAF_RESPONSE,
    RESOURCE_URL,
    SPEAKER_RESPONSE,
    UPDATED_RESPONSE,
)

SENSOR_COUNT = 4
ENTITY_COUNT = 5


async def setup_sensor_platform(
    hass: HomeAssistant,
    *,
    name: str | None = None,
    monitored_conditions: list[str] | None = None,
) -> None:
    """Set up the Google Wifi sensor platform with mocked data."""
    sensor_config: dict[str, Any] = {"platform": "google_wifi"}
    if name is not None:
        sensor_config["name"] = name
    if monitored_conditions is not None:
        sensor_config["monitored_conditions"] = monitored_conditions

    assert await async_setup_component(hass, "sensor", {"sensor": sensor_config})
    await hass.async_block_till_done()


async def fire_polling_update(hass: HomeAssistant, seconds: int) -> None:
    """Advance time far enough to trigger the coordinator update."""
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_default_status_response")
async def test_setup_minimum(hass: HomeAssistant) -> None:
    """Test setup with the minimum configuration."""
    await setup_sensor_platform(hass)

    state = hass.states.get("sensor.google_wifi_uptime")
    assert state is not None
    assert state.state == "1.0"
    assert len(hass.states.async_all(Platform.SENSOR)) == SENSOR_COUNT
    assert {
        entity.entity_id: entity.name
        for entity in hass.states.async_all(Platform.SENSOR)
    } == {
        "sensor.google_wifi_last_restart": "Google Wifi Last restart",
        "sensor.google_wifi_local_ip": "Google Wifi Local IP",
        "sensor.google_wifi_status": "Google Wifi Status",
        "sensor.google_wifi_uptime": "Google Wifi Uptime",
    }


@pytest.mark.freeze_time("2026-01-02 00:00:00+00:00")
@pytest.mark.usefixtures("mock_default_status_response")
async def test_all_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the sensors created for a config entry are linked to its device."""
    mock_config_entry.add_to_hass(hass)

    with patch("homeassistant.components.google_wifi._PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)

    device = device_registry.async_get_device_by_identifier(
        (const.DOMAIN, mock_config_entry.entry_id),
        mock_config_entry.entry_id,
    )
    assert device == snapshot(name="device")


async def test_invalid_host_on_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a host the HTTP client rejects fails setup without retrying."""
    aioclient_mock.get(RESOURCE_URL, exc=aiohttp.InvalidURL(RESOURCE_URL))
    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.error_reason_translation_domain == const.DOMAIN
    assert mock_config_entry.error_reason_translation_key == "invalid_host"
    assert mock_config_entry.error_reason_translation_placeholders == {
        "host": "192.168.86.1"
    }


async def test_config_entries_keep_separate_unique_ids(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test each config entry gets its own entity ids and device."""
    second_host = "192.168.86.2"
    aioclient_mock.get(RESOURCE_URL, json=DEFAULT_RESPONSE)
    aioclient_mock.get(f"http://{second_host}/api/v1/status", json=DEFAULT_RESPONSE)
    entries = [
        MockConfigEntry(
            domain=const.DOMAIN,
            title="Google Wifi",
            data={CONF_HOST: host},
        )
        for host in ("192.168.86.1", second_host)
    ]

    for entry in entries:
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    entity_entries = [
        er.async_entries_for_config_entry(entity_registry, entry.entry_id)[0]
        for entry in entries
    ]
    assert entity_entries[0].unique_id != entity_entries[1].unique_id
    assert entity_entries[0].device_id is not None
    assert entity_entries[1].device_id is not None
    assert entity_entries[0].device_id != entity_entries[1].device_id


@pytest.mark.usefixtures("mock_default_status_response")
async def test_setup_get(hass: HomeAssistant) -> None:
    """Test setup with full configuration."""
    await setup_sensor_platform(
        hass,
        name="Test Wifi",
    )

    assert hass.states.get("sensor.test_wifi_local_ip") is not None


async def test_unreachable_yaml_import_recovers(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an unreachable YAML import retries, then loads the entities."""
    aioclient_mock.get(
        RESOURCE_URL, exc=aiohttp.ClientConnectionError("connection refused")
    )
    assert await async_setup_component(
        hass,
        "sensor",
        {
            "sensor": {
                "platform": "google_wifi",
            }
        },
    )
    await hass.async_block_till_done()

    entry = hass.config_entries.async_entries(const.DOMAIN)[0]
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert hass.states.get("sensor.google_wifi_uptime") is None

    aioclient_mock.clear_requests()
    aioclient_mock.get(RESOURCE_URL, json=DEFAULT_RESPONSE)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.google_wifi_uptime") is not None
    entity = entity_registry.async_get("sensor.google_wifi_uptime")
    assert entity is not None
    assert entity.unique_id == f"{entry.entry_id}_uptime"
    assert (
        len(er.async_entries_for_config_entry(entity_registry, entry.entry_id))
        == ENTITY_COUNT
    )


@pytest.mark.usefixtures("mock_default_status_response")
async def test_unload_reload_keeps_entity_ids(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test unload clears runtime data and reload restores the same entity ids."""
    await setup_sensor_platform(hass)

    entry = hass.config_entries.async_entries(const.DOMAIN)[0]
    assert entry.state is ConfigEntryState.LOADED
    original_ids = {
        entity.entity_id: entity.unique_id
        for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    }
    assert "sensor.google_wifi_uptime" in original_ids
    assert "update.google_wifi_firmware" in original_ids
    assert len(original_ids) == ENTITY_COUNT

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED
    assert not hasattr(entry, "runtime_data")
    unloaded = hass.states.get("sensor.google_wifi_uptime")
    assert unloaded is not None
    assert unloaded.state == STATE_UNAVAILABLE
    assert unloaded.attributes["restored"] is True
    await fire_polling_update(hass, 31)
    unloaded = hass.states.get("sensor.google_wifi_uptime")
    assert unloaded is not None
    assert unloaded.state == STATE_UNAVAILABLE
    assert unloaded.attributes["restored"] is True

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    restored_ids = {
        entity.entity_id: entity.unique_id
        for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    }
    assert restored_ids == original_ids
    restored = hass.states.get("sensor.google_wifi_uptime")
    assert restored is not None
    assert restored.state == "1.0"
    assert "restored" not in restored.attributes


@pytest.mark.parametrize(
    ("device_response", "expected_status", "expected_local_ip"),
    [
        pytest.param(LEAF_RESPONSE, "Online", "192.168.86.21", id="mesh-point"),
        pytest.param(SPEAKER_RESPONSE, "Offline", STATE_UNKNOWN, id="speaker"),
    ],
    indirect=["device_response"],
)
@pytest.mark.usefixtures("mock_device_response")
async def test_sensor_states_for_limited_device_data(
    hass: HomeAssistant,
    expected_status: str,
    expected_local_ip: str,
) -> None:
    """Test sensor states with leaf and speaker responses."""
    await setup_sensor_platform(hass, name="Test Wifi")

    status = hass.states.get("sensor.test_wifi_status")
    local_ip = hass.states.get("sensor.test_wifi_local_ip")
    assert status is not None
    assert status.state == expected_status
    assert local_ip is not None
    assert local_ip.state == expected_local_ip


@pytest.mark.usefixtures("mock_default_status_response")
async def test_monitored_conditions_are_ignored(hass: HomeAssistant) -> None:
    """Test a legacy monitored_conditions list still creates every sensor."""
    await setup_sensor_platform(
        hass,
        name="Test Wifi",
        monitored_conditions=[const.ATTR_UPTIME],
    )

    assert len(hass.states.async_all("sensor")) == SENSOR_COUNT


async def test_local_ip_sensor_is_created_when_router_is_offline(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test the local IP sensor appears after connectivity returns."""
    aioclient_mock.get(RESOURCE_URL, json=UPDATED_RESPONSE)
    await setup_sensor_platform(hass)

    local_ip = hass.states.get("sensor.google_wifi_local_ip")
    assert local_ip is not None
    assert local_ip.state == STATE_UNKNOWN

    aioclient_mock.clear_requests()
    aioclient_mock.get(RESOURCE_URL, json=DEFAULT_RESPONSE)
    await fire_polling_update(hass, 31)

    local_ip = hass.states.get("sensor.google_wifi_local_ip")
    assert local_ip is not None
    assert local_ip.state == "10.0.0.10"


@pytest.mark.usefixtures("mock_default_status_response")
async def test_sensor_updates_after_failure_and_recovery(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test sensors recover after a failed poll and the device firmware stays current."""
    await setup_sensor_platform(
        hass,
        name="Test Wifi",
    )

    entry = hass.config_entries.async_entries(const.DOMAIN)[0]
    device = device_registry.async_get_device_by_identifier(
        (const.DOMAIN, entry.entry_id), entry.entry_id
    )
    assert device is not None
    assert device.sw_version == "softwareVersion"

    aioclient_mock.clear_requests()
    aioclient_mock.get(
        RESOURCE_URL,
        exc=aiohttp.ClientConnectionError("connection refused"),
    )
    await fire_polling_update(hass, 31)
    assert hass.states.get("sensor.test_wifi_uptime").state == STATE_UNAVAILABLE
    assert hass.states.get("sensor.test_wifi_status").state == STATE_UNAVAILABLE
    device = device_registry.async_get(device.id)
    assert device is not None
    assert device.sw_version == "softwareVersion"

    aioclient_mock.clear_requests()
    aioclient_mock.get(RESOURCE_URL, json=UPDATED_RESPONSE)
    await fire_polling_update(hass, 62)

    device = device_registry.async_get(device.id)
    assert device is not None
    assert device.sw_version == "newVersion"
    assert hass.states.get("sensor.test_wifi_uptime").state == "2.0"
    assert hass.states.get("sensor.test_wifi_local_ip").state == STATE_UNKNOWN
    assert hass.states.get("sensor.test_wifi_status").state == "Offline"


@pytest.mark.parametrize(
    ("mock_kwargs", "expected_level", "expected_log", "unexpected_log"),
    [
        pytest.param(
            {"exc": aiohttp.ClientConnectionError("connection refused")},
            logging.INFO,
            "google_wifi is unavailable",
            "Error fetching google_wifi data",
            id="connection_error",
        ),
        pytest.param(
            {"exc": TimeoutError()},
            logging.INFO,
            "google_wifi is unavailable",
            "Error fetching google_wifi data",
            id="timeout",
        ),
        pytest.param(
            {"status": 503},
            logging.ERROR,
            "Error fetching google_wifi data",
            "google_wifi is unavailable",
            id="http_error",
        ),
    ],
)
@pytest.mark.usefixtures("mock_default_status_response")
async def test_outage_and_recovery_logged_once(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
    mock_kwargs: dict[str, Any],
    expected_level: int,
    expected_log: str,
    unexpected_log: str,
) -> None:
    """Test outages and recovery are each logged once at the expected level."""
    caplog.set_level(logging.INFO)
    await setup_sensor_platform(hass)

    aioclient_mock.clear_requests()
    aioclient_mock.get(RESOURCE_URL, **mock_kwargs)
    caplog.clear()

    await fire_polling_update(hass, 31)
    await fire_polling_update(hass, 62)

    assert hass.states.get("sensor.google_wifi_status").state == STATE_UNAVAILABLE
    failure_records = [
        record for record in caplog.records if expected_log in record.getMessage()
    ]
    assert [record.levelno for record in failure_records] == [expected_level]
    assert unexpected_log not in caplog.text

    aioclient_mock.clear_requests()
    aioclient_mock.get(RESOURCE_URL, json=DEFAULT_RESPONSE)
    await fire_polling_update(hass, 93)

    assert hass.states.get("sensor.google_wifi_status").state == "Online"
    recovery_records = [
        record
        for record in caplog.records
        if "Fetching google_wifi data recovered" in record.getMessage()
    ]
    assert [record.levelno for record in recovery_records] == [logging.INFO]


@pytest.mark.parametrize(
    ("mock_kwargs", "expected_key", "expected_placeholders", "expected_log"),
    [
        pytest.param(
            {"exc": TimeoutError()},
            "timeout",
            {"host": const.DEFAULT_HOST},
            "did not respond in time",
            id="timeout",
        ),
        pytest.param(
            {"exc": aiohttp.ClientConnectionError("connection refused")},
            "unreachable",
            {"host": const.DEFAULT_HOST},
            "Could not connect to the Google Wifi router",
            id="unreachable",
        ),
        pytest.param(
            {"status": 503},
            "http_error",
            {"host": const.DEFAULT_HOST, "status": "503"},
            "HTTP 503",
            id="http_error",
        ),
        pytest.param(
            {"text": "not-json"},
            "invalid_response",
            {"host": const.DEFAULT_HOST},
            "could not be read",
            id="invalid_response",
        ),
        pytest.param(
            {"json": {"setupState": "bad"}},
            "invalid_response",
            {"host": const.DEFAULT_HOST},
            "could not be read",
            id="validation",
        ),
    ],
)
@pytest.mark.usefixtures("mock_default_status_response")
async def test_poll_failure_translates_error(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
    mock_kwargs: dict[str, Any],
    expected_key: str,
    expected_placeholders: dict[str, str],
    expected_log: str,
) -> None:
    """Test each coordinator poll failure raises a translated UpdateFailed."""
    caplog.set_level(logging.INFO)
    await setup_sensor_platform(hass)
    entry = hass.config_entries.async_entries(const.DOMAIN)[0]

    aioclient_mock.clear_requests()
    aioclient_mock.get(RESOURCE_URL, **mock_kwargs)
    caplog.clear()

    await fire_polling_update(hass, 31)

    assert hass.states.get("sensor.google_wifi_status").state == STATE_UNAVAILABLE
    last_exception = entry.runtime_data.last_exception
    assert isinstance(last_exception, UpdateFailed)
    assert last_exception.translation_domain == const.DOMAIN
    assert last_exception.translation_key == expected_key
    assert last_exception.translation_placeholders == expected_placeholders
    assert expected_log in caplog.text


@pytest.mark.usefixtures("mock_default_status_response")
async def test_poll_unexpected_error_translates_error(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an unexpected library error raises a translated UpdateFailed."""
    await setup_sensor_platform(hass)
    entry = hass.config_entries.async_entries(const.DOMAIN)[0]
    caplog.clear()

    with patch.object(
        entry.runtime_data.api,
        "async_update",
        side_effect=GoogleWifiException("boom"),
    ):
        await fire_polling_update(hass, 31)

    assert hass.states.get("sensor.google_wifi_status").state == STATE_UNAVAILABLE
    last_exception = entry.runtime_data.last_exception
    assert isinstance(last_exception, UpdateFailed)
    assert last_exception.translation_domain == const.DOMAIN
    assert last_exception.translation_key == "unknown"
    assert last_exception.translation_placeholders == {"host": const.DEFAULT_HOST}
    assert "Something went wrong" in caplog.text


@pytest.mark.usefixtures("mock_default_status_response")
async def test_config_entry_rename_does_not_double_friendly_name(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test polling after renaming the config entry keeps names aligned."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    hass.config_entries.async_update_entry(mock_config_entry, title="Living Room Wifi")
    await fire_polling_update(hass, 31)

    device = device_registry.async_get_device_by_identifier(
        (const.DOMAIN, mock_config_entry.entry_id), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.name == "Google Wifi"
    state = hass.states.get("sensor.google_wifi_uptime")
    assert state is not None
    assert state.attributes[ATTR_FRIENDLY_NAME] == "Google Wifi Uptime"


@pytest.mark.usefixtures("mock_default_status_response")
async def test_device_rename_updates_friendly_name(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test renaming the device updates sensor friendly names."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (const.DOMAIN, mock_config_entry.entry_id), mock_config_entry.entry_id
    )
    assert device is not None

    device_registry.async_update_device(device.id, name_by_user="Living Room Wifi")
    await hass.async_block_till_done()

    state = hass.states.get("sensor.google_wifi_uptime")
    assert state is not None
    assert state.attributes[ATTR_FRIENDLY_NAME] == "Living Room Wifi Uptime"


@pytest.mark.usefixtures("mock_default_status_response")
async def test_yaml_import_already_configured_creates_deprecation_issue(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test an existing config entry does not hide the YAML deprecation issue."""
    mock_config_entry.add_to_hass(hass)
    await setup_sensor_platform(hass)

    assert (
        issue_registry.async_get_issue(
            HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{const.DOMAIN}"
        )
        is not None
    )


@pytest.mark.parametrize(
    ("host", "side_effect", "reason"),
    [
        pytest.param("not a host", None, "invalid_host", id="invalid_host"),
        pytest.param(
            "192.168.86.1",
            GoogleWifiResponseError(),
            "invalid_response",
            id="invalid_response",
        ),
        pytest.param(
            "192.168.86.1",
            GoogleWifiException(
                "Something went wrong while reading the router status."
            ),
            "unknown",
            id="unknown",
        ),
    ],
)
async def test_yaml_import_failure_creates_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    host: str,
    side_effect: Exception | None,
    reason: str,
) -> None:
    """Test a failed YAML import creates a repair instead of failing silently."""
    with patch(
        "homeassistant.components.google_wifi.config_flow.GoogleWifiAPI.async_update",
        side_effect=side_effect,
    ):
        assert await async_setup_component(
            hass,
            "sensor",
            {"sensor": {"platform": "google_wifi", "host": host}},
        )
        await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(
        const.DOMAIN, f"deprecated_yaml_import_issue_{reason}"
    )
    assert issue is not None
    assert issue.translation_key == f"deprecated_yaml_import_issue_{reason}"
    assert (
        issue_registry.async_get_issue(
            HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{const.DOMAIN}"
        )
        is None
    )


async def _setup_with_deprecated_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    sensors: tuple[tuple[str, str], ...],
    disabled_by: er.RegistryEntryDisabler | None = None,
) -> None:
    """Pre-create deprecated version sensor registry entries and set up the entry."""
    mock_config_entry.add_to_hass(hass)
    for key, suggested_object_id in sensors:
        entity_registry.async_get_or_create(
            Platform.SENSOR,
            const.DOMAIN,
            f"{mock_config_entry.entry_id}_{key}",
            config_entry=mock_config_entry,
            suggested_object_id=suggested_object_id,
            disabled_by=disabled_by,
        )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_default_status_response")
async def test_deprecated_version_sensors_not_created(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test deprecated version sensors are not created on a new installation."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    for key in (const.ATTR_CURRENT_VERSION, const.ATTR_NEW_VERSION):
        assert (
            entity_registry.async_get_entity_id(
                Platform.SENSOR, const.DOMAIN, f"{mock_config_entry.entry_id}_{key}"
            )
            is None
        )
    assert not issue_registry.issues


@pytest.mark.parametrize(
    (
        "sensor_key",
        "suggested_object_id",
        "expected_initial_state",
        "expected_updated_state",
    ),
    [
        pytest.param(
            const.ATTR_CURRENT_VERSION,
            "google_wifi_current_version",
            "softwareVersion",
            "newVersion",
            id="current_version_default_id",
        ),
        pytest.param(
            const.ATTR_CURRENT_VERSION,
            "custom_wifi_current_version",
            "softwareVersion",
            "newVersion",
            id="current_version_custom_id",
        ),
        pytest.param(
            const.ATTR_NEW_VERSION,
            "google_wifi_new_version",
            "Latest",
            "1.2.3.4",
            id="new_version_default_id",
        ),
        pytest.param(
            const.ATTR_NEW_VERSION,
            "custom_wifi_new_version",
            "Latest",
            "1.2.3.4",
            id="new_version_custom_id",
        ),
    ],
)
@pytest.mark.usefixtures("mock_default_status_response")
async def test_deprecated_version_sensor_issue(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    sensor_key: str,
    suggested_object_id: str,
    expected_initial_state: str,
    expected_updated_state: str,
) -> None:
    """Test existing enabled version sensors keep working and create an issue."""
    entity_id = f"sensor.{suggested_object_id}"
    issue_id = f"deprecated_{sensor_key}_sensor_{mock_config_entry.entry_id}"
    await _setup_with_deprecated_sensors(
        hass,
        entity_registry,
        mock_config_entry,
        ((sensor_key, suggested_object_id),),
    )

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == expected_initial_state

    issue = issue_registry.async_get_issue(const.DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_key == "deprecated_version_sensor"
    assert issue.translation_placeholders == {"entity_id": entity_id}
    assert issue.breaks_in_ha_version == "2027.7.0"
    assert issue.severity is ir.IssueSeverity.WARNING
    assert not issue.is_fixable

    aioclient_mock.clear_requests()
    aioclient_mock.get(RESOURCE_URL, json=UPDATED_RESPONSE)
    await fire_polling_update(hass, 31)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == expected_updated_state


@pytest.mark.parametrize(
    ("sensor_key", "suggested_object_id"),
    [
        pytest.param(
            const.ATTR_CURRENT_VERSION,
            "google_wifi_current_version",
            id="current_version",
        ),
        pytest.param(
            const.ATTR_NEW_VERSION,
            "google_wifi_new_version",
            id="new_version",
        ),
    ],
)
@pytest.mark.parametrize(
    "disabled_by",
    [
        pytest.param(None, id="enabled"),
        pytest.param(er.RegistryEntryDisabler.USER, id="disabled_by_user"),
        pytest.param(
            er.RegistryEntryDisabler.INTEGRATION, id="disabled_by_integration"
        ),
    ],
)
@pytest.mark.usefixtures("mock_default_status_response")
async def test_deprecated_version_sensor_issue_used(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    sensor_key: str,
    suggested_object_id: str,
    disabled_by: er.RegistryEntryDisabler | None,
) -> None:
    """Test the issue lists automations and scripts using the deprecated sensor."""
    entity_id = f"sensor.{suggested_object_id}"
    issue_id = f"deprecated_{sensor_key}_sensor_{mock_config_entry.entry_id}"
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
                        "condition": "state",
                        "entity_id": entity_id,
                        "state": "softwareVersion",
                    }
                }
            }
        },
    )

    await _setup_with_deprecated_sensors(
        hass,
        entity_registry,
        mock_config_entry,
        ((sensor_key, suggested_object_id),),
        disabled_by=disabled_by,
    )

    assert entity_registry.async_get(entity_id) is not None
    issue = issue_registry.async_get_issue(const.DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_key == "deprecated_version_sensor_used"
    assert issue.translation_placeholders == {
        "entity_id": entity_id,
        "items": "- `automation.test_automation`\n- `script.test_script`",
    }
    assert issue.breaks_in_ha_version == "2027.7.0"
    assert issue.severity is ir.IssueSeverity.WARNING
    assert not issue.is_fixable


@pytest.mark.parametrize(
    ("sensor_key", "suggested_object_id"),
    [
        pytest.param(
            const.ATTR_CURRENT_VERSION,
            "google_wifi_current_version",
            id="current_version",
        ),
        pytest.param(
            const.ATTR_NEW_VERSION,
            "google_wifi_new_version",
            id="new_version",
        ),
    ],
)
@pytest.mark.parametrize(
    "disabled_by",
    [
        pytest.param(er.RegistryEntryDisabler.USER, id="disabled_by_user"),
        pytest.param(
            er.RegistryEntryDisabler.INTEGRATION, id="disabled_by_integration"
        ),
    ],
)
@pytest.mark.usefixtures("mock_default_status_response")
async def test_deprecated_version_sensor_disabled_removed(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    sensor_key: str,
    suggested_object_id: str,
    disabled_by: er.RegistryEntryDisabler,
) -> None:
    """Test an unused disabled version sensor is removed with no issue."""
    entity_id = f"sensor.{suggested_object_id}"
    await _setup_with_deprecated_sensors(
        hass,
        entity_registry,
        mock_config_entry,
        ((sensor_key, suggested_object_id),),
        disabled_by=disabled_by,
    )

    assert entity_registry.async_get(entity_id) is None
    assert not issue_registry.issues


@pytest.mark.parametrize(
    ("disabled_key", "remaining_key"),
    [
        pytest.param(
            const.ATTR_CURRENT_VERSION,
            const.ATTR_NEW_VERSION,
            id="disable_current_version",
        ),
        pytest.param(
            const.ATTR_NEW_VERSION,
            const.ATTR_CURRENT_VERSION,
            id="disable_new_version",
        ),
    ],
)
@pytest.mark.usefixtures("mock_default_status_response")
async def test_deprecated_version_sensor_issue_lifecycle(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    disabled_key: str,
    remaining_key: str,
) -> None:
    """Test issues survive reload and disabling one sensor removes only its issue."""
    disabled_entity_id = f"sensor.google_wifi_{disabled_key}"
    remaining_entity_id = f"sensor.google_wifi_{remaining_key}"
    disabled_issue_id = f"deprecated_{disabled_key}_sensor_{mock_config_entry.entry_id}"
    remaining_issue_id = (
        f"deprecated_{remaining_key}_sensor_{mock_config_entry.entry_id}"
    )

    await _setup_with_deprecated_sensors(
        hass,
        entity_registry,
        mock_config_entry,
        (
            (const.ATTR_CURRENT_VERSION, "google_wifi_current_version"),
            (const.ATTR_NEW_VERSION, "google_wifi_new_version"),
        ),
    )
    assert issue_registry.async_get_issue(const.DOMAIN, disabled_issue_id) is not None
    assert issue_registry.async_get_issue(const.DOMAIN, remaining_issue_id) is not None

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(const.DOMAIN, disabled_issue_id) is not None
    assert issue_registry.async_get_issue(const.DOMAIN, remaining_issue_id) is not None

    entity_registry.async_update_entity(
        disabled_entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()

    assert entity_registry.async_get(disabled_entity_id) is None
    assert issue_registry.async_get_issue(const.DOMAIN, disabled_issue_id) is None
    assert entity_registry.async_get(remaining_entity_id) is not None
    assert issue_registry.async_get_issue(const.DOMAIN, remaining_issue_id) is not None


@pytest.mark.parametrize(
    ("sensor_key", "suggested_object_id"),
    [
        pytest.param(
            const.ATTR_CURRENT_VERSION,
            "google_wifi_current_version",
            id="current_version",
        ),
        pytest.param(
            const.ATTR_NEW_VERSION,
            "google_wifi_new_version",
            id="new_version",
        ),
    ],
)
@pytest.mark.usefixtures("mock_default_status_response")
async def test_deprecated_version_sensor_issue_removed_with_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    sensor_key: str,
    suggested_object_id: str,
) -> None:
    """Test the issue is removed when the version sensor is deleted from the registry."""
    entity_id = f"sensor.{suggested_object_id}"
    issue_id = f"deprecated_{sensor_key}_sensor_{mock_config_entry.entry_id}"
    await _setup_with_deprecated_sensors(
        hass,
        entity_registry,
        mock_config_entry,
        ((sensor_key, suggested_object_id),),
    )
    assert issue_registry.async_get_issue(const.DOMAIN, issue_id) is not None

    entity_registry.async_remove(entity_id)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(const.DOMAIN, issue_id) is None


@pytest.mark.parametrize(
    ("sensor_key", "suggested_object_id"),
    [
        pytest.param(
            const.ATTR_CURRENT_VERSION,
            "google_wifi_current_version",
            id="current_version",
        ),
        pytest.param(
            const.ATTR_NEW_VERSION,
            "google_wifi_new_version",
            id="new_version",
        ),
    ],
)
@pytest.mark.usefixtures("mock_default_status_response")
async def test_deprecated_version_sensor_issue_after_startup(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    sensor_key: str,
    suggested_object_id: str,
) -> None:
    """Test the issue is created once Home Assistant has started."""
    entity_id = f"sensor.{suggested_object_id}"
    issue_id = f"deprecated_{sensor_key}_sensor_{mock_config_entry.entry_id}"
    hass.set_state(CoreState.starting)
    await _setup_with_deprecated_sensors(
        hass,
        entity_registry,
        mock_config_entry,
        ((sensor_key, suggested_object_id),),
    )
    assert hass.states.get(entity_id) is not None
    assert not issue_registry.issues

    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(const.DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_key == "deprecated_version_sensor"
