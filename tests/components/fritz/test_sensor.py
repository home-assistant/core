"""Tests for Fritz!Tools sensor platform."""

from copy import deepcopy
from datetime import UTC, datetime
import logging
from typing import Any
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from fritzconnection.core.exceptions import FritzConnectionException
from fritzconnection.lib.fritzhosts import FritzHosts
from fritzconnection.lib.fritzstatus import FritzStatus
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
    snapshot_platform,
)
from requests.exceptions import ReadTimeout, RequestException
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.fritz.const import (
    CONF_OLD_DISCOVERY,
    DOMAIN,
    SCAN_INTERVAL,
)
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import FritzConnectionMock
from .const import (
    ATTR_NEW_SERIAL_NUMBER,
    MOCK_FB_SERVICES,
    MOCK_HOST_ATTRIBUTES_DATA,
    MOCK_HOST_PHONE,
    MOCK_MESH_DATA,
    MOCK_SERIAL_NUMBER,
    MOCK_USER_DATA,
    MOCK_WLAN_DEVICE_NODE,
)

PHONE_LINK_SENSORS = (
    "sensor.phone_signal_strength",
    "sensor.phone_download_link_rate",
    "sensor.phone_upload_link_rate",
    "sensor.phone_max_download_link_rate",
    "sensor.phone_max_upload_link_rate",
)


def _add_wlan_device(fh_class_mock: type[FritzHosts]) -> dict[str, Any]:
    """Add a WLAN connected device to the mocked hosts and return its node link."""
    mesh_data = deepcopy(MOCK_MESH_DATA)
    wlan_device_node = deepcopy(MOCK_WLAN_DEVICE_NODE)
    mesh_data["nodes"].append(wlan_device_node)
    fh_class_mock.get_mesh_topology.return_value = mesh_data
    fh_class_mock.get_hosts_attributes.return_value = [
        *MOCK_HOST_ATTRIBUTES_DATA,
        MOCK_HOST_PHONE,
    ]
    return wlan_device_node["node_interfaces"][0]["node_links"][0]


@pytest.fixture
def wlan_device_link(fh_class_mock: type[FritzHosts]) -> dict[str, Any]:
    """Fixture that adds a WLAN connected device to the mocked hosts."""
    return _add_wlan_device(fh_class_mock)


async def _async_setup_two_boxes(
    hass: HomeAssistant, fc_class_mock: MagicMock
) -> tuple[MockConfigEntry, MockConfigEntry]:
    """Set up two FRITZ!Box entries that report the same mesh topology."""
    first_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    first_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(first_entry.entry_id)
    await hass.async_block_till_done()

    second_box_services = deepcopy(MOCK_FB_SERVICES)
    second_box_services["DeviceInfo1"]["GetInfo"][ATTR_NEW_SERIAL_NUMBER] = (
        "1CED6F123499"
    )
    fc_class_mock.return_value = FritzConnectionMock(second_box_services)
    second_entry = MockConfigEntry(
        domain=DOMAIN, data={**MOCK_USER_DATA, CONF_HOST: "second_host"}
    )
    second_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(second_entry.entry_id)
    await hass.async_block_till_done()

    return first_entry, second_entry


@pytest.mark.freeze_time(datetime(2024, 9, 1, 20, tzinfo=UTC))
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "wlan_device_link")
async def test_sensor_setup(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test setup of Fritz!Tools sensors."""

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default", "fh_class_mock", "fs_class_mock"
)
@pytest.mark.parametrize(
    (
        "addon_info_updates",
        "addon_info_removals",
        "common_access_type",
        "expected_access_type",
    ),
    [
        pytest.param(
            {"NewX_AVM_DE_WANAccessType": "Fiber"},
            (),
            "X_AVM-DE_Fiber",
            "Fiber",
            id="addon-info-access-type",
        ),
        pytest.param(
            {},
            ("NewX_AVM_DE_WANAccessType",),
            "X_AVM-DE_Fiber",
            "X_AVM-DE_Fiber",
            id="common-link-properties-fallback",
        ),
    ],
)
async def test_wan_access_type_reports_api_value(
    hass: HomeAssistant,
    fc_data: dict[str, dict[str, Any]],
    fc_class_mock: MagicMock,
    addon_info_updates: dict[str, Any],
    addon_info_removals: tuple[str, ...],
    common_access_type: str,
    expected_access_type: str,
) -> None:
    """Test WAN access type is reported as returned by the router."""
    for key in addon_info_removals:
        fc_data["WANCommonIFC1"]["GetAddonInfos"].pop(key)
    fc_data["WANCommonIFC1"]["GetAddonInfos"].update(addon_info_updates)
    fc_data["WANCommonInterfaceConfig1"]["GetCommonLinkProperties"][
        "NewWANAccessType"
    ] = common_access_type
    fc_class_mock().override_services(fc_data)

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert (state := hass.states.get("sensor.mock_title_wan_access_type"))
    assert state.state == expected_access_type


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default", "fh_class_mock", "fs_class_mock"
)
async def test_wan_access_type_falls_back_if_addon_info_fails(
    hass: HomeAssistant,
    fc_data: dict[str, dict[str, Any]],
    fc_class_mock: MagicMock,
) -> None:
    """Test WAN access type falls back when addon info is unavailable."""
    fc_data["WANCommonIFC1"]["GetAddonInfos"] = FritzConnectionException("boom")
    fc_data["WANCommonInterfaceConfig1"]["GetCommonLinkProperties"][
        "NewWANAccessType"
    ] = "X_AVM-DE_Fiber"
    fc_class_mock().override_services(fc_data)

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert (state := hass.states.get("sensor.mock_title_wan_access_type"))
    assert state.state == "X_AVM-DE_Fiber"


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default", "fh_class_mock", "fs_class_mock"
)
async def test_wan_access_type_falls_back_if_addon_info_times_out(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    fc_data: dict[str, dict[str, Any]],
    fc_class_mock: MagicMock,
) -> None:
    """Test WAN access type falls back when addon info times out."""
    fc_data["WANCommonIFC1"]["GetAddonInfos"].pop("NewX_AVM_DE_WANAccessType")
    fc_class_mock().override_services(fc_data)

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    for entity_id in (
        "sensor.mock_title_download_throughput",
        "sensor.mock_title_upload_throughput",
        "sensor.mock_title_gb_received",
        "sensor.mock_title_gb_sent",
    ):
        entity_registry.async_update_entity(
            entity_id, disabled_by=er.RegistryEntryDisabler.USER
        )
    await hass.async_block_till_done()

    fc_data["WANCommonIFC1"]["GetAddonInfos"] = ReadTimeout("boom")
    fc_class_mock().override_services(fc_data)
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.runtime_data.last_update_success
    assert (state := hass.states.get("sensor.mock_title_wan_access_type"))
    assert state.state == "DSL"


@pytest.mark.parametrize(
    "fallback_error",
    [
        pytest.param(FritzConnectionException("boom"), id="connection-error"),
        pytest.param(ReadTimeout("boom"), id="request-timeout"),
    ],
)
@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default", "fh_class_mock", "fs_class_mock"
)
async def test_wan_access_type_unavailable_if_fallback_query_fails(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    fc_data: dict[str, dict[str, Any]],
    fc_class_mock: MagicMock,
    fallback_error: FritzConnectionException | ReadTimeout,
) -> None:
    """Test WAN access type becomes unavailable if the fallback query fails."""
    fc_data["WANCommonIFC1"]["GetAddonInfos"].pop("NewX_AVM_DE_WANAccessType")
    fc_class_mock().override_services(fc_data)

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    for entity_id in (
        "sensor.mock_title_link_download_throughput",
        "sensor.mock_title_link_upload_throughput",
    ):
        entity_registry.async_update_entity(
            entity_id, disabled_by=er.RegistryEntryDisabler.USER
        )
    await hass.async_block_till_done()

    fc_data["WANCommonInterfaceConfig1"]["GetCommonLinkProperties"] = fallback_error
    fc_class_mock().override_services(fc_data)
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.runtime_data.last_update_success
    assert (state := hass.states.get("sensor.mock_title_wan_access_type"))
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default", "fh_class_mock", "fs_class_mock"
)
async def test_wan_access_type_unavailable_logs_once_and_recovers(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    fc_data: dict[str, dict[str, Any]],
    fc_class_mock: MagicMock,
) -> None:
    """Test WAN access availability is logged once and on recovery."""
    caplog.set_level(logging.INFO, logger="homeassistant.components.fritz")
    fc_data["WANCommonIFC1"]["GetAddonInfos"] = FritzConnectionException("boom")
    fc_class_mock().override_services(fc_data)

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    fc_data["WANCommonInterfaceConfig1"]["GetCommonLinkProperties"].pop(
        "NewWANAccessType"
    )
    fc_class_mock().override_services(fc_data)
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.runtime_data.last_update_success
    assert (state := hass.states.get("sensor.mock_title_wan_access_type"))
    assert state.state == STATE_UNAVAILABLE
    assert caplog.text.count("WAN access type is unavailable") == 1

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert caplog.text.count("WAN access type is unavailable") == 1

    fc_data["WANCommonInterfaceConfig1"]["GetCommonLinkProperties"][
        "NewWANAccessType"
    ] = "X_AVM-DE_Fiber"
    fc_class_mock().override_services(fc_data)
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.runtime_data.last_update_success
    assert (state := hass.states.get("sensor.mock_title_wan_access_type"))
    assert state.state == "X_AVM-DE_Fiber"
    assert caplog.text.count("WAN access type is available again") == 1


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "fh_class_mock",
    "fs_class_mock",
)
async def test_wan_access_polling_stops_when_sensor_is_disabled(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    fc_data: dict[str, dict[str, Any]],
    fc_class_mock: MagicMock,
) -> None:
    """Test WAN access is no longer polled after its sensor is disabled."""
    fc_data["WANCommonIFC1"]["GetAddonInfos"].pop("NewX_AVM_DE_WANAccessType")
    fc_class_mock().override_services(fc_data)

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    coordinator = entry.runtime_data
    with patch.object(
        coordinator.connection,
        "call_action",
        wraps=coordinator.connection.call_action,
    ) as call_action:
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert ("WANCommonInterfaceConfig1", "GetCommonLinkProperties") in [
        call.args[:2] for call in call_action.call_args_list
    ]

    entity_registry.async_update_entity(
        "sensor.mock_title_wan_access_type",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    await hass.async_block_till_done()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = entry.runtime_data
    with patch.object(
        coordinator.connection,
        "call_action",
        wraps=coordinator.connection.call_action,
    ) as call_action:
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert ("WANCommonInterfaceConfig1", "GetCommonLinkProperties") not in [
        call.args[:2] for call in call_action.call_args_list
    ]


async def test_sensor_update_fail(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test failed update of Fritz!Tools sensors."""

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    fc_class_mock().call_action_side_effect(FritzConnectionException("Boom"))

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert "Error while updating the data: Boom" in caplog.text

    sensors = hass.states.async_all(SENSOR_DOMAIN)
    for sensor in sensors:
        assert sensor.state == STATE_UNAVAILABLE


@pytest.mark.freeze_time("2026-02-14T09:30:00+00:00")
async def test_sensor_uptime_spike(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test handling of uptime spikes in Fritz!Tools sensors."""

    entity_id = "sensor.mock_title_uptime"

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == "2026-01-16T06:00:21+00:00"

    # Simulate uptime spike by setting uptime to a value that shifts
    # the resulting timestamp only by 1 second.
    base_uptime = MOCK_FB_SERVICES["DeviceInfo1"]["GetInfo"]["NewUpTime"]
    update_uptime = {
        "DeviceInfo1": {
            "GetInfo": {
                "NewUpTime": base_uptime + SCAN_INTERVAL + 1,
            },
        },
    }
    fc_class_mock().override_services({**MOCK_FB_SERVICES, **update_uptime})

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (new_state := hass.states.get(entity_id))
    assert new_state.state == "2026-01-16T06:00:21+00:00"


@pytest.mark.freeze_time(datetime(2024, 9, 1, 20, tzinfo=UTC))
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("side_effect", "return_values"),
    [
        (RequestException("boom"), None),
        (None, [0, 0, 0]),
        (None, []),
        (FritzConnectionException("boom"), None),
    ],
)
async def test_sensor_cpu_temp_not_supported(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    side_effect,
    return_values,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test setup of Fritz!Tools sensors."""

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with (
        patch("homeassistant.components.fritz.PLATFORMS", [Platform.SENSOR]),
        patch(
            "homeassistant.components.fritz.coordinator.FritzStatus", fs_class_mock
        ) as mock_status,
    ):
        mock_status.get_cpu_temperatures.side_effect = side_effect
        mock_status.get_cpu_temperatures.return_value = return_values
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)
        assert not entity_registry.async_is_registered(
            "sensor.mock_title_cpu_temperature"
        )


@pytest.mark.freeze_time(datetime(2024, 9, 1, 20, tzinfo=UTC))
async def test_sensor_cpu_temp_unknown_on_request_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test the CPU temperature sensor turns unknown when reading it raises."""
    entity_id = "sensor.mock_title_cpu_temperature"

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == "42"

    with patch.object(
        FritzStatus, "get_cpu_temperatures", side_effect=RequestException("boom")
    ):
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("key", "attribute", "booting_value", "booted_value", "expected_state"),
    [
        pytest.param(
            "external_ipv6", "external_ipv6", "", "fec0::1", "fec0::1", id="ipv6"
        ),
        pytest.param(
            "cpu_temperature",
            "get_cpu_temperatures",
            MagicMock(return_value=[0, 0]),
            MagicMock(return_value=[42, 38]),
            "42",
            id="cpu_temperature_zero",
        ),
        pytest.param(
            "cpu_temperature",
            "get_cpu_temperatures",
            MagicMock(return_value=[]),
            MagicMock(return_value=[42, 38]),
            "42",
            id="cpu_temperature_empty",
        ),
        pytest.param(
            "cpu_temperature",
            "get_cpu_temperatures",
            MagicMock(side_effect=FritzConnectionException("boom")),
            MagicMock(return_value=[42, 38]),
            "42",
            id="cpu_temperature_error",
        ),
    ],
)
@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_registered_sensor_kept_while_booting(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    key: str,
    attribute: str,
    booting_value: str | MagicMock,
    booted_value: str | MagicMock,
    expected_state: str,
) -> None:
    """Test a registered sensor is created while the device has no value yet."""
    entity_id = f"sensor.mock_title_{key}"
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        SENSOR_DOMAIN,
        DOMAIN,
        f"{MOCK_SERIAL_NUMBER}-{key}",
        config_entry=entry,
        suggested_object_id=f"mock_title_{key}",
    )

    with (
        patch("homeassistant.components.fritz.PLATFORMS", [Platform.SENSOR]),
        patch.object(FritzStatus, attribute, booting_value),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert (state := hass.states.get(entity_id))
        assert state.state == STATE_UNKNOWN

    with patch.object(FritzStatus, attribute, booted_value):
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == expected_state


@pytest.mark.parametrize(
    "fc_data",
    [
        {
            **MOCK_FB_SERVICES,
            "WANCommonIFC1": {
                **MOCK_FB_SERVICES["WANCommonIFC1"],
                "GetAddonInfos": FritzConnectionException("Not available Action"),
            },
        }
    ],
)
@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_sensor_addon_infos_not_supported(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test transmission rate and traffic sensors are not created when not supported."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    for entity_id in (
        "sensor.mock_title_upload_throughput",
        "sensor.mock_title_download_throughput",
        "sensor.mock_title_gb_sent",
        "sensor.mock_title_gb_received",
    ):
        assert not entity_registry.async_is_registered(entity_id)
    assert "Error adding entity" not in caplog.text


@pytest.mark.parametrize(
    "fc_data",
    [
        {
            **MOCK_FB_SERVICES,
            "WANCommonIFC1": {
                **MOCK_FB_SERVICES["WANCommonIFC1"],
                "GetAddonInfos": FritzConnectionException("Not available Action"),
            },
        }
    ],
)
@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock", "fs_class_mock")
async def test_registered_sensor_not_kept_when_not_supported(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a registered traffic sensor is not created when not supported."""
    entity_id = "sensor.mock_title_upload_throughput"
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        SENSOR_DOMAIN,
        DOMAIN,
        f"{MOCK_SERIAL_NUMBER}-kb_s_sent",
        config_entry=entry,
        suggested_object_id="mock_title_upload_throughput",
    )

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(entity_id) is None
    assert "Error adding entity" not in caplog.text


@pytest.mark.usefixtures(
    "fc_class_mock", "fh_class_mock", "fs_class_mock", "wlan_device_link"
)
async def test_link_sensors_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test link sensors of connected devices are disabled by default."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    for entity_id in (*PHONE_LINK_SENSORS, "sensor.printer_max_download_link_rate"):
        assert (entity_entry := entity_registry.async_get(entity_id))
        assert entity_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "fc_class_mock",
    "fh_class_mock",
    "fs_class_mock",
)
async def test_link_sensors_wlan_only(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test signal strength and link rate sensors are not created for LAN devices."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entity_registry.async_is_registered("sensor.printer_max_upload_link_rate")
    for entity_id in (
        "sensor.printer_signal_strength",
        "sensor.printer_download_link_rate",
        "sensor.printer_upload_link_rate",
    ):
        assert not entity_registry.async_is_registered(entity_id)


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default", "fc_class_mock", "fs_class_mock"
)
async def test_link_sensors_new_device(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fh_class_mock: type[FritzHosts],
) -> None:
    """Test link sensors are created for a device connecting at runtime."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    for entity_id in PHONE_LINK_SENSORS:
        assert hass.states.get(entity_id) is None

    _add_wlan_device(fh_class_mock)

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    for entity_id in PHONE_LINK_SENSORS:
        assert (state := hass.states.get(entity_id))
        assert state.state != STATE_UNKNOWN


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "fc_class_mock",
    "fh_class_mock",
    "fs_class_mock",
)
async def test_link_sensors_disconnected(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    wlan_device_link: dict[str, Any],
) -> None:
    """Test link sensors become unknown when the device disconnects."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    for entity_id in PHONE_LINK_SENSORS:
        assert (state := hass.states.get(entity_id))
        assert state.state != STATE_UNKNOWN

    wlan_device_link["state"] = "DISCONNECTED"

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    for entity_id in PHONE_LINK_SENSORS:
        assert (state := hass.states.get(entity_id))
        assert state.state == STATE_UNKNOWN


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "fc_class_mock",
    "fh_class_mock",
    "fs_class_mock",
)
async def test_link_sensor_signal_strength_not_available(
    hass: HomeAssistant,
    wlan_device_link: dict[str, Any],
) -> None:
    """Test signal strength is unknown when the FRITZ!Box does not report it."""
    wlan_device_link["rx_rcpi"] = 255

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert (state := hass.states.get("sensor.phone_signal_strength"))
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("mesh_support", "options"),
    [
        pytest.param(False, {}, id="no_mesh_support"),
        pytest.param(True, {CONF_OLD_DISCOVERY: True}, id="old_discovery"),
    ],
)
@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "fc_class_mock",
    "fh_class_mock",
    "fs_class_mock",
    "wlan_device_link",
)
async def test_link_sensors_old_discovery(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mesh_support: bool,
    options: dict[str, Any],
) -> None:
    """Test link sensors are not created when the old discovery method is used."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA, options=options)
    entry.add_to_hass(hass)

    with (
        patch("homeassistant.components.fritz.PLATFORMS", [Platform.SENSOR]),
        patch.object(FritzStatus, "device_has_mesh_support", mesh_support),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    for entity_id in (
        *PHONE_LINK_SENSORS,
        "sensor.printer_max_download_link_rate",
        "sensor.printer_max_upload_link_rate",
    ):
        assert not entity_registry.async_is_registered(entity_id)


@pytest.mark.parametrize(
    ("initial_link", "initial_sensors"),
    [
        pytest.param({"state": "DISCONNECTED"}, set(), id="offline"),
        pytest.param(
            {"node_interface_1_uid": "ni-31"},
            {
                "sensor.phone_max_download_link_rate",
                "sensor.phone_max_upload_link_rate",
            },
            id="online",
        ),
    ],
)
@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "fc_class_mock",
    "fh_class_mock",
    "fs_class_mock",
)
async def test_link_sensors_added_when_wlan_link_appears(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    wlan_device_link: dict[str, Any],
    initial_link: dict[str, Any],
    initial_sensors: set[str],
) -> None:
    """Test missing link sensors are added once a known device connects via WLAN."""
    wlan_link = dict(wlan_device_link)
    wlan_device_link.update(initial_link)

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert {
        entity_id
        for entity_id in PHONE_LINK_SENSORS
        if entity_registry.async_is_registered(entity_id)
    } == initial_sensors

    wlan_device_link.update(wlan_link)

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    for entity_id in PHONE_LINK_SENSORS:
        assert entity_registry.async_is_registered(entity_id)


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "fc_class_mock",
    "fs_class_mock",
    "wlan_device_link",
)
async def test_link_sensors_device_forgotten_and_back(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    fh_class_mock: type[FritzHosts],
) -> None:
    """Test link sensors of a device the FRITZ!Box forgot come back with it."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    fh_class_mock.get_hosts_attributes.return_value = MOCK_HOST_ATTRIBUTES_DATA
    registry_events = async_capture_events(hass, er.EVENT_ENTITY_REGISTRY_UPDATED)

    # Two scans, so sensors created again while the device is gone would show up
    for _ in range(2):
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    for entity_id in PHONE_LINK_SENSORS:
        assert not entity_registry.async_is_registered(entity_id)
    assert not [event for event in registry_events if event.data["action"] == "create"]

    fh_class_mock.get_hosts_attributes.return_value = [
        *MOCK_HOST_ATTRIBUTES_DATA,
        MOCK_HOST_PHONE,
    ]

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    for entity_id in PHONE_LINK_SENSORS:
        assert entity_registry.async_is_registered(entity_id)


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "fh_class_mock",
    "fs_class_mock",
    "wlan_device_link",
)
async def test_link_sensors_multiple_boxes(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    fc_class_mock: MagicMock,
) -> None:
    """Test only the first FRITZ!Box provides the link sensors of a shared device."""
    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SENSOR]):
        first_entry, _ = await _async_setup_two_boxes(hass, fc_class_mock)

        # The second box checks again on every scan
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert "does not generate unique IDs" not in caplog.text
    for entity_id in PHONE_LINK_SENSORS:
        assert (entity_entry := entity_registry.async_get(entity_id))
        assert entity_entry.config_entry_id == first_entry.entry_id


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "fh_class_mock",
    "fs_class_mock",
    "wlan_device_link",
)
async def test_link_sensors_taken_over_after_unload(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    fc_class_mock: MagicMock,
) -> None:
    """Test another FRITZ!Box provides the link sensors once the first is unloaded."""
    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SENSOR]):
        first_entry, second_entry = await _async_setup_two_boxes(hass, fc_class_mock)

        assert await hass.config_entries.async_unload(first_entry.entry_id)
        await hass.async_block_till_done()

        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    for entity_id in PHONE_LINK_SENSORS:
        assert (entity_entry := entity_registry.async_get(entity_id))
        assert entity_entry.config_entry_id == second_entry.entry_id
    assert (state := hass.states.get("sensor.phone_signal_strength"))
    assert state.state == "-38"
