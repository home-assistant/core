"""Test initialization of lamarzocco."""

from datetime import timedelta
import logging
from unittest.mock import AsyncMock, MagicMock, PropertyMock, create_autospec, patch

from freezegun.api import FrozenDateTimeFactory
from pylamarzocco import LaMarzoccoMachine
from pylamarzocco.const import FirmwareType, ModelName, WidgetType
from pylamarzocco.exceptions import (
    AuthFail,
    PolicyAcceptanceRequired,
    RequestNotSuccessful,
)
from pylamarzocco.models import ThingDashboardConfig, WebSocketDetails
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_json_object_fixture,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.lamarzocco.const import (
    CONF_INSTALLATION_KEY,
    CONF_USE_BLUETOOTH,
    DOMAIN,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    CONF_ADDRESS,
    CONF_MAC,
    CONF_TOKEN,
    EVENT_HOMEASSISTANT_STOP,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)

from . import (
    MOCK_INSTALLATION_KEY,
    USER_INPUT,
    async_init_integration,
    configure_machine_mock,
)

OTHER_SERIAL = "GS054321"


async def test_load_unload_config_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test loading and unloading the integration."""
    await async_init_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.usefixtures("mock_ble_device_from_address")
@pytest.mark.parametrize(
    ("widget_code", "missing"),
    [
        pytest.param(
            "CMCoffeeBoiler",
            {"coffee_temp", "coffee_boiler", "coffee_boiler_ready_time"},
            id="coffee_boiler",
        ),
        pytest.param(
            "CMSteamBoilerTemperature",
            {
                "steam_temp",
                "steam_boiler",
                "steam_boiler_enable",
                "steam_boiler_ready_time",
            },
            id="steam_boiler",
        ),
    ],
)
async def test_unreadable_boiler_widget(
    hass: HomeAssistant,
    mock_lamarzocco: MagicMock,
    mock_config_entry_bluetooth: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    widget_code: str,
    missing: set[str],
) -> None:
    """Test the entities of a boiler are added once the library can read it."""
    config = await async_load_json_object_fixture(hass, "config_gs3.json", DOMAIN)
    for widget in config["widgets"]:
        if widget["code"] == widget_code:
            widget["output"]["status"] = "NewStatus"
    dashboard = ThingDashboardConfig.from_dict(config)
    all_widgets = mock_lamarzocco.dashboard.config
    assert set(all_widgets) - set(dashboard.config) == {widget_code}
    mock_lamarzocco.dashboard.config = dashboard.config

    await async_init_integration(hass, mock_config_entry_bluetooth)

    assert mock_config_entry_bluetooth.state is ConfigEntryState.LOADED

    def entity_keys() -> set[str]:
        return {
            entry.unique_id.removeprefix(f"{mock_lamarzocco.serial_number}_")
            for entry in er.async_entries_for_config_entry(
                entity_registry, mock_config_entry_bluetooth.entry_id
            )
        }

    keys = entity_keys()
    assert not keys & missing
    assert {"main", "smart_standby_time", "water_tank"} <= keys

    mock_lamarzocco.dashboard.config = all_widgets
    websocket_update = mock_lamarzocco.connect_dashboard_websocket.call_args.kwargs[
        "update_callback"
    ]
    # A second update must not add the entities again
    for _ in range(2):
        websocket_update()
        await hass.async_block_till_done()

    assert entity_keys() == keys | missing
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


@pytest.mark.parametrize("device_fixture", [ModelName.LINEA_MINI])
async def test_brew_by_weight_added_later(
    hass: HomeAssistant,
    mock_lamarzocco: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test brew by weight, which Bluetooth doesn't report, is added with cloud data."""
    serial_number = mock_lamarzocco.serial_number.lower()
    entity_ids = {
        f"number.{serial_number}_brew_by_weight_dose_1",
        f"number.{serial_number}_brew_by_weight_dose_2",
        f"select.{serial_number}_brew_by_weight_dose_mode",
    }
    doses = mock_lamarzocco.dashboard.config.pop(WidgetType.CM_BREW_BY_WEIGHT_DOSES)

    await async_init_integration(hass, mock_config_entry)
    assert not entity_ids & set(hass.states.async_entity_ids())

    mock_lamarzocco.dashboard.config[WidgetType.CM_BREW_BY_WEIGHT_DOSES] = doses
    mock_lamarzocco.connect_dashboard_websocket.call_args.kwargs["update_callback"]()
    await hass.async_block_till_done()
    assert entity_ids <= set(hass.states.async_entity_ids())


@pytest.mark.parametrize("device_fixture", [ModelName.LINEA_MICRA])
async def test_unreadable_prebrew_widget(
    hass: HomeAssistant,
    mock_lamarzocco: MagicMock,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test prebrew settings the library can't read only affect their own entities."""
    config = await async_load_json_object_fixture(hass, "config_micra.json", DOMAIN)
    for widget in config["widgets"]:
        if widget["code"] == "CMPreBrewing":
            widget["output"]["mode"] = "NewMode"
    dashboard = ThingDashboardConfig.from_dict(config)
    all_widgets = mock_lamarzocco.dashboard.config
    assert set(all_widgets) - set(dashboard.config) == {WidgetType.CM_PRE_BREWING}
    mock_lamarzocco.dashboard.config = dashboard.config

    await async_init_integration(hass, mock_config_entry)

    serial_number = mock_lamarzocco.serial_number
    for entity_id in (
        f"number.{serial_number}_prebrew_on_time",
        f"number.{serial_number}_prebrew_off_time",
        f"number.{serial_number}_preinfusion_time",
        f"select.{serial_number}_prebrew_infusion_mode",
    ):
        assert (state := hass.states.get(entity_id))
        assert state.state == STATE_UNAVAILABLE

    assert (
        state := hass.states.get(f"number.{serial_number}_coffee_target_temperature")
    )
    assert state.state != STATE_UNAVAILABLE
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


@pytest.mark.usefixtures("mock_ble_device_from_address")
async def test_unreadable_machine_status_widget(
    hass: HomeAssistant,
    mock_lamarzocco: MagicMock,
    mock_config_entry_bluetooth: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test entities available over Bluetooth handle an unknown machine status."""
    config = await async_load_json_object_fixture(hass, "config_gs3.json", DOMAIN)
    for widget in config["widgets"]:
        if widget["code"] == "CMMachineStatus":
            widget["output"]["mode"] = "NewMode"
    dashboard = ThingDashboardConfig.from_dict(config)
    all_widgets = mock_lamarzocco.dashboard.config
    assert set(all_widgets) - set(dashboard.config) == {WidgetType.CM_MACHINE_STATUS}
    mock_lamarzocco.dashboard.config = dashboard.config

    await async_init_integration(hass, mock_config_entry_bluetooth)

    serial_number = mock_lamarzocco.serial_number
    for entity_id in (
        f"switch.{serial_number}",
        f"water_heater.{serial_number}_coffee_boiler",
    ):
        assert (state := hass.states.get(entity_id))
        assert state.state == STATE_UNKNOWN
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


async def test_config_entry_not_ready(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_lamarzocco: MagicMock,
) -> None:
    """Test the La Marzocco configuration entry not ready."""
    mock_lamarzocco.bluetooth_client_available = False
    mock_lamarzocco.websocket.connected = False
    mock_lamarzocco.get_dashboard.side_effect = RequestNotSuccessful("")

    await async_init_integration(hass, mock_config_entry)

    assert len(mock_lamarzocco.get_dashboard.mock_calls) == 1
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize(
    ("side_effect", "expected_state"),
    [
        (AuthFail(""), ConfigEntryState.SETUP_ERROR),
        (PolicyAcceptanceRequired(""), ConfigEntryState.SETUP_ERROR),
        (RequestNotSuccessful(""), ConfigEntryState.SETUP_RETRY),
    ],
)
async def test_get_settings_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_cloud_client: MagicMock,
    side_effect: Exception,
    expected_state: ConfigEntryState,
) -> None:
    """Test error during initial settings get."""
    mock_cloud_client.get_thing_settings.side_effect = side_effect

    await async_init_integration(hass, mock_config_entry)

    assert len(mock_cloud_client.get_thing_settings.mock_calls) == 1
    assert mock_config_entry.state is expected_state


@pytest.mark.parametrize(
    "side_effect",
    [
        pytest.param(AuthFail(""), id="auth_fail"),
        pytest.param(PolicyAcceptanceRequired(""), id="policy_acceptance_required"),
    ],
)
async def test_invalid_auth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_lamarzocco: MagicMock,
    side_effect: Exception,
) -> None:
    """Test auth error during setup."""
    mock_lamarzocco.websocket.connected = False
    mock_lamarzocco.get_dashboard.side_effect = side_effect
    await async_init_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert len(mock_lamarzocco.get_dashboard.mock_calls) == 1

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1

    flow = flows[0]
    assert flow.get("step_id") == "reauth_confirm"
    assert flow.get("handler") == DOMAIN

    assert "context" in flow
    assert flow["context"].get("source") == SOURCE_REAUTH
    assert flow["context"].get("entry_id") == mock_config_entry.entry_id


async def test_v1_migration_fails(
    hass: HomeAssistant,
    mock_lamarzocco: MagicMock,
) -> None:
    """Test v1 -> v2 Migration."""
    entry_v1 = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        unique_id=mock_lamarzocco.serial_number,
        data={},
    )

    entry_v1.add_to_hass(hass)
    await hass.config_entries.async_setup(entry_v1.entry_id)
    await hass.async_block_till_done()

    assert entry_v1.state is ConfigEntryState.MIGRATION_ERROR
    assert entry_v1.reason == (
        "Migration from version 1 is no longer supported, remove and re-add the"
        " integration"
    )


async def test_v4_migration(
    hass: HomeAssistant,
    mock_lamarzocco: MagicMock,
) -> None:
    """Test v3 -> v4 Migration."""

    entry_v3 = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        unique_id=mock_lamarzocco.serial_number,
        data={
            **USER_INPUT,
            CONF_ADDRESS: "000000000000",
            CONF_TOKEN: "token",
        },
    )
    entry_v3.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry_v3.entry_id)
    assert entry_v3.state is ConfigEntryState.LOADED
    assert entry_v3.version == 4
    assert dict(entry_v3.data) == {
        **USER_INPUT,
        CONF_ADDRESS: "000000000000",
        CONF_TOKEN: "token",
        CONF_INSTALLATION_KEY: MOCK_INSTALLATION_KEY,
    }


@pytest.mark.parametrize(
    ("side_effect", "state", "reason"),
    [
        pytest.param(
            AuthFail("Error"),
            ConfigEntryState.MIGRATION_ERROR,
            "Authentication failed",
            id="auth_failed",
        ),
        pytest.param(
            RequestNotSuccessful("Error"),
            ConfigEntryState.SETUP_RETRY,
            "Error while communicating with the API",
            id="request_not_successful",
        ),
    ],
)
async def test_migration_errors(
    hass: HomeAssistant,
    mock_cloud_client: MagicMock,
    mock_lamarzocco: MagicMock,
    side_effect: Exception,
    state: ConfigEntryState,
    reason: str,
) -> None:
    """Test errors during migration."""

    mock_cloud_client.async_register_client.side_effect = side_effect

    entry_v3 = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        unique_id=mock_lamarzocco.serial_number,
        data={
            **USER_INPUT,
            CONF_ADDRESS: "000000000000",
            CONF_TOKEN: "token",
        },
    )
    entry_v3.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(entry_v3.entry_id)
    assert entry_v3.state is state
    assert entry_v3.reason == reason
    assert entry_v3.version == 3


async def test_config_flow_entry_migration_downgrade(
    hass: HomeAssistant,
) -> None:
    """Test that config entry fails setup if the version is from the future."""
    entry = MockConfigEntry(domain=DOMAIN, version=5)
    entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)


async def test_websocket_closed_on_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_lamarzocco: MagicMock,
) -> None:
    """Test the websocket is closed on unload."""
    mock_disconnect_callback = AsyncMock()
    mock_websocket = MagicMock()
    mock_websocket.closed = True

    mock_lamarzocco.websocket = WebSocketDetails(
        mock_websocket, mock_disconnect_callback
    )

    await async_init_integration(hass, mock_config_entry)
    mock_lamarzocco.connect_dashboard_websocket.assert_called_once()
    mock_websocket.closed = False

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    mock_disconnect_callback.assert_called_once()


@pytest.mark.parametrize(
    ("version", "issue_exists"), [("v3.5-rc6", True), ("v5.0.9", False)]
)
async def test_gateway_version_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_cloud_client: MagicMock,
    version: str,
    issue_exists: bool,
) -> None:
    """Make sure we get the issue for certain gateway firmware versions."""
    mock_cloud_client.get_thing_settings.return_value.firmwares[
        FirmwareType.GATEWAY
    ].build_version = version

    await async_init_integration(hass, mock_config_entry)

    issue = issue_registry.async_get_issue(
        DOMAIN, f"unsupported_gateway_firmware_{mock_config_entry.entry_id}"
    )
    assert (issue is not None) == issue_exists


@pytest.mark.parametrize(
    ("entry_token", "cloud_token", "use_bluetooth", "issue_exists"),
    [
        pytest.param(None, None, True, True, id="missing_token"),
        pytest.param("token", None, True, False, id="stored_token"),
        pytest.param(None, "token", True, False, id="token_from_cloud"),
        pytest.param(None, None, False, False, id="bluetooth_disabled"),
    ],
)
async def test_missing_bluetooth_token_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_cloud_client: MagicMock,
    entry_token: str | None,
    cloud_token: str | None,
    use_bluetooth: bool,
    issue_exists: bool,
) -> None:
    """Test the issue for a missing Bluetooth token."""
    mock_cloud_client.get_thing_settings.return_value.ble_auth_token = cloud_token
    entry = MockConfigEntry(
        title=mock_config_entry.title,
        domain=DOMAIN,
        version=4,
        data=mock_config_entry.data | {CONF_TOKEN: entry_token},
        options={CONF_USE_BLUETOOTH: use_bluetooth},
        unique_id=mock_config_entry.unique_id,
    )

    await async_init_integration(hass, entry)

    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"missing_bluetooth_token_{entry.entry_id}"
        )
        is not None
    ) == issue_exists


async def test_gateway_version_issue_per_entry(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_cloud_client: MagicMock,
    mock_lamarzocco: MagicMock,
) -> None:
    """Test each entry gets its own gateway issue, removed with the entry."""
    mock_cloud_client.get_thing_settings.return_value.firmwares[
        FirmwareType.GATEWAY
    ].build_version = "v3.5-rc6"
    other_machine = create_autospec(LaMarzoccoMachine, instance=True)
    configure_machine_mock(
        other_machine, mock_lamarzocco.dashboard.model_name, OTHER_SERIAL
    )
    machines = {
        mock_lamarzocco.serial_number: mock_lamarzocco,
        OTHER_SERIAL: other_machine,
    }
    other_entry = MockConfigEntry(
        title="My other LaMarzocco",
        domain=DOMAIN,
        version=4,
        data=mock_config_entry.data,
        unique_id=OTHER_SERIAL,
    )
    other_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.lamarzocco.LaMarzoccoMachine",
        side_effect=lambda serial_number, **_: machines[serial_number],
    ):
        await async_init_integration(hass, mock_config_entry)

    entries = (mock_config_entry, other_entry)
    for entry in entries:
        issue = issue_registry.async_get_issue(
            DOMAIN, f"unsupported_gateway_firmware_{entry.entry_id}"
        )
        assert issue is not None
        assert issue.config_entry_id == entry.entry_id
        assert issue.translation_key == "unsupported_gateway_firmware"
        assert issue.translation_placeholders == {
            "gateway_version": "3.5rc6",
            "name": entry.title,
        }

    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert (
        DOMAIN,
        f"unsupported_gateway_firmware_{mock_config_entry.entry_id}",
    ) not in issue_registry.issues
    assert (
        DOMAIN,
        f"unsupported_gateway_firmware_{other_entry.entry_id}",
    ) in issue_registry.issues


async def test_gateway_version_issue_deleted_after_update(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_cloud_client: MagicMock,
) -> None:
    """Test the gateway issue is deleted once the gateway firmware is updated."""
    gateway_firmware = mock_cloud_client.get_thing_settings.return_value.firmwares[
        FirmwareType.GATEWAY
    ]
    gateway_firmware.build_version = "v3.5-rc6"
    await async_init_integration(hass, mock_config_entry)
    issue_id = f"unsupported_gateway_firmware_{mock_config_entry.entry_id}"
    assert (DOMAIN, issue_id) in issue_registry.issues

    gateway_firmware.build_version = "v5.0.9"
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert (DOMAIN, issue_id) not in issue_registry.issues


async def test_device(
    hass: HomeAssistant,
    mock_lamarzocco: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the device."""
    mock_config_entry = MockConfigEntry(
        title="My LaMarzocco",
        domain=DOMAIN,
        version=3,
        data=USER_INPUT
        | {
            CONF_ADDRESS: "00:00:00:00:00:00",
            CONF_TOKEN: "token",
            CONF_MAC: "aa:bb:cc:dd:ee:ff",
        },
        unique_id=mock_lamarzocco.serial_number,
    )
    await async_init_integration(hass, mock_config_entry)

    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **mock_config_entry.data,
        },
    )

    state = hass.states.get(f"switch.{mock_lamarzocco.serial_number}")
    assert state

    entry = entity_registry.async_get(state.entity_id)
    assert entry
    assert entry.device_id

    device = device_registry.async_get(entry.device_id)
    assert device
    assert device == snapshot


async def test_websocket_reconnects_after_termination(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_lamarzocco: MagicMock,
    freezer: FrozenDateTimeFactory,
    mock_websocket_terminated: PropertyMock,
) -> None:
    """Test the websocket reconnects after background task terminates."""
    # Setup: websocket disconnected initially
    mock_websocket_terminated.return_value = True

    await async_init_integration(hass, mock_config_entry)

    # Verify initial websocket connection was attempted
    assert mock_lamarzocco.connect_dashboard_websocket.call_count == 1

    # Simulate websocket disconnection (e.g., after internet outage)
    mock_websocket_terminated.return_value = True

    # Trigger the coordinator's update (which runs every 60 seconds)
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Verify websocket reconnection was attempted
    assert mock_lamarzocco.connect_dashboard_websocket.call_count == 2
