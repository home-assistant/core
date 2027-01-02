"""Test compatibility with the BSB-LAN schedule API."""

from collections.abc import Callable
from datetime import time, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from bsblan import (
    BSBLAN,
    BSBLANConfig,
    BSBLANScheduleProbeError,
    BSBLANUnsupportedFeatureError,
    ScheduleDay,
    ScheduleSnapshot,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.bsblan.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr


@pytest.mark.parametrize("schedule_method", ["hot_water_schedule", "heating_schedule"])
@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(
            lambda snapshot: snapshot.model_copy(
                update={
                    "days": (
                        ScheduleDay(
                            weekday="monday",
                            parameter_id="1",
                            status="unavailable",
                            reason_code="missing",
                        ),
                        *snapshot.days[1:],
                    )
                }
            ),
            id="partial",
        ),
        pytest.param(
            lambda _: BSBLANScheduleProbeError("heating", 1, "probe"), id="probe"
        ),
    ],
)
async def test_schedule_retry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_bsblan: MagicMock,
    freezer: FrozenDateTimeFactory,
    schedule_method: str,
    failure: Callable[[ScheduleSnapshot], ScheduleSnapshot | Exception],
) -> None:
    """Retry transient discovery errors and incomplete observations."""
    method = getattr(mock_bsblan, schedule_method)
    complete: ScheduleSnapshot = method.return_value
    method.side_effect = [failure(complete), complete]
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    freezer.tick(delta=timedelta(minutes=5, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert method.await_count == 2


@pytest.mark.parametrize(
    "slots",
    [
        pytest.param(
            [
                {"start_time": time(6), "end_time": time(9)},
                {"start_time": time(8), "end_time": time(10)},
            ],
            id="overlapping",
        ),
        pytest.param(
            [{"start_time": time(6, 0, 1), "end_time": time(8)}],
            id="start-with-seconds",
        ),
        pytest.param(
            [{"start_time": time(6), "end_time": time(8, 0, 1)}],
            id="end-with-seconds",
        ),
    ],
)
async def test_invalid_schedule_is_rejected(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_bsblan: MagicMock,
    device_registry: dr.DeviceRegistry,
    slots: list[dict[str, time]],
) -> None:
    """Invalid schedule intervals are reported as a validation error."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "00:80:41:19:69:90-water-heater"), mock_config_entry.entry_id
    )
    assert device is not None
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "set_hot_water_schedule",
            {"device_id": device.id, "monday_slots": slots},
            blocking=True,
        )
    assert err.value.translation_key == "invalid_schedule"
    mock_bsblan.set_hot_water_schedule.assert_not_awaited()


async def test_clearing_schedule_is_unsupported(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_bsblan: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """The real library rejects clearing a day before sending any writes."""
    client = BSBLAN(BSBLANConfig(host="127.0.0.1"))
    mock_bsblan.set_hot_water_schedule.side_effect = client.set_hot_water_schedule
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "00:80:41:19:69:90-water-heater"), mock_config_entry.entry_id
    )
    assert device is not None
    with patch.object(client, "_request", new_callable=AsyncMock) as mock_request:
        with pytest.raises(HomeAssistantError) as err:
            await hass.services.async_call(
                DOMAIN,
                "set_hot_water_schedule",
                {"device_id": device.id, "monday_slots": []},
                blocking=True,
            )
        assert err.value.translation_key == "set_schedule_failed"
        assert isinstance(err.value.__cause__, BSBLANUnsupportedFeatureError)
        mock_request.assert_not_awaited()
