"""Tests for WATERCryst update coordinators."""

from unittest.mock import AsyncMock

from pyocat import (
    WTCApiCancelledError,
    WTCApiDisabledError,
    WTCApiQuotaExceededError,
    WTCApiRequestError,
    WTCApiServerError,
    WTCApiTimeoutError,
    WTCApiUnauthorizedError,
    WTCApiValidationError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.watercryst.const import DOMAIN
from homeassistant.components.watercryst.coordinator import (
    DEVICE_INFO_POLLING_INTERVAL,
    MEASUREMENTS_POLLING_INTERVAL,
    STATE_POLLING_INTERVAL,
)
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .common import TriggerPollFunc
from .conftest import DEVICE_NAME, HW_VERSION, MODEL, MODEL_ID, SW_VERSION

MEASUREMENT_SENSORS = (
    "sensor.ha_device_water_temperature",
    "sensor.ha_device_pressure",
    "sensor.ha_device_volume_flow_rate",
    "sensor.ha_device_today_s_water_consumption",
    "sensor.ha_device_total_water_consumption",
    "sensor.ha_device_last_water_tap_volume",
    "sensor.ha_device_last_water_tap_duration",
)


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    "exception",
    [
        WTCApiDisabledError,
        WTCApiCancelledError,
        WTCApiQuotaExceededError,
        WTCApiRequestError,
        WTCApiServerError,
        WTCApiTimeoutError,
        WTCApiValidationError,
        WTCApiUnauthorizedError,
    ],
)
async def test_state_update_failed(
    hass: HomeAssistant,
    mock_api_client: AsyncMock,
    advance_time: TriggerPollFunc,
    exception: type[Exception],
) -> None:
    """Test all entity states unavailable on a failed state update."""
    mock_api_client.get_state.side_effect = exception()

    await advance_time(STATE_POLLING_INTERVAL)

    for state in hass.states.async_all():
        assert state is not None
        assert state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    "exception",
    [
        WTCApiDisabledError,
        WTCApiCancelledError,
        WTCApiQuotaExceededError,
        WTCApiRequestError,
        WTCApiServerError,
        WTCApiTimeoutError,
        WTCApiValidationError,
        WTCApiUnauthorizedError,
    ],
)
async def test_measurements_update_failed(
    hass: HomeAssistant,
    mock_api_client: AsyncMock,
    advance_time: TriggerPollFunc,
    exception: type[Exception],
) -> None:
    """Test failed state update because of an exception."""
    mock_api_client.get_measurements.side_effect = exception()

    await advance_time(MEASUREMENTS_POLLING_INTERVAL)

    for entity_id in MEASUREMENT_SENSORS:
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    "exception",
    [
        WTCApiDisabledError,
        WTCApiCancelledError,
        WTCApiQuotaExceededError,
        WTCApiRequestError,
        WTCApiServerError,
        WTCApiTimeoutError,
        WTCApiValidationError,
        WTCApiUnauthorizedError,
    ],
)
async def test_device_info_update_failed(
    mock_config_entry: MockConfigEntry,
    mock_api_client: AsyncMock,
    device_registry: dr.DeviceRegistry,
    advance_time: TriggerPollFunc,
    exception: type[Exception],
) -> None:
    """Test failing device info update."""
    mock_api_client.get_device_info.side_effect = exception()

    await advance_time(DEVICE_INFO_POLLING_INTERVAL)

    device = device_registry.async_get_device_by_identifier(
        identifier=(DOMAIN, mock_config_entry.unique_id),
        config_entry_id=mock_config_entry.entry_id,
    )

    assert device is not None
    assert device.name == DEVICE_NAME
    assert device.model_id == MODEL_ID
    assert device.model == MODEL
    assert device.sw_version == SW_VERSION
    assert device.hw_version == HW_VERSION
