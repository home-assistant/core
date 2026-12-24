"""Test the victron_gx init."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, mock_restore_cache
from victron_mqtt import (
    AuthenticationError,
    CannotConnectError,
    FirmwareUpdateInfo,
    Hub as VictronVenusHub,
    MetricKind,
)
from victron_mqtt.testing import create_mocked_hub, finalize_injection, inject_message

from homeassistant.components.automation import DOMAIN as AUTOMATION_DOMAIN
from homeassistant.components.script import DOMAIN as SCRIPT_DOMAIN
from homeassistant.components.update import UpdateEntityStateAttribute
from homeassistant.components.victron_gx import async_remove_config_entry_device
from homeassistant.components.victron_gx.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    EVENT_HOMEASSISTANT_STOP,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    EntityCategory,
    Platform,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import (
    device_registry as dr,
    entity_platform,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.storage import STORAGE_DIR
from homeassistant.setup import async_setup_component

from .const import MOCK_INSTALLATION_ID

LEGACY_SENSOR_UNIQUE_ID = (
    f"{MOCK_INSTALLATION_ID}_evcharger_0_evcharger_max_set_current"
)
LEGACY_SENSOR_ENTITY_ID = "sensor.ev_charging_station_maximum_set_current"
DEPRECATED_SENSOR_ISSUE_ID = f"deprecated_sensor_{LEGACY_SENSOR_UNIQUE_ID}"


def _register_legacy_sensor(
    entity_registry: er.EntityRegistry,
    config_entry: MockConfigEntry,
    *,
    disabled: bool = False,
) -> None:
    """Register a legacy EV charger sensor."""
    entry = entity_registry.async_get_or_create(
        Platform.SENSOR,
        DOMAIN,
        LEGACY_SENSOR_UNIQUE_ID,
        suggested_object_id="ev_charging_station_maximum_set_current",
        config_entry=config_entry,
        disabled_by=er.RegistryEntryDisabler.USER if disabled else None,
    )
    assert entry.entity_id == LEGACY_SENSOR_ENTITY_ID


@pytest.fixture
def mock_victron_hub_library():
    """Mock the victron_mqtt library."""
    with patch(
        "homeassistant.components.victron_gx.hub.VictronVenusHub", autospec=True
    ) as mock_lib:
        hub_instance = MagicMock()
        hub_instance.connect = AsyncMock()
        hub_instance.disconnect = AsyncMock()
        hub_instance.firmware_update_info = None
        hub_instance.installation_id = MOCK_INSTALLATION_ID
        mock_lib.return_value = hub_instance
        yield mock_lib


@pytest.mark.usefixtures("mock_victron_hub_library")
async def test_legacy_evcharger_sensor_creates_repair(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test an enabled legacy sensor remains and creates a repair."""
    mock_config_entry.add_to_hass(hass)
    _register_legacy_sensor(entity_registry, mock_config_entry)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(LEGACY_SENSOR_ENTITY_ID) is not None
    assert hass.states.get(LEGACY_SENSOR_ENTITY_ID) is None
    issue = issue_registry.async_get_issue(DOMAIN, DEPRECATED_SENSOR_ISSUE_ID)
    assert issue is not None
    assert issue.translation_key == "deprecated_sensor"
    assert issue.translation_placeholders == {"entity_id": LEGACY_SENSOR_ENTITY_ID}
    assert issue.config_entry_id == mock_config_entry.entry_id

    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, DEPRECATED_SENSOR_ISSUE_ID) is None


@pytest.mark.usefixtures("mock_victron_hub_library")
async def test_legacy_evcharger_sensor_repair_lists_uses(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the repair lists automations and scripts using the legacy sensor."""
    mock_config_entry.add_to_hass(hass)
    _register_legacy_sensor(entity_registry, mock_config_entry)
    assert await async_setup_component(
        hass,
        AUTOMATION_DOMAIN,
        {
            AUTOMATION_DOMAIN: {
                "alias": "Test automation",
                "trigger": {
                    "platform": "state",
                    "entity_id": LEGACY_SENSOR_ENTITY_ID,
                },
                "action": [],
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
                        "action": "homeassistant.turn_on",
                        "target": {"entity_id": LEGACY_SENSOR_ENTITY_ID},
                    }
                }
            }
        },
    )

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(LEGACY_SENSOR_ENTITY_ID) is not None
    issue = issue_registry.async_get_issue(DOMAIN, DEPRECATED_SENSOR_ISSUE_ID)
    assert issue is not None
    assert issue.translation_key == "deprecated_sensor_in_use"
    placeholders = issue.translation_placeholders
    assert placeholders is not None
    assert "automation.test_automation" in placeholders["items"]
    assert "/config/script/edit/test_script" in placeholders["items"]


@pytest.mark.usefixtures("mock_victron_hub_library")
async def test_disabled_legacy_evcharger_sensor_is_removed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a disabled legacy sensor and its repair are removed."""
    mock_config_entry.add_to_hass(hass)
    _register_legacy_sensor(entity_registry, mock_config_entry, disabled=True)
    ir.async_create_issue(
        hass,
        DOMAIN,
        DEPRECATED_SENSOR_ISSUE_ID,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="deprecated_sensor",
        translation_placeholders={
            "entity_id": LEGACY_SENSOR_ENTITY_ID,
        },
    )

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(LEGACY_SENSOR_ENTITY_ID) is None
    assert hass.states.get(LEGACY_SENSOR_ENTITY_ID) is None
    assert issue_registry.async_get_issue(DOMAIN, DEPRECATED_SENSOR_ISSUE_ID) is None


@pytest.mark.usefixtures("mock_victron_hub_library")
async def test_load_unload_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test unload entry."""
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


async def test_checkpoint_path_per_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_victron_hub_library: MagicMock,
) -> None:
    """Each entry has its own checkpoint and reuses it on reload."""
    second_entry = MockConfigEntry(
        domain=DOMAIN, unique_id="second-gx", data={CONF_HOST: "gx-2.local"}
    )
    for entry in (mock_config_entry, second_entry):
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)

    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)

    first_path = hass.config.path(
        STORAGE_DIR, DOMAIN, f"{mock_config_entry.entry_id}.json"
    )
    second_path = hass.config.path(STORAGE_DIR, DOMAIN, f"{second_entry.entry_id}.json")
    assert [
        call.kwargs["checkpoint_path"]
        for call in mock_victron_hub_library.call_args_list
    ] == [first_path, second_path, first_path]


async def test_remove_entry_checkpoint(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, tmp_path: Path
) -> None:
    """Removing an entry deletes only its checkpoint, even if it is not loaded."""
    hass.config.config_dir = str(tmp_path)
    mock_config_entry.add_to_hass(hass)
    directory = tmp_path / STORAGE_DIR / DOMAIN
    directory.mkdir(parents=True)
    checkpoint = directory / f"{mock_config_entry.entry_id}.json"
    checkpoint.touch()
    other_checkpoint = directory / "other-entry.json"
    other_checkpoint.touch()

    await hass.config_entries.async_remove(mock_config_entry.entry_id)

    assert not checkpoint.exists()
    assert other_checkpoint.is_file()


async def test_discovery_during_disconnect_does_not_survive_reload(
    hass: HomeAssistant,
    init_integration: tuple[VictronVenusHub, MockConfigEntry],
) -> None:
    """Test late discovery cannot attach entities to an unloaded platform."""
    victron_hub, config_entry = init_integration
    topic = f"N/{MOCK_INSTALLATION_ID}/battery/0/Dc/0/Current"
    entity_id = "sensor.battery_dc_bus_current"
    hub_disconnect = victron_hub.disconnect

    async def disconnect() -> None:
        await inject_message(victron_hub, topic, '{"value": 10.5}')
        await finalize_injection(victron_hub, disconnect=False)
        await hass.async_block_till_done()
        await hub_disconnect()

    with patch.object(victron_hub, "disconnect", side_effect=disconnect):
        assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id) is None

    new_hub = await create_mocked_hub()
    with patch(
        "homeassistant.components.victron_gx.hub.VictronVenusHub",
        return_value=new_hub,
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await inject_message(new_hub, topic, '{"value": 11.2}')
    await finalize_injection(new_hub, disconnect=False)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "11.2"

    await inject_message(new_hub, topic, '{"value": 12.3}')
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "12.3"


@pytest.mark.usefixtures("mock_victron_hub_library")
async def test_unload_entry_does_not_cleanup_on_platform_unload_failure(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test unload failure does not stop hub or clear callbacks."""
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    discovery_callback = MagicMock()
    mock_config_entry.runtime_data.new_metric_callbacks[MetricKind.SENSOR] = (
        discovery_callback
    )
    hub_disconnect = mock_config_entry.runtime_data._hub.disconnect

    with patch(
        "homeassistant.config_entries.ConfigEntries.async_unload_platforms",
        return_value=False,
    ):
        assert not await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.FAILED_UNLOAD
    hub_disconnect.assert_not_awaited()
    assert (
        mock_config_entry.runtime_data.new_metric_callbacks[MetricKind.SENSOR]
        is discovery_callback
    )


@pytest.mark.usefixtures("mock_victron_hub_library")
async def test_stop_on_homeassistant_stop(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test hub stops when Home Assistant stops."""
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    hub_disconnect = mock_config_entry.runtime_data._hub.disconnect
    hub_disconnect.assert_not_awaited()

    # Fire the stop event
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    hub_disconnect.assert_awaited_once()


@pytest.mark.parametrize(
    ("connect_exception", "expected_state"),
    [
        (CannotConnectError("Connection failed"), ConfigEntryState.SETUP_RETRY),
        (AuthenticationError("Auth failed"), ConfigEntryState.SETUP_ERROR),
    ],
)
async def test_setup_entry_start_failure_unloads_platforms_and_callbacks(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_victron_hub_library: MagicMock,
    connect_exception: Exception,
    expected_state: ConfigEntryState,
) -> None:
    """Test setup cleanup when hub start fails after platform forwarding."""
    mock_config_entry.add_to_hass(hass)
    mock_victron_hub_library.return_value.connect.side_effect = connect_exception

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is expected_state
    assert mock_config_entry.runtime_data.new_metric_callbacks == {}
    mock_victron_hub_library.return_value.check_firmware_update.assert_not_called()


async def test_setup_cancelled_during_connect(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_victron_hub_library: MagicMock,
) -> None:
    """Test cancellation cleans up forwarded platforms before a retry."""
    connecting = asyncio.Event()

    async def connect() -> None:
        connecting.set()
        await asyncio.Event().wait()

    mock_config_entry.add_to_hass(hass)
    mock_victron_hub_library.return_value.connect.side_effect = connect
    setup = hass.async_create_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id)
    )
    await connecting.wait()
    setup.cancel()
    with pytest.raises(asyncio.CancelledError):
        await setup

    assert not entity_platform.async_get_platforms(hass, DOMAIN)
    assert not mock_config_entry.runtime_data.new_metric_callbacks

    mock_victron_hub_library.return_value.connect.side_effect = None
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    assert MetricKind.SENSOR in mock_config_entry.runtime_data.new_metric_callbacks


async def test_hub_start_connection_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_victron_hub_library: MagicMock,
) -> None:
    """Test hub start with connection error."""
    mock_config_entry.add_to_hass(hass)

    mock_victron_hub_library.return_value.connect.side_effect = CannotConnectError(
        "Connection failed"
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_hub_start_success(
    hass: HomeAssistant,
    init_integration: tuple[VictronVenusHub, MockConfigEntry],
) -> None:
    """Test successful hub start."""
    victron_hub, mock_config_entry = init_integration

    # Verify the hub was started (integration was set up successfully)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert victron_hub.installation_id == MOCK_INSTALLATION_ID


@pytest.mark.usefixtures("mock_victron_hub_library")
async def test_hub_starts_firmware_update_checks(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_victron_hub_library: MagicMock,
) -> None:
    """Test firmware update checks start after connecting."""
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_victron_hub_library.return_value.check_firmware_update.assert_called_once_with()


@pytest.mark.parametrize(
    ("skipped_version", "expected_state"),
    [
        pytest.param(None, STATE_ON, id="not-skipped"),
        pytest.param("v3.70", STATE_OFF, id="skipped"),
    ],
)
async def test_firmware_update_waits_for_first_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_victron_hub_library: MagicMock,
    entity_registry: er.EntityRegistry,
    skipped_version: str | None,
    expected_state: str,
) -> None:
    """Test the first firmware snapshot preserves restored skipped updates."""
    mock_config_entry.add_to_hass(hass)
    update_entry = entity_registry.async_get_or_create(
        Platform.UPDATE,
        DOMAIN,
        f"{MOCK_INSTALLATION_ID}_firmware",
        suggested_object_id="venus_os_firmware",
        config_entry=mock_config_entry,
    )
    mock_restore_cache(
        hass,
        [
            State(
                update_entry.entity_id,
                STATE_OFF,
                {
                    UpdateEntityStateAttribute.INSTALLED_VERSION: "v3.60",
                    UpdateEntityStateAttribute.LATEST_VERSION: "v3.70",
                    UpdateEntityStateAttribute.SKIPPED_VERSION: skipped_version,
                },
            )
        ],
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(update_entry.entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert UpdateEntityStateAttribute.INSTALLED_VERSION not in state.attributes
    assert UpdateEntityStateAttribute.LATEST_VERSION not in state.attributes

    library_hub = mock_victron_hub_library.return_value
    library_hub.on_firmware_update(
        library_hub, FirmwareUpdateInfo("v3.60", "v3.70", None, None)
    )
    await hass.async_block_till_done()

    state = hass.states.get(update_entry.entity_id)
    assert state is not None
    assert state.state == expected_state
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "v3.60"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "v3.70"
    assert (
        state.attributes[UpdateEntityStateAttribute.SKIPPED_VERSION] == skipped_version
    )


@pytest.mark.parametrize(
    ("topic", "payload", "metric_id"),
    [
        pytest.param(
            "Device/HQSerialNumber",
            '{"value": "HQ123456789"}',
            "platform_device_hq_serial_number",
            id="hq-serial-number",
        ),
        pytest.param(
            "Device/Model",
            '{"value": "Cerbo GX"}',
            "platform_device_model",
            id="model",
        ),
        pytest.param(
            "Device/ProductId",
            '{"value": "C009"}',
            "platform_device_product_id",
            id="product-id",
        ),
        pytest.param(
            "Device/UniqueId",
            f'{{"value": "{MOCK_INSTALLATION_ID}"}}',
            "platform_device_unique_id",
            id="unique-id",
        ),
        pytest.param(
            "Firmware/Installed/Build",
            '{"value": "202610310900"}',
            "platform_firmware_installed_build",
            id="installed-build",
        ),
        pytest.param(
            "Firmware/Installed/ImageType",
            '{"value": "large"}',
            "platform_firmware_installed_image_type",
            id="image-type",
        ),
        pytest.param(
            "Firmware/LargeImageSupport",
            '{"value": 1}',
            "platform_firmware_large_image_support",
            id="large-image-support",
        ),
        pytest.param(
            "Firmware/Online/AvailableBuild",
            '{"value": "202610310900"}',
            "platform_firmware_online_available_build",
            id="available-build",
        ),
        pytest.param(
            "Network/Ethernet/GatewayEnabled",
            '{"value": 1}',
            "platform_network_ethernet_gateway_enabled",
            id="ethernet-gateway-enabled",
        ),
        pytest.param(
            "Network/Ethernet/LinkLocalIpAddress",
            '{"value": "169.254.1.2"}',
            "platform_network_ethernet_link_local_ip_address",
            id="link-local-ip-address",
        ),
        pytest.param(
            "Network/HasBluetoothSupport",
            '{"value": 1}',
            "platform_network_has_bluetooth_support",
            id="bluetooth-support",
        ),
        pytest.param(
            "Network/Wifi/GatewayEnabled",
            '{"value": 1}',
            "platform_network_wifi_gateway_enabled",
            id="wifi-gateway-enabled",
        ),
        pytest.param(
            "Network/Wifi/Scan",
            '{"value": 0}',
            "platform_network_wifi_scan",
            id="wifi-scan",
        ),
        pytest.param(
            "Network/Wifi/SignalStrength",
            '{"value": 75}',
            "platform_network_wifi_signal_strength",
            id="wifi-signal-strength",
        ),
        pytest.param(
            "Services/AccessPoint/Enabled",
            '{"value": 1}',
            "platform_services_access_point_enabled",
            id="access-point-enabled",
        ),
    ],
)
async def test_platform_entities_are_diagnostic_and_disabled(
    hass: HomeAssistant,
    init_integration: tuple[VictronVenusHub, MockConfigEntry],
    entity_registry: er.EntityRegistry,
    topic: str,
    payload: str,
    metric_id: str,
) -> None:
    """Test new platform entities are diagnostic and disabled by default."""
    victron_hub, mock_config_entry = init_integration

    await inject_message(
        victron_hub, f"N/{MOCK_INSTALLATION_ID}/platform/0/{topic}", payload
    )
    await finalize_injection(victron_hub)
    await hass.async_block_till_done()

    entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert len(entities) == 1
    entity = entities[0]
    assert entity.unique_id == f"{MOCK_INSTALLATION_ID}_system_0_{metric_id}"
    assert entity.entity_category is EntityCategory.DIAGNOSTIC
    assert entity.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get(entity.entity_id) is None


async def test_device_via_device_links(
    hass: HomeAssistant,
    init_integration: tuple[VictronVenusHub, MockConfigEntry],
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a child device links to its missing parent via via_device_id."""
    victron_hub, mock_config_entry = init_integration

    # Inject only a battery metric. Its parent (system_0) has no metric of its
    # own here, so it is not registered on its own; the child must trigger
    # registration of the missing parent to be able to link to it.
    await inject_message(
        victron_hub,
        f"N/{MOCK_INSTALLATION_ID}/battery/0/Dc/0/Current",
        '{"value": 10.5}',
    )
    await finalize_injection(victron_hub)
    await hass.async_block_till_done()

    system_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{MOCK_INSTALLATION_ID}_system_0"), mock_config_entry.entry_id
    )
    assert system_device is not None
    # The GX gateway has no parent — it IS the root.
    assert system_device.via_device_id is None

    battery_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{MOCK_INSTALLATION_ID}_battery_0"), mock_config_entry.entry_id
    )
    assert battery_device is not None
    # Battery is a child of the GX gateway, not an orphan.
    assert battery_device.via_device_id == system_device.id


async def test_hub_start_authentication_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_victron_hub_library: MagicMock,
) -> None:
    """Test hub start with authentication error."""
    mock_config_entry.add_to_hass(hass)

    mock_victron_hub_library.return_value.connect.side_effect = AuthenticationError(
        "Authentication failed"
    )

    # Attempt to set up the config entry - should fail with auth error
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Verify the config entry is in SETUP_ERROR state (auth failed)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR


async def test_hub_stop(
    hass: HomeAssistant,
    init_integration: tuple[VictronVenusHub, MockConfigEntry],
) -> None:
    """Test hub stop."""
    _, mock_config_entry = init_integration

    # Verify it's initially loaded
    assert mock_config_entry.state is ConfigEntryState.LOADED

    # Unload the config entry (which stops the hub)
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Verify hub is disconnected by checking config entry state
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.usefixtures("mock_victron_hub_library")
async def test_hub_stop_disconnect_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_victron_hub_library: MagicMock,
) -> None:
    """Test hub stop gracefully handles disconnect errors."""
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED

    # Make disconnect raise an error
    mock_victron_hub_library.return_value.disconnect.side_effect = Exception(
        "disconnect failed"
    )

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


async def test_remove_config_entry_device(
    hass: HomeAssistant,
    init_integration: tuple[VictronVenusHub, MockConfigEntry],
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test removing a device from the config entry."""
    victron_hub, mock_config_entry = init_integration

    # A device that was never discovered should be removable
    device_entry = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{MOCK_INSTALLATION_ID}_test_device")},
    )

    result = await async_remove_config_entry_device(
        hass, mock_config_entry, device_entry
    )
    assert result is True

    # Inject a sensor to make battery_0 a known device
    await inject_message(
        victron_hub,
        f"N/{MOCK_INSTALLATION_ID}/battery/0/Dc/0/Current",
        '{"value": 10.5}',
    )
    await finalize_injection(victron_hub)
    await hass.async_block_till_done()

    # A device that is currently connected should NOT be removable
    connected_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{MOCK_INSTALLATION_ID}_battery_0")},
    )

    result = await async_remove_config_entry_device(
        hass, mock_config_entry, connected_device
    )
    assert result is False
