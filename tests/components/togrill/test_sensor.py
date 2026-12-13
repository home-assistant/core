"""Test sensors for ToGrill integration."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch

from habluetooth import BluetoothServiceInfoBleak
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info
from syrupy.assertion import SnapshotAssertion
from togrill_bluetooth.estimator import Estimate, Phase
from togrill_bluetooth.packets import (
    AlarmType,
    PacketA0Notify,
    PacketA1Notify,
    PacketA8Notify,
)

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import TOGRILL_SERVICE_INFO, setup_entry


def patch_async_ble_device_from_address(
    return_value: BluetoothServiceInfoBleak | None = None,
):
    """Patch async_ble_device_from_address to return a mock."""
    return patch(
        "homeassistant.components.bluetooth.async_ble_device_from_address",
        return_value=return_value,
    )


@pytest.mark.parametrize(
    "packets",
    [
        pytest.param([], id="no_data"),
        pytest.param(
            [
                PacketA0Notify(
                    battery=45,
                    version_major=1,
                    version_minor=5,
                    function_type=1,
                    probe_count=2,
                    ambient=False,
                    alarm_interval=5,
                    alarm_sound=True,
                )
            ],
            id="battery",
        ),
        pytest.param([PacketA1Notify([10, None])], id="temp_data"),
        pytest.param([PacketA1Notify([10])], id="temp_data_missing_probe"),
    ],
)
async def test_setup(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_entry: MockConfigEntry,
    mock_client: Mock,
    packets,
) -> None:
    """Test the sensors."""

    inject_bluetooth_service_info(hass, TOGRILL_SERVICE_INFO)

    await setup_entry(hass, mock_entry, [Platform.SENSOR])

    for packet in packets:
        mock_client.mocked_notify(packet)

    await snapshot_platform(hass, entity_registry, snapshot, mock_entry.entry_id)


@pytest.mark.parametrize(
    "packets",
    [
        pytest.param([], id="no_data"),
        pytest.param(
            [PacketA1Notify([10, 20, 25])],
            id="ambient_temp_data",
        ),
        pytest.param(
            [PacketA1Notify([10, None, 25])],
            id="ambient_temp_with_missing_probe",
        ),
        pytest.param(
            [PacketA1Notify([])],
            id="ambient_empty_temperatures",
        ),
        pytest.param(
            [PacketA1Notify([10, 20, None])],
            id="ambient_temp_none",
        ),
    ],
)
async def test_setup_with_ambient(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_entry_with_ambient: MockConfigEntry,
    mock_client: Mock,
    packets,
) -> None:
    """Test the sensors with ambient temperature sensor enabled."""

    inject_bluetooth_service_info(hass, TOGRILL_SERVICE_INFO)

    await setup_entry(hass, mock_entry_with_ambient, [Platform.SENSOR])

    for packet in packets:
        mock_client.mocked_notify(packet)

    await snapshot_platform(
        hass, entity_registry, snapshot, mock_entry_with_ambient.entry_id
    )


async def test_device_disconnected(
    hass: HomeAssistant,
    mock_entry: MockConfigEntry,
    mock_client: Mock,
) -> None:
    """Test the switch set."""
    inject_bluetooth_service_info(hass, TOGRILL_SERVICE_INFO)

    await setup_entry(hass, mock_entry, [Platform.SENSOR])

    entity_id = "sensor.pro_05_battery"

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "0"

    with patch_async_ble_device_from_address():
        mock_client.mocked_disconnected_callback()
        await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "unavailable"


async def test_device_discovered(
    hass: HomeAssistant,
    mock_entry: MockConfigEntry,
    mock_client: Mock,
) -> None:
    """Test the switch set."""

    await setup_entry(hass, mock_entry, [Platform.SENSOR])

    entity_id = "sensor.pro_05_battery"

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "unavailable"

    inject_bluetooth_service_info(hass, TOGRILL_SERVICE_INFO)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "0"


async def test_ambient_sensor_not_created_without_config(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_entry: MockConfigEntry,
    mock_client: Mock,
) -> None:
    """Test ambient temperature sensor is not created when not configured."""
    inject_bluetooth_service_info(hass, TOGRILL_SERVICE_INFO)

    await setup_entry(hass, mock_entry, [Platform.SENSOR])

    entity_id = "sensor.pro_05_ambient_temperature"

    # Entity should not exist when CONF_HAS_AMBIENT is not set
    state = hass.states.get(entity_id)
    assert state is None

    # Verify it's not in the entity registry
    entry = entity_registry.async_get(entity_id)
    assert entry is None


@pytest.mark.parametrize(
    ("temperature", "target", "expected_phase", "expected_done"),
    [
        pytest.param(
            lambda seconds: 20 + seconds / 60,
            50.0,
            "heating",
            datetime(2026, 1, 1, 12, 30, tzinfo=UTC),
            id="heating_with_target",
        ),
        pytest.param(
            lambda seconds: 20 + seconds / 60,
            None,
            "heating",
            None,
            id="heating_without_target",
        ),
        pytest.param(
            lambda seconds: 21.0,
            50.0,
            "steady",
            None,
            id="steady",
        ),
    ],
)
async def test_estimate(
    hass: HomeAssistant,
    mock_entry: MockConfigEntry,
    mock_client: Mock,
    temperature: Callable[[float], float],
    target: float | None,
    expected_phase: str,
    expected_done: datetime | None,
) -> None:
    """Test the estimate sensors follow the probe temperature."""
    inject_bluetooth_service_info(hass, TOGRILL_SERVICE_INFO)
    await setup_entry(hass, mock_entry, [Platform.SENSOR])

    start = dt_util.parse_datetime("2026-01-01T12:00:00+00:00")

    mock_client.mocked_notify(
        PacketA0Notify(
            battery=100,
            version_major=1,
            version_minor=0,
            function_type=0,
            probe_count=2,
            ambient=False,
            alarm_interval=5,
            alarm_sound=True,
        )
    )
    mock_client.mocked_notify(
        PacketA8Notify(
            probe=1,
            alarm_type=AlarmType.TEMPERATURE_TARGET if target else None,
            temperature_1=target,
        )
    )
    with patch("homeassistant.components.togrill.coordinator.dt_util.utcnow") as utcnow:
        for seconds in range(0, 1200, 10):
            utcnow.return_value = start + timedelta(seconds=seconds)
            mock_client.mocked_notify(PacketA1Notify([temperature(seconds), None]))
    await hass.async_block_till_done()

    state = hass.states.get("sensor.pro_05_probe_1_cook_phase")
    assert state
    assert state.state == expected_phase

    state = hass.states.get("sensor.pro_05_probe_1_estimated_done")
    assert state
    if expected_done is None:
        assert state.state == "unknown"
    else:
        done = dt_util.parse_datetime(state.state)
        assert done
        assert abs(done - expected_done) <= timedelta(seconds=1)

    state = hass.states.get("sensor.pro_05_probe_2_cook_phase")
    assert state
    assert state.state == "unknown"


@pytest.mark.parametrize(
    ("offsets", "expected"),
    [
        pytest.param([0, 50, -50, 40, -40], "12:30:00", id="jitter_kept"),
        pytest.param([0, 60, -60], "12:30:00", id="exactly_one_minute_kept"),
        pytest.param([0, 61], "12:31:01", id="more_than_one_minute_updates"),
        pytest.param([0, 20, 40, 60], "12:30:00", id="slow_drift_kept"),
        pytest.param([0, 20, 40, 60, 80], "12:31:20", id="slow_drift_updates"),
        pytest.param([0, None], "unknown", id="unknown_updates"),
        pytest.param([0, None, 30], "12:30:30", id="known_again_updates"),
    ],
)
async def test_estimated_done_hysteresis(
    hass: HomeAssistant,
    mock_entry: MockConfigEntry,
    mock_client: Mock,
    offsets: list[int | None],
    expected: str,
) -> None:
    """Test estimated done only changes when it moves more than a minute."""
    inject_bluetooth_service_info(hass, TOGRILL_SERVICE_INFO)
    with patch(
        "homeassistant.components.togrill.coordinator.DeviceEstimator", autospec=True
    ) as estimator:
        estimator.return_value.estimate.return_value = None
        await setup_entry(hass, mock_entry, [Platform.SENSOR])

    done = dt_util.parse_datetime("2026-01-01T12:30:00+00:00")
    for offset in offsets:
        estimator.return_value.estimate.return_value = Estimate(
            phase=Phase.HEATING,
            temperature=40.0,
            rate=1.0,
            remaining=None,
            done=None if offset is None else done + timedelta(seconds=offset),
            ambient=None,
        )
        mock_client.mocked_notify(PacketA1Notify([40.0, None]))
    await hass.async_block_till_done()

    state = hass.states.get("sensor.pro_05_probe_1_estimated_done")
    assert state
    assert state.state == (
        expected if expected == "unknown" else f"2026-01-01T{expected}+00:00"
    )
