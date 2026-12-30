"""Tests for the LG Thinq sensor platform."""

import asyncio
from datetime import UTC, datetime, time, timedelta
from typing import Any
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

from homeassistant.components.homeassistant import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    HomeAssistantService,
)
from homeassistant.components.lg_thinq.const import DOMAIN
from homeassistant.const import STATE_UNKNOWN, CommonServiceArgument, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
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


@pytest.fixture
async def energy_api(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    mock_thinq_api: AsyncMock,
) -> AsyncMock:
    """Set up the integration and return the energy usage API mock."""
    await hass.config.async_set_time_zone("UTC")
    await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    await setup_integration(hass, mock_config_entry)
    mock_thinq_api.async_get_device_energy_usage.reset_mock()
    return mock_thinq_api.async_get_device_energy_usage


class HeldEnergyApi:
    """Hold energy usage responses until released."""

    def __init__(self, energy_api: AsyncMock) -> None:
        """Hold the responses of the energy usage API mock."""
        self._started = asyncio.Semaphore(0)
        self._release = asyncio.Event()
        self._response = energy_api.return_value
        energy_api.side_effect = self._respond

    async def _respond(self, *args: str) -> dict[str, Any]:
        self._started.release()
        await self._release.wait()
        return self._response

    async def wait_for_request(self) -> None:
        """Wait until the next request is in progress."""
        await self._started.acquire()

    def release(self) -> None:
        """Let all requests finish."""
        self._release.set()


@pytest.fixture
def held_energy_api(energy_api: AsyncMock) -> HeldEnergyApi:
    """Return the energy usage API mock with its responses held."""
    return HeldEnergyApi(energy_api)


async def _update_energy_today(hass: HomeAssistant) -> None:
    """Manually update the energy today sensor."""
    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {
            CommonServiceArgument.ENTITY_ID: "sensor.test_air_conditioner_energy_today",
        },
        blocking=True,
    )


@pytest.mark.parametrize("device_fixture", ["air_conditioner"])
@pytest.mark.freeze_time(datetime(2024, 10, 9, 10, 0, tzinfo=UTC))
async def test_energy_manual_update_does_not_stack_timers(
    hass: HomeAssistant,
    energy_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test manual updates replace the scheduled energy update."""
    for _ in range(3):
        await _update_energy_today(hass)
    energy_api.reset_mock()

    freezer.move_to(datetime(2024, 10, 9, 11, 0, tzinfo=UTC))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    energy_api.assert_called_once()


@pytest.mark.parametrize("device_fixture", ["air_conditioner"])
@pytest.mark.freeze_time(datetime(2024, 10, 9, 10, 0, tzinfo=UTC))
async def test_energy_scheduled_update_skipped_during_manual_update(
    hass: HomeAssistant,
    energy_api: AsyncMock,
    held_energy_api: HeldEnergyApi,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the scheduled energy update does not run during a manual update."""
    freezer.move_to(datetime(2024, 10, 9, 10, 30, tzinfo=UTC))
    manual_update = hass.async_create_task(_update_energy_today(hass))
    await held_energy_api.wait_for_request()

    freezer.move_to(datetime(2024, 10, 9, 11, 0, tzinfo=UTC))
    async_fire_time_changed(hass)
    held_energy_api.release()
    await manual_update
    await hass.async_block_till_done()

    energy_api.assert_called_once()


@pytest.mark.parametrize("device_fixture", ["air_conditioner"])
@pytest.mark.freeze_time(datetime(2024, 10, 9, 10, 0, tzinfo=UTC))
async def test_energy_manual_update_skipped_during_scheduled_update(
    hass: HomeAssistant,
    energy_api: AsyncMock,
    held_energy_api: HeldEnergyApi,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the manual energy update does not run during a scheduled update."""
    freezer.move_to(datetime(2024, 10, 9, 11, 0, tzinfo=UTC))
    async_fire_time_changed(hass)
    await held_energy_api.wait_for_request()

    manual_update = hass.async_create_task(_update_energy_today(hass))
    held_energy_api.release()
    await manual_update
    await hass.async_block_till_done()
    energy_api.assert_called_once()
    energy_api.reset_mock()

    freezer.move_to(datetime(2024, 10, 9, 12, 0, tzinfo=UTC))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    energy_api.assert_called_once()
