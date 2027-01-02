"""Test the satel integra config flow."""

import asyncio
from collections.abc import Callable
from dataclasses import replace
from types import MappingProxyType
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from satel_integra import (
    SatelConnectFailedError,
    SatelConnectionInitializationError,
    SatelNoResponseError,
    SatelOutputInfo,
    SatelPanelBusyError,
    SatelPartitionInfo,
    SatelZoneInfo,
)

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.satel_integra.const import (
    CONF_ARM_HOME_MODE,
    CONF_ENABLE_TEMPERATURE_SENSOR,
    CONF_ENCRYPTION_KEY,
    CONF_OUTPUT_NUMBER,
    CONF_PARTITION_NUMBER,
    CONF_SWITCHABLE_OUTPUT_NUMBER,
    CONF_ZONE_NUMBER,
    CONF_ZONE_TYPE,
    DEFAULT_CONF_ARM_HOME_MODE,
    DEFAULT_PORT,
    DOMAIN,
    SUBENTRY_TYPE_OUTPUT,
    SUBENTRY_TYPE_PARTITION,
    SUBENTRY_TYPE_SWITCHABLE_OUTPUT,
    SUBENTRY_TYPE_ZONE,
)
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    ConfigEntryState,
    ConfigFlowResult,
    ConfigSubentry,
    FlowType,
)
from homeassistant.const import CONF_CODE, CONF_HOST, CONF_NAME, CONF_PORT
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.data_entry_flow import (
    EVENT_DATA_ENTRY_FLOW_PROGRESS_UPDATE,
    EVENT_DATA_ENTRY_FLOW_PROGRESSED,
    FlowResultType,
    InvalidData,
)

from . import (
    MOCK_CONFIG_DATA,
    MOCK_CONFIG_OPTIONS,
    MOCK_OUTPUT_SUBENTRY,
    MOCK_PARTITION_SUBENTRY,
    MOCK_SWITCHABLE_OUTPUT_SUBENTRY,
    MOCK_ZONE_SUBENTRY,
    MOCK_ZONE_TEMPERATURE_SUBENTRY,
    setup_integration,
)


@pytest.mark.parametrize(
    ("user_input_connection", "user_input_code", "entry_data", "entry_options"),
    [
        (
            MOCK_CONFIG_DATA,
            MOCK_CONFIG_OPTIONS,
            MOCK_CONFIG_DATA,
            MOCK_CONFIG_OPTIONS,
        ),
        (
            {CONF_HOST: MOCK_CONFIG_DATA[CONF_HOST]},
            {},
            {
                CONF_HOST: MOCK_CONFIG_DATA[CONF_HOST],
                CONF_PORT: DEFAULT_PORT,
                CONF_ENCRYPTION_KEY: None,
            },
            {},
        ),
    ],
)
async def test_setup_flow(
    hass: HomeAssistant,
    mock_satel: AsyncMock,
    mock_setup_entry: AsyncMock,
    user_input_connection: dict[str, Any],
    user_input_code: dict[str, Any],
    entry_data: dict[str, Any],
    entry_options: dict[str, Any],
) -> None:
    """Test the setup flow."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input_connection,
    )
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "finish_initial_discovery"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == MOCK_CONFIG_DATA[CONF_HOST]
    assert result["data"] == entry_data
    assert result["options"] == {}
    assert not result["result"].subentries

    # Continues to options flow
    flow_type, flow_id = result["next_flow"]
    assert flow_type is FlowType.OPTIONS_FLOW

    options_result = await hass.config_entries.options.async_configure(
        flow_id, user_input_code
    )
    assert options_result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].options == entry_options

    await hass.async_block_till_done()
    assert mock_setup_entry.call_count == 1


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        (SatelConnectFailedError, "cannot_connect"),
        (SatelPanelBusyError, "panel_busy"),
        (SatelConnectionInitializationError, "connection_initialization_failed"),
        (Exception, "unknown"),
    ],
)
async def test_setup_connection_failed(
    hass: HomeAssistant,
    mock_satel: AsyncMock,
    mock_setup_entry: AsyncMock,
    exception: Exception,
    error: str,
) -> None:
    """Test the setup flow when connection fails."""
    user_input = MOCK_CONFIG_DATA

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    mock_satel.connect.side_effect = exception

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input,
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    mock_satel.connect.side_effect = None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input,
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "finish_initial_discovery"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["next_flow"][0] is FlowType.OPTIONS_FLOW
    assert mock_setup_entry.call_count == 1


def _reset_connection_calls(mock_satel: AsyncMock) -> None:
    """Clear lifecycle calls made during integration setup."""
    mock_satel.connect.reset_mock()
    mock_satel.start.reset_mock()
    mock_satel.close.reset_mock()


async def _async_flush_reload(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Drain update notifications and the coalesced reload timer."""
    await hass.async_block_till_done()
    freezer.tick(1)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def _start_reconfigure(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    next_step_id: str = "connection",
) -> ConfigFlowResult:
    """Choose an action from the reconfiguration menu."""
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"
    assert result["menu_options"] == ["connection", "rediscover_resources"]
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": next_step_id}
    )


async def _start_discovery(hass: HomeAssistant) -> ConfigFlowResult:
    """Submit the connection form to start discovery."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], MOCK_CONFIG_DATA
    )
    assert not hass.config_entries.async_entries(DOMAIN)
    return result


async def test_setup_adds_discovered_partitions(
    hass: HomeAssistant, mock_satel: AsyncMock, mock_setup_entry: AsyncMock
) -> None:
    """Save all scanned partitions with their names and defaults."""
    mock_satel.scan_partitions.return_value = [
        SatelPartitionInfo(
            device_number=2, name="House", type_code=0, object_assignment=1
        ),
        SatelPartitionInfo(device_number=5, name="", type_code=0, object_assignment=1),
    ]

    result = await _start_discovery(hass)
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    await hass.async_block_till_done()
    assert mock_satel.close.await_count == 2
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["next_flow"][0] is FlowType.OPTIONS_FLOW

    entry = result["result"]
    assert {
        subentry.unique_id: (
            subentry.subentry_type,
            subentry.title,
            dict(subentry.data),
        )
        for subentry in entry.subentries.values()
    } == {
        f"partition_{number}": (
            SUBENTRY_TYPE_PARTITION,
            title,
            {
                CONF_PARTITION_NUMBER: number,
                CONF_NAME: name,
                CONF_ARM_HOME_MODE: int(DEFAULT_CONF_ARM_HOME_MODE),
            },
        )
        for number, name, title in (
            (2, "House", "Partition 2: House"),
            (5, "Partition 5", "Partition 5"),
        )
    }
    mock_satel.start.assert_awaited_once_with(enable_monitoring=False)
    mock_satel.scan_partitions.assert_awaited_once()
    mock_setup_entry.assert_awaited_once_with(hass, entry)


async def test_setup_adds_discovered_zones(
    hass: HomeAssistant,
    mock_satel: AsyncMock,
    mock_setup_entry: AsyncMock,
) -> None:
    """Add configured zones without inferring detector type or temperature support."""
    mock_satel.scan_zones.return_value = [
        SatelZoneInfo(
            device_number=6, name="Zone 6", type_code=0, partition_assignment=2
        ),
        SatelZoneInfo(
            device_number=7, name="Spare", type_code=1, partition_assignment=None
        ),
    ]
    result = await _start_discovery(hass)
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    await hass.async_block_till_done()
    assert mock_satel.close.await_count == 2
    mock_satel.start.assert_awaited_once_with(enable_monitoring=False)
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    (zone,) = entry.get_subentries_of_type(SUBENTRY_TYPE_ZONE)
    assert zone.unique_id == "zone_6"
    assert zone.title == "Zone 6: Zone 6"
    assert zone.data == {
        CONF_ZONE_NUMBER: 6,
        CONF_NAME: "Zone 6",
        CONF_ENABLE_TEMPERATURE_SENSOR: False,
    }
    mock_satel.scan_zones.assert_awaited_once()
    mock_satel.read_temperature.assert_not_called()
    mock_setup_entry.assert_awaited_once_with(hass, entry)


async def test_setup_adds_discovered_outputs(
    hass: HomeAssistant, mock_satel: AsyncMock, mock_setup_entry: AsyncMock
) -> None:
    """Expose only verified output functions as switches without sending commands."""
    mock_satel.scan_outputs.return_value = [
        SatelOutputInfo(device_number=2, name="Alarm status", type_code=3),
        SatelOutputInfo(device_number=3, name="Remote relay", type_code=64),
        SatelOutputInfo(device_number=4, name="Timed relay", type_code=24),
        SatelOutputInfo(device_number=5, name="Light relay", type_code=25),
        SatelOutputInfo(device_number=6, name="Shutter up", type_code=105),
        SatelOutputInfo(device_number=7, name="Shutter down", type_code=106),
    ]
    result = await _start_discovery(hass)
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    await hass.async_block_till_done()
    assert mock_satel.close.await_count == 2
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert {
        output.unique_id: (output.title, dict(output.data))
        for output in entry.get_subentries_of_type(SUBENTRY_TYPE_OUTPUT)
    } == {
        f"output_{number}": (
            f"Output {number}: {name}",
            {CONF_OUTPUT_NUMBER: number, CONF_NAME: name},
        )
        for number, name in ((2, "Alarm status"), (3, "Remote relay"))
    }
    assert {
        output.unique_id: (output.title, dict(output.data))
        for output in entry.get_subentries_of_type(SUBENTRY_TYPE_SWITCHABLE_OUTPUT)
    } == {
        f"switchable_output_{number}": (
            f"Output {number}: {name}",
            {CONF_SWITCHABLE_OUTPUT_NUMBER: number, CONF_NAME: name},
        )
        for number, name in (
            (4, "Timed relay"),
            (5, "Light relay"),
            (6, "Shutter up"),
            (7, "Shutter down"),
        )
    }
    mock_satel.scan_outputs.assert_awaited_once()
    mock_satel.set_output.assert_not_called()
    mock_setup_entry.assert_awaited_once_with(hass, entry)


async def test_setup_adds_discovered_resources_from_all_categories(
    hass: HomeAssistant, mock_satel: AsyncMock
) -> None:
    """Load one entry and create entities for all scanned categories."""
    mock_satel.scan_partitions.return_value = [
        SatelPartitionInfo(
            device_number=2, name="House", type_code=0, object_assignment=1
        )
    ]
    mock_satel.scan_zones.return_value = [
        SatelZoneInfo(device_number=6, name="Hall", type_code=0, partition_assignment=2)
    ]
    mock_satel.scan_outputs.return_value = [
        SatelOutputInfo(device_number=3, name="Alarm status", type_code=3),
        SatelOutputInfo(device_number=5, name="Light relay", type_code=25),
    ]

    result = await _start_discovery(hass)
    assert result.get("type") is FlowResultType.SHOW_PROGRESS
    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result.get("type") is FlowResultType.CREATE_ENTRY
    entry = result.get("result")
    assert entry is not None
    assert {
        subentry.unique_id: subentry.subentry_type
        for subentry in entry.subentries.values()
    } == {
        "partition_2": SUBENTRY_TYPE_PARTITION,
        "zone_6": SUBENTRY_TYPE_ZONE,
        "output_3": SUBENTRY_TYPE_OUTPUT,
        "switchable_output_5": SUBENTRY_TYPE_SWITCHABLE_OUTPUT,
    }

    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("alarm_control_panel.house") is not None
    assert hass.states.get("binary_sensor.hall") is not None
    assert hass.states.get("binary_sensor.alarm_status") is not None
    assert hass.states.get("switch.light_relay") is not None


async def test_discovery_reports_progress_for_each_category(
    hass: HomeAssistant, mock_satel: AsyncMock
) -> None:
    """Show the current category and report progress within it."""
    progress: asyncio.Queue[float] = asyncio.Queue()
    continue_scan = asyncio.Semaphore(0)
    refresh = asyncio.Event()

    @callback
    def report_progress(event: Event) -> None:
        progress.put_nowait(event.data["progress"])

    @callback
    def flow_progressed(event: Event) -> None:
        if event.data.get("refresh"):
            refresh.set()

    async def scan(*, on_progress: Callable[[int, int], None]) -> list[object]:
        on_progress(1, 4)
        await continue_scan.acquire()
        return []

    hass.bus.async_listen(EVENT_DATA_ENTRY_FLOW_PROGRESS_UPDATE, report_progress)
    hass.bus.async_listen(EVENT_DATA_ENTRY_FLOW_PROGRESSED, flow_progressed)
    mock_satel.scan_partitions.side_effect = scan
    mock_satel.scan_zones.side_effect = scan
    mock_satel.scan_outputs.side_effect = scan

    result = await _start_discovery(hass)
    flow_id = result["flow_id"]
    try:
        assert result["progress_action"] == "connecting"
        assert result["step_id"] == "resource_discovery"
        for action in ("scanning_partitions", "scanning_zones", "scanning_outputs"):
            assert await asyncio.wait_for(progress.get(), timeout=1) == 0.25
            assert refresh.is_set()
            result = await hass.config_entries.flow.async_configure(flow_id)
            assert result["type"] is FlowResultType.SHOW_PROGRESS
            assert result["progress_action"] == action
            refresh.clear()
            continue_scan.release()
    finally:
        hass.config_entries.flow.async_abort(flow_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("failed_scan", "expected_error"),
    [
        (None, "nothing_found"),
        ("start", "discovery_failed"),
        ("partitions", "discovery_failed"),
        ("zones", "discovery_failed"),
    ],
)
async def test_setup_can_continue_without_discovery_results(
    hass: HomeAssistant,
    mock_satel: AsyncMock,
    mock_setup_entry: AsyncMock,
    failed_scan: str | None,
    expected_error: str,
) -> None:
    """Allow continuing after an empty or failed scan."""
    mock_satel.scan_partitions.return_value = []
    if failed_scan == "start":
        mock_satel.start.side_effect = SatelNoResponseError
    elif failed_scan == "partitions":
        mock_satel.scan_partitions.side_effect = SatelNoResponseError
    elif failed_scan == "zones":
        mock_satel.scan_partitions.return_value = [
            SatelPartitionInfo(
                device_number=2, name="House", type_code=0, object_assignment=1
            )
        ]
        mock_satel.scan_zones.side_effect = SatelNoResponseError
    result = await _start_discovery(hass)
    await hass.async_block_till_done()
    assert mock_satel.close.await_count == 2
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected_error}
    assert not hass.config_entries.async_entries(DOMAIN)

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert not result["result"].subentries


async def test_cancel_partition_scan_closes_connection(
    hass: HomeAssistant, mock_satel: AsyncMock
) -> None:
    """Report real scan progress and close the client if the user cancels."""
    scanning = asyncio.Event()
    progress = asyncio.Event()
    cancelled = asyncio.Event()

    async def scan(*, on_progress: Callable[[int, int], None]) -> None:
        on_progress(1, 4)
        try:
            await scanning.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    @callback
    def report_progress(event: Event) -> None:
        if event.data["progress"] == 0.25:
            progress.set()

    hass.bus.async_listen(EVENT_DATA_ENTRY_FLOW_PROGRESS_UPDATE, report_progress)
    mock_satel.scan_partitions.side_effect = scan
    result = await _start_discovery(hass)
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    try:
        await asyncio.wait_for(progress.wait(), timeout=1)
        hass.config_entries.flow.async_abort(result["flow_id"])
        await asyncio.wait_for(cancelled.wait(), timeout=1)
    finally:
        scanning.set()
    await hass.async_block_till_done()
    assert mock_satel.close.await_count == 2
    assert not hass.config_entries.async_entries(DOMAIN)


@pytest.mark.parametrize(
    ("user_input", "entry_options"),
    [
        ({CONF_CODE: "1111"}, {CONF_CODE: "1111"}),
        ({}, {}),
    ],
)
async def test_options_flow(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_satel: AsyncMock,
    mock_reload_after_entry_update: MagicMock,
    mock_config_entry: MockConfigEntry,
    user_input: dict[str, Any],
    entry_options: dict[str, Any],
) -> None:
    """Test general options flow."""
    await setup_integration(hass, mock_config_entry)

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options == entry_options

    # Assert the entry is reloaded to use the updated code
    await _async_flush_reload(hass, freezer)
    assert mock_reload_after_entry_update.call_count == 1


@pytest.mark.parametrize(
    ("code", "expected_error"),
    [
        ("123", "invalid_code_length"),
        ("12345678901234567", "invalid_code_length"),
        ("12a4", "invalid_code_format"),
    ],
)
async def test_options_flow_rejects_invalid_code(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_satel: AsyncMock,
    mock_reload_after_entry_update: MagicMock,
    mock_config_entry: MockConfigEntry,
    code: str,
    expected_error: str,
) -> None:
    """Test options reject an invalid user code."""
    await setup_integration(hass, mock_config_entry)

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    with pytest.raises(InvalidData) as err:
        await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_CODE: code}
        )

    assert err.value.schema_errors == {CONF_CODE: expected_error}
    assert mock_config_entry.options == MOCK_CONFIG_OPTIONS
    assert mock_reload_after_entry_update.call_count == 0

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_CODE: "4321"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options == {CONF_CODE: "4321"}
    await _async_flush_reload(hass, freezer)
    assert mock_reload_after_entry_update.call_count == 1


@pytest.mark.parametrize(
    ("user_input", "subentry"),
    [
        (MOCK_PARTITION_SUBENTRY.data, MOCK_PARTITION_SUBENTRY),
        (MOCK_ZONE_SUBENTRY.data, MOCK_ZONE_SUBENTRY),
        (MOCK_ZONE_TEMPERATURE_SUBENTRY.data, MOCK_ZONE_TEMPERATURE_SUBENTRY),
        (MOCK_OUTPUT_SUBENTRY.data, MOCK_OUTPUT_SUBENTRY),
        (MOCK_SWITCHABLE_OUTPUT_SUBENTRY.data, MOCK_SWITCHABLE_OUTPUT_SUBENTRY),
    ],
)
async def test_subentry_creation(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_satel: AsyncMock,
    mock_reload_after_entry_update: MagicMock,
    mock_config_entry: MockConfigEntry,
    user_input: dict[str, Any],
    subentry: ConfigSubentry,
) -> None:
    """Test partitions options flow."""
    await setup_integration(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, subentry.subentry_type),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input,
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(mock_config_entry.subentries) == 1

    subentry_id = list(mock_config_entry.subentries)[0]

    subentry_result = {
        **subentry.as_dict(),
        "subentry_id": subentry_id,
    }
    assert mock_config_entry.subentries.get(subentry_id) == ConfigSubentry(
        **subentry_result
    )

    # Assert the entry is reloaded to set up the entity
    await _async_flush_reload(hass, freezer)
    assert mock_reload_after_entry_update.call_count == 1


@pytest.mark.parametrize(
    ("read_temperature_side_effect", "expected_errors"),
    [
        (
            None,
            {CONF_ENABLE_TEMPERATURE_SENSOR: "zone_does_not_report_temperature"},
        ),
        (Exception("Boom"), {"base": "unknown"}),
    ],
)
async def test_zone_temperature_sensor_validation_on_create(
    hass: HomeAssistant,
    mock_satel: AsyncMock,
    mock_reload_after_entry_update: MagicMock,
    mock_config_entry: MockConfigEntry,
    read_temperature_side_effect: Exception | None,
    expected_errors: dict[str, str],
) -> None:
    """Test temperature sensor enablement validation errors."""
    await setup_integration(hass, mock_config_entry)
    mock_satel.read_temperature.return_value = None
    mock_satel.read_temperature.side_effect = read_temperature_side_effect

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, MOCK_ZONE_SUBENTRY.subentry_type),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        MOCK_ZONE_TEMPERATURE_SUBENTRY.data,
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == expected_errors
    assert len(mock_config_entry.subentries) == 0
    mock_satel.read_temperature.assert_awaited_once_with(1)
    assert mock_reload_after_entry_update.call_count == 0

    mock_satel.read_temperature.side_effect = None
    mock_satel.read_temperature.return_value = 21.5
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        MOCK_ZONE_TEMPERATURE_SUBENTRY.data,
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_zone_temperature_sensor_validation_requires_loaded_entry(
    hass: HomeAssistant,
    mock_satel: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test temperature validation only runs against a loaded config entry."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, MOCK_ZONE_SUBENTRY.subentry_type),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        MOCK_ZONE_TEMPERATURE_SUBENTRY.data,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_loaded"
    mock_satel.read_temperature.assert_not_awaited()


@pytest.mark.parametrize(
    (
        "user_input",
        "subentry",
        "number_property",
    ),
    [
        (
            {CONF_NAME: "New Home", CONF_ARM_HOME_MODE: 3},
            MOCK_PARTITION_SUBENTRY,
            CONF_PARTITION_NUMBER,
        ),
        (
            {
                CONF_NAME: "Backdoor",
                CONF_ZONE_TYPE: BinarySensorDeviceClass.DOOR,
                CONF_ENABLE_TEMPERATURE_SENSOR: False,
            },
            MOCK_ZONE_SUBENTRY,
            CONF_ZONE_NUMBER,
        ),
        (
            {
                CONF_NAME: "Backdoor",
                CONF_ZONE_TYPE: BinarySensorDeviceClass.DOOR,
                CONF_ENABLE_TEMPERATURE_SENSOR: True,
            },
            MOCK_ZONE_TEMPERATURE_SUBENTRY,
            CONF_ZONE_NUMBER,
        ),
        (
            {
                CONF_NAME: "Alarm Triggered",
                CONF_ZONE_TYPE: BinarySensorDeviceClass.PROBLEM,
            },
            MOCK_OUTPUT_SUBENTRY,
            CONF_OUTPUT_NUMBER,
        ),
        (
            {CONF_NAME: "Gate Lock"},
            MOCK_SWITCHABLE_OUTPUT_SUBENTRY,
            CONF_SWITCHABLE_OUTPUT_NUMBER,
        ),
    ],
)
async def test_subentry_reconfigure(
    hass: HomeAssistant,
    mock_satel: AsyncMock,
    mock_config_entry_with_subentries: MockConfigEntry,
    user_input: dict[str, Any],
    subentry: ConfigSubentry,
    number_property: str,
) -> None:
    """Test subentry reconfiguration."""
    await setup_integration(hass, mock_config_entry_with_subentries)

    result = await hass.config_entries.subentries.async_init(
        (
            mock_config_entry_with_subentries.entry_id,
            subentry.subentry_type,
        ),
        context={
            "source": SOURCE_RECONFIGURE,
            "subentry_id": subentry.subentry_id,
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert len(mock_config_entry_with_subentries.subentries) == 4

    subentry_result = {
        **subentry.as_dict(),
        "data": {**subentry.data, **user_input},
        "title": f"{user_input.get(CONF_NAME)} ({subentry.data[number_property]})",
    }

    assert mock_config_entry_with_subentries.subentries.get(
        subentry.subentry_id
    ) == ConfigSubentry(**subentry_result)


@pytest.mark.parametrize(
    "subentry", [MOCK_ZONE_SUBENTRY, MOCK_OUTPUT_SUBENTRY], ids=["zone", "output"]
)
async def test_subentry_reconfigure_clears_device_class(
    hass: HomeAssistant,
    mock_config_entry_with_subentries: MockConfigEntry,
    subentry: ConfigSubentry,
) -> None:
    """Clear the existing device class when the form omits it."""
    entry = mock_config_entry_with_subentries
    entry.add_to_hass(hass)

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, subentry.subentry_type),
        context={"source": SOURCE_RECONFIGURE, "subentry_id": subentry.subentry_id},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_NAME: subentry.data[CONF_NAME]}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.subentries[subentry.subentry_id].data == {
        **subentry.data,
        CONF_ZONE_TYPE: None,
    }


async def test_zone_temperature_sensor_validation_on_reconfigure(
    hass: HomeAssistant,
    mock_satel: AsyncMock,
    mock_reload_after_entry_update: MagicMock,
    mock_config_entry_with_subentries: MockConfigEntry,
) -> None:
    """Test enabling a temperature sensor fails if the zone returns no data."""
    await setup_integration(hass, mock_config_entry_with_subentries)
    mock_satel.read_temperature.return_value = None

    result = await hass.config_entries.subentries.async_init(
        (
            mock_config_entry_with_subentries.entry_id,
            MOCK_ZONE_SUBENTRY.subentry_type,
        ),
        context={
            "source": SOURCE_RECONFIGURE,
            "subentry_id": MOCK_ZONE_SUBENTRY.subentry_id,
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Backdoor",
            CONF_ZONE_TYPE: BinarySensorDeviceClass.DOOR,
            CONF_ENABLE_TEMPERATURE_SENSOR: True,
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {
        CONF_ENABLE_TEMPERATURE_SENSOR: "zone_does_not_report_temperature"
    }
    assert (
        mock_config_entry_with_subentries.subentries.get(MOCK_ZONE_SUBENTRY.subentry_id)
        == MOCK_ZONE_SUBENTRY
    )
    mock_satel.read_temperature.assert_awaited_once_with(1)
    assert mock_reload_after_entry_update.call_count == 0

    mock_satel.read_temperature.return_value = 21.5
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Backdoor",
            CONF_ZONE_TYPE: BinarySensorDeviceClass.DOOR,
            CONF_ENABLE_TEMPERATURE_SENSOR: True,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"


async def test_zone_temperature_sensor_validation_on_reconfigure_requires_loaded_entry(
    hass: HomeAssistant,
    mock_satel: AsyncMock,
    mock_config_entry_with_subentries: MockConfigEntry,
) -> None:
    """Test temperature validation only runs against a loaded config entry."""
    mock_config_entry_with_subentries.add_to_hass(hass)

    result = await hass.config_entries.subentries.async_init(
        (
            mock_config_entry_with_subentries.entry_id,
            MOCK_ZONE_SUBENTRY.subentry_type,
        ),
        context={
            "source": SOURCE_RECONFIGURE,
            "subentry_id": MOCK_ZONE_SUBENTRY.subentry_id,
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Backdoor",
            CONF_ZONE_TYPE: BinarySensorDeviceClass.DOOR,
            CONF_ENABLE_TEMPERATURE_SENSOR: True,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_loaded"
    assert (
        mock_config_entry_with_subentries.subentries.get(MOCK_ZONE_SUBENTRY.subentry_id)
        == MOCK_ZONE_SUBENTRY
    )
    mock_satel.read_temperature.assert_not_awaited()


@pytest.mark.parametrize(
    ("subentry", "error_field"),
    [
        (MOCK_PARTITION_SUBENTRY, CONF_PARTITION_NUMBER),
        (MOCK_ZONE_SUBENTRY, CONF_ZONE_NUMBER),
        (MOCK_OUTPUT_SUBENTRY, CONF_OUTPUT_NUMBER),
        (MOCK_SWITCHABLE_OUTPUT_SUBENTRY, CONF_SWITCHABLE_OUTPUT_NUMBER),
    ],
)
async def test_cannot_create_same_subentry(
    hass: HomeAssistant,
    mock_satel: AsyncMock,
    mock_setup_entry: AsyncMock,
    mock_config_entry_with_subentries: MockConfigEntry,
    subentry: ConfigSubentry,
    error_field: str,
) -> None:
    """Test subentry reconfiguration."""
    await setup_integration(hass, mock_config_entry_with_subentries)
    mock_setup_entry.reset_mock()

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry_with_subentries.entry_id, subentry.subentry_type),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {**subentry.data}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {error_field: "already_configured"}
    assert len(mock_config_entry_with_subentries.subentries) == 4

    assert len(mock_setup_entry.mock_calls) == 0

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {**subentry.data, error_field: 2}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.fixture
def mock_rediscovery_entry(
    mock_config_entry_with_subentries: MockConfigEntry,
    mock_satel: AsyncMock,
) -> MockConfigEntry:
    """Customize resources and discover them with different names and output roles."""
    entry = mock_config_entry_with_subentries
    custom_settings = {
        SUBENTRY_TYPE_PARTITION: {CONF_ARM_HOME_MODE: 3},
        SUBENTRY_TYPE_ZONE: {
            CONF_ZONE_TYPE: BinarySensorDeviceClass.DOOR,
            CONF_ENABLE_TEMPERATURE_SENSOR: True,
        },
        SUBENTRY_TYPE_OUTPUT: {CONF_ZONE_TYPE: BinarySensorDeviceClass.SAFETY},
        SUBENTRY_TYPE_SWITCHABLE_OUTPUT: {CONF_SWITCHABLE_OUTPUT_NUMBER: 2},
    }
    entry.subentries = {
        subentry_id: replace(
            subentry,
            title=f"Custom {subentry.subentry_type}",
            unique_id=(
                "switchable_output_2"
                if subentry.subentry_type == SUBENTRY_TYPE_SWITCHABLE_OUTPUT
                else subentry.unique_id
            ),
            data=MappingProxyType(
                {
                    **subentry.data,
                    CONF_NAME: f"My {subentry.subentry_type}",
                    **custom_settings[subentry.subentry_type],
                }
            ),
        )
        for subentry_id, subentry in entry.subentries.items()
    }
    mock_satel.scan_partitions.return_value = [
        SatelPartitionInfo(
            device_number=1, name="Panel partition", type_code=0, object_assignment=1
        )
    ]
    mock_satel.scan_zones.return_value = [
        SatelZoneInfo(
            device_number=1, name="Panel zone", type_code=0, partition_assignment=1
        )
    ]
    mock_satel.scan_outputs.return_value = [
        SatelOutputInfo(device_number=1, name="Now switchable", type_code=25),
        SatelOutputInfo(device_number=2, name="Now read-only", type_code=3),
    ]
    return entry


async def test_rediscovery_adds_only_missing_resources(
    hass: HomeAssistant,
    mock_satel: AsyncMock,
    mock_rediscovery_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Preserve customized resources and add all new resource types with one reload."""
    entry = mock_rediscovery_entry
    await setup_integration(hass, entry)
    mock_satel.connected = True
    original = {key: subentry.as_dict() for key, subentry in entry.subentries.items()}
    mock_satel.scan_partitions.return_value.append(
        SatelPartitionInfo(
            device_number=2, name="House", type_code=0, object_assignment=1
        )
    )
    mock_satel.scan_zones.return_value.append(
        SatelZoneInfo(device_number=6, name="Hall", type_code=0, partition_assignment=2)
    )
    mock_satel.scan_outputs.return_value.extend(
        [
            SatelOutputInfo(device_number=3, name="Alarm status", type_code=3),
            SatelOutputInfo(device_number=5, name="Light relay", type_code=25),
        ]
    )
    _reset_connection_calls(mock_satel)

    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as reload:
        result = await _start_reconfigure(hass, entry, "rediscover_resources")
        await hass.async_block_till_done()
        mock_satel.connect.assert_not_called()
        mock_satel.close.assert_not_called()
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "discovery_complete"
        await _async_flush_reload(hass, freezer)
        reload.assert_awaited_once_with(entry.entry_id)

    assert {key: entry.subentries[key].as_dict() for key in original} == original
    assert {
        subentry.unique_id: (subentry.title, dict(subentry.data))
        for key, subentry in entry.subentries.items()
        if key not in original
    } == {
        "partition_2": (
            "Partition 2: House",
            {
                CONF_PARTITION_NUMBER: 2,
                CONF_NAME: "House",
                CONF_ARM_HOME_MODE: int(DEFAULT_CONF_ARM_HOME_MODE),
            },
        ),
        "zone_6": (
            "Zone 6: Hall",
            {
                CONF_ZONE_NUMBER: 6,
                CONF_NAME: "Hall",
                CONF_ENABLE_TEMPERATURE_SENSOR: False,
            },
        ),
        "output_3": (
            "Output 3: Alarm status",
            {CONF_OUTPUT_NUMBER: 3, CONF_NAME: "Alarm status"},
        ),
        "switchable_output_5": (
            "Output 5: Light relay",
            {CONF_SWITCHABLE_OUTPUT_NUMBER: 5, CONF_NAME: "Light relay"},
        ),
    }
    assert entry.data == MOCK_CONFIG_DATA
    assert entry.options == MOCK_CONFIG_OPTIONS
    assert entry.state is ConfigEntryState.LOADED
    for entity_id in (
        "alarm_control_panel.house",
        "binary_sensor.hall",
        "binary_sensor.alarm_status",
        "switch.light_relay",
    ):
        assert hass.states.get(entity_id) is not None
    mock_satel.connect.assert_awaited_once_with(raise_exceptions=True)
    mock_satel.close.assert_awaited_once()
    mock_satel.set_output.assert_not_called()


async def test_rediscovery_all_existing_resources_does_not_reload(
    hass: HomeAssistant,
    mock_satel: AsyncMock,
    mock_rediscovery_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """An all-existing rescan preserves customizations and both configured output roles."""
    entry = mock_rediscovery_entry
    await setup_integration(hass, entry)
    mock_satel.connected = True
    original = {key: subentry.as_dict() for key, subentry in entry.subentries.items()}
    _reset_connection_calls(mock_satel)

    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as reload:
        result = await _start_reconfigure(hass, entry, "rediscover_resources")
        await hass.async_block_till_done()
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "already_discovered"
        await _async_flush_reload(hass, freezer)
        reload.assert_not_called()

    assert {
        key: subentry.as_dict() for key, subentry in entry.subentries.items()
    } == original
    assert entry.data == MOCK_CONFIG_DATA
    assert entry.options == MOCK_CONFIG_OPTIONS
    mock_satel.scan_partitions.assert_awaited_once()
    mock_satel.scan_zones.assert_awaited_once()
    mock_satel.scan_outputs.assert_awaited_once()
    mock_satel.connect.assert_not_called()
    mock_satel.start.assert_not_called()
    mock_satel.close.assert_not_called()
    mock_satel.set_output.assert_not_called()


@pytest.mark.parametrize(
    ("partition_results", "exception", "reason", "output_scan_calls"),
    [
        ([], None, "nothing_found", 1),
        (
            [
                SatelPartitionInfo(
                    device_number=2, name="House", type_code=0, object_assignment=1
                )
            ],
            SatelNoResponseError(),
            "discovery_failed",
            0,
        ),
        (
            [
                SatelPartitionInfo(
                    device_number=2, name="House", type_code=0, object_assignment=1
                )
            ],
            RuntimeError("Unexpected scan failure"),
            "discovery_failed",
            0,
        ),
    ],
)
async def test_reconfigure_discovery_steps(
    hass: HomeAssistant,
    mock_satel: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    partition_results: list[SatelPartitionInfo],
    exception: Exception | None,
    reason: str,
    output_scan_calls: int,
) -> None:
    """Report empty or failed scans without saving partial results or reloading."""
    await setup_integration(hass, mock_config_entry)
    mock_satel.connected = True
    _reset_connection_calls(mock_satel)

    mock_satel.scan_partitions.return_value = partition_results
    mock_satel.scan_zones.side_effect = exception
    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as reload:
        result = await _start_reconfigure(
            hass, mock_config_entry, "rediscover_resources"
        )
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        assert result["step_id"] == "resource_discovery"
        assert result["progress_action"] == "connecting"
        await hass.async_block_till_done()
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == reason
        await _async_flush_reload(hass, freezer)
        reload.assert_not_called()
    assert not mock_config_entry.subentries
    assert mock_config_entry.data == MOCK_CONFIG_DATA
    assert mock_config_entry.options == MOCK_CONFIG_OPTIONS
    mock_satel.connect.assert_not_called()
    mock_satel.start.assert_not_called()
    mock_satel.close.assert_not_called()
    assert mock_satel.scan_outputs.call_count == output_scan_calls


async def test_rediscovery_requires_loaded_entry(
    hass: HomeAssistant,
    mock_satel: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """An unloaded entry must not scan, reload, or open a connection."""
    mock_config_entry.add_to_hass(hass)
    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as reload:
        result = await _start_reconfigure(
            hass, mock_config_entry, "rediscover_resources"
        )
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "discovery_unavailable"
        await _async_flush_reload(hass, freezer)
        reload.assert_not_called()
    assert not mock_config_entry.subentries
    mock_satel.scan_partitions.assert_not_called()
    mock_satel.scan_zones.assert_not_called()
    mock_satel.scan_outputs.assert_not_called()
    mock_satel.connect.assert_not_called()
    mock_satel.start.assert_not_called()
    mock_satel.close.assert_not_called()


async def test_rediscovery_requires_connected_entry(
    hass: HomeAssistant,
    mock_satel: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A disconnected entry must not scan, reload, or open another connection."""
    await setup_integration(hass, mock_config_entry)
    mock_satel.connected = False
    _reset_connection_calls(mock_satel)
    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as reload:
        result = await _start_reconfigure(
            hass, mock_config_entry, "rediscover_resources"
        )
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "discovery_unavailable"
        await _async_flush_reload(hass, freezer)
        reload.assert_not_called()
    assert not mock_config_entry.subentries
    mock_satel.scan_partitions.assert_not_called()
    mock_satel.scan_zones.assert_not_called()
    mock_satel.scan_outputs.assert_not_called()
    mock_satel.connect.assert_not_called()
    mock_satel.start.assert_not_called()
    mock_satel.close.assert_not_called()


async def test_reconfigure_discovery_rejects_replaced_controller(
    hass: HomeAssistant,
    mock_satel: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Do not apply scan results after the runtime controller has been replaced."""
    await setup_integration(hass, mock_config_entry)
    mock_satel.connected = True
    result = await _start_reconfigure(hass, mock_config_entry, "rediscover_resources")
    await hass.async_block_till_done()
    client = mock_config_entry.runtime_data.client
    client.controller = AsyncMock()
    try:
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "discovery_unavailable"
        assert not mock_config_entry.subentries
        mock_satel.close.assert_not_called()
    finally:
        client.controller = mock_satel


async def test_reconfigure_flow_success(
    hass: HomeAssistant,
    mock_satel: AsyncMock,
    mock_setup_entry: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that reconfigure updates host/port."""
    mock_config_entry.add_to_hass(hass)

    result = await _start_reconfigure(hass, mock_config_entry)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "connection"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "10.0.0.2",
            CONF_PORT: 4321,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    assert mock_config_entry.data == {
        CONF_HOST: "10.0.0.2",
        CONF_PORT: 4321,
        CONF_ENCRYPTION_KEY: None,
    }

    await hass.async_block_till_done()
    assert mock_setup_entry.call_count == 1


async def test_reconfigure_flow_config_unchanged_loaded(
    hass: HomeAssistant,
    mock_satel: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reconfigure skips connection testing if loaded config is unchanged."""
    await setup_integration(hass, mock_config_entry)
    _reset_connection_calls(mock_satel)

    result = await _start_reconfigure(hass, mock_config_entry)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "connection"
    assert mock_config_entry.state is ConfigEntryState.LOADED

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], dict(mock_config_entry.data)
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data == MOCK_CONFIG_DATA
    await hass.async_block_till_done()
    mock_satel.connect.assert_not_called()


async def test_reconfigure_flow_config_unchanged_not_loaded(
    hass: HomeAssistant,
    mock_satel: AsyncMock,
    mock_setup_entry: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reconfigure validates unchanged config if the entry is not loaded."""
    mock_config_entry.add_to_hass(hass)

    result = await _start_reconfigure(hass, mock_config_entry)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "connection"
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], dict(mock_config_entry.data)
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data == MOCK_CONFIG_DATA
    assert mock_satel.connect.call_count == 1
    assert mock_setup_entry.call_count == 1


async def test_reconfigure_flow_uses_update_listener(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_satel: AsyncMock,
    mock_reload_after_entry_update: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Changed configuration notifies the registered update listener."""
    await setup_integration(hass, mock_config_entry)

    result = await _start_reconfigure(hass, mock_config_entry)

    new_data = {**mock_config_entry.data, CONF_PORT: 4321}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], new_data)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data == new_data
    await _async_flush_reload(hass, freezer)
    assert mock_reload_after_entry_update.call_count == 1


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        (SatelConnectFailedError, "cannot_connect"),
        (SatelPanelBusyError, "panel_busy"),
        (SatelConnectionInitializationError, "connection_initialization_failed"),
        (Exception, "unknown"),
    ],
)
async def test_reconfigure_connection_failed(
    hass: HomeAssistant,
    mock_satel: AsyncMock,
    mock_config_entry: MockConfigEntry,
    exception: Exception,
    error: str,
) -> None:
    """Failure path for the reconfigure flow."""

    mock_satel.connect.side_effect = exception

    mock_config_entry.add_to_hass(hass)

    result = await _start_reconfigure(hass, mock_config_entry)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "connection"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: "1.2.3.4", CONF_PORT: 1234},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "connection"
    assert result["errors"] == {"base": error}

    mock_satel.connect.side_effect = None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: "1.2.3.4", CONF_PORT: 1234},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    assert mock_config_entry.data == {
        CONF_HOST: "1.2.3.4",
        CONF_PORT: 1234,
        CONF_ENCRYPTION_KEY: None,
    }


async def test_same_host_config_disallowed(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that only one Satel Integra configuration is allowed."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        MOCK_CONFIG_DATA,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_partition_discovery_rechecks_host_before_creating_entry(
    hass: HomeAssistant, mock_satel: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Prevent duplicate setup if the host is added after the connection form."""
    mock_satel.scan_partitions.return_value = [
        SatelPartitionInfo(
            device_number=1, name="House", type_code=0, object_assignment=1
        )
    ]
    result = await _start_discovery(hass)
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    mock_config_entry.add_to_hass(hass)
    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_encryption_key_changed(
    hass: HomeAssistant, mock_satel: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test reconfigure flow when encryption key is changed."""
    mock_config_entry.add_to_hass(hass)

    result = await _start_reconfigure(hass, mock_config_entry)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "connection"

    # Change encryption key
    user_input = {
        CONF_HOST: "192.168.0.2",
        CONF_PORT: DEFAULT_PORT,
        CONF_ENCRYPTION_KEY: "new_key",
    }

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    expected_data = {
        CONF_HOST: "192.168.0.2",
        CONF_PORT: DEFAULT_PORT,
        CONF_ENCRYPTION_KEY: "new_key",
    }
    assert mock_config_entry.data == expected_data


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_encryption_key_removed(
    hass: HomeAssistant, mock_satel: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test reconfigure flow when encryption key is explicitly removed."""
    # Start with config that has encryption key
    mock_config_entry.add_to_hass(hass)

    result = await _start_reconfigure(hass, mock_config_entry)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "connection"

    # Explicitly set encryption key to None (empty string in UI)
    user_input = {
        CONF_HOST: "192.168.0.2",
        CONF_PORT: DEFAULT_PORT,
    }

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    expected_data = {
        CONF_HOST: "192.168.0.2",
        CONF_PORT: DEFAULT_PORT,
        CONF_ENCRYPTION_KEY: None,
    }
    assert mock_config_entry.data == expected_data
