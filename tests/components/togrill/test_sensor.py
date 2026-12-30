"""Test sensors for ToGrill integration."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch

from bleak.exc import BleakError
from freezegun import freeze_time
from habluetooth import BluetoothServiceInfoBleak
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info
from syrupy.assertion import SnapshotAssertion
from togrill_bluetooth.estimator import Estimate, Phase
from togrill_bluetooth.packets import (
    AlarmType,
    PacketA0Notify,
    PacketA1Notify,
    PacketA8Notify,
    PacketACNotify,
    WirelessProbe,
)

from homeassistant.components.togrill.coordinator import SCAN_INTERVAL
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import REQUEST_REFRESH_DEFAULT_COOLDOWN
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


@pytest.mark.parametrize(
    "disconnect_error",
    [
        pytest.param(None, id="disconnected"),
        pytest.param(BleakError("Some error"), id="disconnect_failed"),
    ],
)
async def test_device_not_responding(
    hass: HomeAssistant,
    mock_entry: MockConfigEntry,
    mock_client: Mock,
    mock_client_class: Mock,
    disconnect_error: Exception | None,
) -> None:
    """Test that a device that stops responding is connected to again."""
    inject_bluetooth_service_info(hass, TOGRILL_SERVICE_INFO)

    await setup_entry(hass, mock_entry, [Platform.SENSOR])

    entity_id = "sensor.pro_05_battery"

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "0"

    mock_client.write.side_effect = TimeoutError
    mock_client.disconnect.side_effect = disconnect_error

    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNAVAILABLE
    mock_client.disconnect.assert_awaited_once()

    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=REQUEST_REFRESH_DEFAULT_COOLDOWN)
    )
    await hass.async_block_till_done()
    assert mock_client_class.connect.await_count == 1

    mock_client.write.side_effect = None
    mock_client.disconnect.side_effect = None

    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "0"
    assert mock_client_class.connect.await_count == 2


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


DONE = datetime(2026, 1, 1, 12, 30, tzinfo=UTC)


async def _cook(
    hass: HomeAssistant,
    mock_client: Mock,
    temperature: Callable[[float], float],
    target: float | None,
) -> None:
    """Feed 20 minutes of probe 1 temperatures, starting at 12:00."""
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
            alarm_type=AlarmType.TEMPERATURE_TARGET,
            temperature_1=target,
        )
    )
    # Frozen only after setup, a frozen clock breaks the Bluetooth connection
    with freeze_time(datetime(2026, 1, 1, 12, 0, tzinfo=UTC)) as frozen:
        for seconds in range(0, 1200, 10):
            mock_client.mocked_notify(PacketA1Notify([temperature(seconds), None]))
            frozen.tick(timedelta(seconds=10))
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("temperature", "target", "expected_phase"),
    [
        pytest.param(
            lambda seconds: 20 + seconds / 60, 50.0, "heating", id="heating_with_target"
        ),
        pytest.param(
            lambda seconds: 20 + seconds / 60,
            None,
            "heating",
            id="heating_without_target",
        ),
        pytest.param(lambda seconds: 21.0, 50.0, "steady", id="steady"),
    ],
)
async def test_cook_phase(
    hass: HomeAssistant,
    mock_entry: MockConfigEntry,
    mock_client: Mock,
    temperature: Callable[[float], float],
    target: float | None,
    expected_phase: str,
) -> None:
    """Test the cook phase follows the probe temperature."""
    inject_bluetooth_service_info(hass, TOGRILL_SERVICE_INFO)
    await setup_entry(hass, mock_entry, [Platform.SENSOR])

    await _cook(hass, mock_client, temperature, target)

    state = hass.states.get("sensor.pro_05_probe_1_cook_phase")
    assert state
    assert state.state == expected_phase

    state = hass.states.get("sensor.pro_05_probe_2_cook_phase")
    assert state
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("packets", "expected"),
    [
        pytest.param([], "28.0", id="ac_only"),
        pytest.param([PacketA1Notify([10.0, None])], "10.0", id="a1_first"),
        pytest.param([PacketA1Notify([None, None])], "28.0", id="a1_none"),
        pytest.param([PacketA1Notify([])], "28.0", id="a1_missing_probe"),
    ],
)
async def test_wireless_temperature(
    hass: HomeAssistant,
    mock_entry: MockConfigEntry,
    mock_client: Mock,
    packets: list[PacketA1Notify],
    expected: str,
) -> None:
    """Test probe temperatures from a wireless base."""
    inject_bluetooth_service_info(hass, TOGRILL_SERVICE_INFO)
    await setup_entry(hass, mock_entry, [Platform.SENSOR])

    for packet in packets:
        mock_client.mocked_notify(packet)
    mock_client.mocked_notify(
        PacketACNotify(
            probes=[
                WirelessProbe(
                    probe=1,
                    temperature=28.0,
                    ambient=None,
                    battery=96,
                    chip_temperature=30,
                )
            ]
        )
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.pro_05_probe_1_temperature")
    assert state
    assert state.state == expected

    state = hass.states.get("sensor.pro_05_probe_2_temperature")
    assert state
    assert state.state == STATE_UNAVAILABLE


async def test_cook_phase_collecting(
    hass: HomeAssistant,
    mock_entry: MockConfigEntry,
    mock_client: Mock,
) -> None:
    """Test the cook phase while there is too little history for an estimate."""
    inject_bluetooth_service_info(hass, TOGRILL_SERVICE_INFO)
    await setup_entry(hass, mock_entry, [Platform.SENSOR])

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
    mock_client.mocked_notify(PacketA1Notify([20.0, None]))
    await hass.async_block_till_done()

    state = hass.states.get("sensor.pro_05_probe_1_cook_phase")
    assert state
    assert state.state == "collecting"


async def test_estimated_done(
    hass: HomeAssistant,
    mock_entry: MockConfigEntry,
    mock_client: Mock,
) -> None:
    """Test the estimated done time of a probe heading for its target."""
    inject_bluetooth_service_info(hass, TOGRILL_SERVICE_INFO)
    await setup_entry(hass, mock_entry, [Platform.SENSOR])

    await _cook(hass, mock_client, lambda seconds: 20 + seconds / 60, 50.0)

    state = hass.states.get("sensor.pro_05_probe_1_estimated_done")
    assert state
    done = dt_util.parse_datetime(state.state)
    assert done
    assert abs(done - DONE) <= timedelta(seconds=1)


@pytest.mark.parametrize(
    ("temperature", "target"),
    [
        pytest.param(lambda seconds: 20 + seconds / 60, None, id="no_target"),
        pytest.param(lambda seconds: 21.0, 50.0, id="steady"),
    ],
)
async def test_estimated_done_unknown(
    hass: HomeAssistant,
    mock_entry: MockConfigEntry,
    mock_client: Mock,
    temperature: Callable[[float], float],
    target: float | None,
) -> None:
    """Test the estimated done time is unknown when it can not be estimated."""
    inject_bluetooth_service_info(hass, TOGRILL_SERVICE_INFO)
    await setup_entry(hass, mock_entry, [Platform.SENSOR])

    await _cook(hass, mock_client, temperature, target)

    state = hass.states.get("sensor.pro_05_probe_1_estimated_done")
    assert state
    assert state.state == STATE_UNKNOWN


def _done(seconds: int) -> datetime:
    return DONE + timedelta(seconds=seconds)


@pytest.mark.parametrize(
    ("dones", "expected"),
    [
        pytest.param(
            [_done(0), _done(50), _done(-50), _done(40), _done(-40)],
            "2026-01-01T12:30:00+00:00",
            id="jitter_kept",
        ),
        pytest.param(
            [_done(0), _done(60)], "2026-01-01T12:31:00+00:00", id="one_minute_updates"
        ),
        pytest.param(
            [_done(0), _done(20), _done(40)],
            "2026-01-01T12:30:00+00:00",
            id="slow_drift_kept",
        ),
        pytest.param(
            [_done(0), _done(20), _done(40), _done(60)],
            "2026-01-01T12:31:00+00:00",
            id="slow_drift_updates",
        ),
        pytest.param([_done(0), None], STATE_UNKNOWN, id="unknown_updates"),
        pytest.param(
            [_done(0), None, _done(30)],
            "2026-01-01T12:30:30+00:00",
            id="known_again_updates",
        ),
    ],
)
async def test_estimated_done_ignores_variance(
    hass: HomeAssistant,
    mock_entry: MockConfigEntry,
    mock_client: Mock,
    dones: list[datetime | None],
    expected: str,
) -> None:
    """Test estimated done only changes when it moves a minute or more."""
    inject_bluetooth_service_info(hass, TOGRILL_SERVICE_INFO)
    with patch(
        "homeassistant.components.togrill.coordinator.DeviceEstimator", autospec=True
    ) as estimator:
        estimator.return_value.estimate.return_value = None
        await setup_entry(hass, mock_entry, [Platform.SENSOR])

    for done in dones:
        estimator.return_value.estimate.return_value = Estimate(
            phase=Phase.HEATING,
            temperature=40.0,
            rate=1.0,
            remaining=None,
            done=done,
            ambient=None,
        )
        mock_client.mocked_notify(PacketA1Notify([40.0, None]))
    await hass.async_block_till_done()

    state = hass.states.get("sensor.pro_05_probe_1_estimated_done")
    assert state
    assert state.state == expected


async def test_estimated_done_restarts_without_estimate(
    hass: HomeAssistant,
    mock_entry: MockConfigEntry,
    mock_client: Mock,
) -> None:
    """Test a done time after no estimate at all is not held back."""
    inject_bluetooth_service_info(hass, TOGRILL_SERVICE_INFO)
    with patch(
        "homeassistant.components.togrill.coordinator.DeviceEstimator", autospec=True
    ) as estimator:
        estimator.return_value.estimate.return_value = None
        await setup_entry(hass, mock_entry, [Platform.SENSOR])

    estimates = [
        Estimate(
            phase=Phase.HEATING,
            temperature=40.0,
            rate=1.0,
            remaining=None,
            done=_done(0),
            ambient=None,
        ),
        None,
        Estimate(
            phase=Phase.HEATING,
            temperature=40.0,
            rate=1.0,
            remaining=None,
            done=_done(30),
            ambient=None,
        ),
    ]
    for estimate in estimates:
        estimator.return_value.estimate.return_value = estimate
        mock_client.mocked_notify(PacketA1Notify([40.0, None]))
    await hass.async_block_till_done()

    state = hass.states.get("sensor.pro_05_probe_1_estimated_done")
    assert state
    assert state.state == "2026-01-01T12:30:30+00:00"
