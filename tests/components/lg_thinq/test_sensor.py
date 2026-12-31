"""Tests for the LG Thinq sensor platform."""

from datetime import UTC, datetime, time, timedelta
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_json_object_fixture,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion
from thinqconnect import DeviceDeletedError, ThinQAPIErrorCodes

from homeassistant.components.lg_thinq.const import DOMAIN
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util.dt import utcnow

from . import setup_integration


@pytest.mark.parametrize("device_fixture", ["air_conditioner", "kimchi_refrigerator"])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.freeze_time(datetime(2024, 10, 10, tzinfo=UTC))
async def test_sensor_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    await hass.config.async_set_time_zone("UTC")
    with patch("homeassistant.components.lg_thinq.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("device_fixture", "energy_fixture", "energy_usage"),
    [
        ("air_conditioner", "yesterday", 100),
        ("air_conditioner", "this_month", 500),
        ("air_conditioner", "last_month", 700),
    ],
)
@pytest.mark.freeze_time(datetime(2024, 10, 9, 10, 0, tzinfo=UTC))
async def test_update_energy_entity(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    mock_thinq_api: AsyncMock,
    device_fixture: str,
    energy_fixture: str,
    energy_usage: int,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test update energy entity."""
    await hass.config.async_set_time_zone("UTC")
    with patch(
        "homeassistant.components.lg_thinq.sensor.random.randint", return_value=1
    ):
        await setup_integration(hass, mock_config_entry)

    entity_id = f"sensor.test_{device_fixture}_energy_{energy_fixture}"
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNKNOWN

    mock_thinq_api.async_get_device_energy_usage.return_value = (
        await async_load_json_object_fixture(
            hass, f"{device_fixture}/energy_{energy_fixture}.json", DOMAIN
        )
    )
    freezer.move_to(datetime.combine(utcnow() + timedelta(days=1), time(1, 1)))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert float(state.state) == energy_usage


@pytest.mark.parametrize("device_fixture", ["air_conditioner"])
@pytest.mark.freeze_time(datetime(2024, 10, 9, 10, 0, tzinfo=UTC))
async def test_energy_today_updates_hourly(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    mock_thinq_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that energy_today sensor updates every hour, not once per day."""
    await hass.config.async_set_time_zone("UTC")
    await setup_integration(hass, mock_config_entry)

    entity_id = "sensor.test_air_conditioner_energy_today"
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNKNOWN

    mock_thinq_api.async_get_device_energy_usage.return_value = (
        await async_load_json_object_fixture(
            hass, "air_conditioner/energy_today.json", DOMAIN
        )
    )

    # Advance by 1 hour — should trigger the hourly update
    freezer.move_to(datetime(2024, 10, 9, 11, 0, tzinfo=UTC))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert float(state.state) == 150.0  # 80 + 70 from fixture


@pytest.mark.parametrize("device_fixture", ["air_conditioner"])
@pytest.mark.freeze_time(datetime(2024, 10, 9, 10, 0, tzinfo=UTC))
async def test_energy_today_last_reset_set_on_first_fetch(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    mock_thinq_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test last_reset is set to midnight of the fetched day after first successful fetch."""
    await hass.config.async_set_time_zone("UTC")
    await setup_integration(hass, mock_config_entry)

    entity_id = "sensor.test_air_conditioner_energy_today"
    state = hass.states.get(entity_id)
    assert state.attributes.get("last_reset") is None

    mock_thinq_api.async_get_device_energy_usage.return_value = (
        await async_load_json_object_fixture(
            hass, "air_conditioner/energy_today.json", DOMAIN
        )
    )

    freezer.move_to(datetime(2024, 10, 9, 11, 0, tzinfo=UTC))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert float(state.state) == 150.0
    # last_reset is set to midnight of the *fetched* day, not the current clock time;
    # HA serialises datetime attributes to ISO-8601 strings in the state dict.
    assert state.attributes.get("last_reset") == "2024-10-09T00:00:00+00:00"


@pytest.mark.parametrize("device_fixture", ["air_conditioner"])
@pytest.mark.freeze_time(datetime(2024, 10, 9, 23, 30, tzinfo=UTC))
async def test_energy_today_last_reset_advances_on_new_day_fetch(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    mock_thinq_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test last_reset advances to the new day's midnight only when its data is fetched."""
    await hass.config.async_set_time_zone("UTC")
    await setup_integration(hass, mock_config_entry)

    entity_id = "sensor.test_air_conditioner_energy_today"

    mock_thinq_api.async_get_device_energy_usage.return_value = (
        await async_load_json_object_fixture(
            hass, "air_conditioner/energy_today.json", DOMAIN
        )
    )

    # At 00:30 Oct 10, start_date_fn(local_now) resolves to Oct 10, so the
    # hourly update fetches Oct 10 data and advances last_reset to Oct 10 midnight.
    freezer.move_to(datetime(2024, 10, 10, 0, 30, tzinfo=UTC))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.attributes.get("last_reset") == "2024-10-10T00:00:00+00:00"


@pytest.mark.parametrize("device_fixture", ["air_conditioner"])
@pytest.mark.freeze_time(datetime(2024, 10, 9, 10, 0, tzinfo=UTC))
async def test_deleted_device_on_energy_fetch_reloads_and_recovers(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    mock_thinq_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a deleted device on energy fetch reloads once and recovers."""
    await hass.config.async_set_time_zone("UTC")
    mock_thinq_api.async_get_device_energy_usage.return_value = (
        await async_load_json_object_fixture(
            hass, "air_conditioner/energy_today.json", DOMAIN
        )
    )
    await setup_integration(hass, mock_config_entry)

    entity_id = "sensor.test_air_conditioner_humidity"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE

    # The energy sensors hold a fetched value, which normally keeps them
    # available even when the coordinator update fails.
    energy_entity_id = "sensor.test_air_conditioner_energy_today"
    state = hass.states.get(energy_entity_id)
    assert state is not None
    assert float(state.state) == 150.0

    mock_thinq_api.async_get_device_energy_usage.side_effect = DeviceDeletedError(
        code=ThinQAPIErrorCodes.ALREADY_DEVICE_DELETED,
        message="Already device deleted",
        headers={},
    )

    with patch.object(
        hass.config_entries, "async_schedule_reload"
    ) as mock_schedule_reload:
        freezer.move_to(datetime(2024, 10, 9, 11, 0, tzinfo=UTC))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == STATE_UNAVAILABLE
        # The energy sensors themselves must not keep showing the stale
        # fetched value as available.
        for energy_id in (
            energy_entity_id,
            "sensor.test_air_conditioner_energy_this_month",
        ):
            state = hass.states.get(energy_id)
            assert state is not None
            assert state.state == STATE_UNAVAILABLE
        assert "Failed to fetch energy usage data" in caplog.text
        mock_schedule_reload.assert_called_once_with(mock_config_entry.entry_id)

        # The next hourly energy fetch must not schedule another reload.
        freezer.move_to(datetime(2024, 10, 9, 12, 0, tzinfo=UTC))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        mock_schedule_reload.assert_called_once_with(mock_config_entry.entry_id)

        # The device is back: a successful energy fetch clears the
        # deleted flag, so the energy sensors show their fetched value
        # as available again instead of staying unavailable.
        mock_thinq_api.async_get_device_energy_usage.side_effect = None
        freezer.move_to(datetime(2024, 10, 9, 13, 0, tzinfo=UTC))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        coordinator = next(iter(mock_config_entry.runtime_data.coordinators.values()))
        assert coordinator.device_deleted is False
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state != STATE_UNAVAILABLE
        for energy_id in (
            energy_entity_id,
            "sensor.test_air_conditioner_energy_this_month",
        ):
            state = hass.states.get(energy_id)
            assert state is not None
            assert state.state != STATE_UNAVAILABLE
        state = hass.states.get(energy_entity_id)
        assert state is not None
        assert float(state.state) == 150.0
