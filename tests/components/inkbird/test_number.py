"""Test the INKBIRD number platform."""

from collections.abc import Generator
from unittest.mock import ANY, AsyncMock, patch

from bleak.exc import BleakError
from inkbird_ble import DeviceKey, SensorUpdate, SensorValue
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info

from homeassistant.components.inkbird.const import CONF_DEVICE_TYPE, DOMAIN
from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from . import IAM_T1_SERVICE_INFO

ENTITY_ID = "number.iam_t1_ae7b_co2_calibration"


def _make_calibration_update(offset: int) -> SensorUpdate:
    key = DeviceKey(key="co2_calibration", device_id=None)
    return SensorUpdate(
        title=None,
        devices={},
        entity_values={
            key: SensorValue(
                device_key=key, name="Co2 Calibration", native_value=offset
            )
        },
    )


@pytest.fixture
def mock_set_calibration() -> Generator[AsyncMock]:
    """Mock an IAM-T1 with a CO2 calibration of -60 ppm."""
    device = "inkbird_ble.parser.INKBIRDBluetoothDeviceData"
    with (
        patch(f"{device}.async_poll", return_value=_make_calibration_update(-60)),
        patch(f"{device}.async_set_co2_calibration") as mock_set_calibration,
    ):
        yield mock_set_calibration


async def _setup_iam_t1(hass: HomeAssistant) -> None:
    """Set up an IAM-T1, which is polled once it is seen."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="62:00:A1:3C:AE:7B",
        data={CONF_DEVICE_TYPE: "IAM-T1"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    inject_bluetooth_service_info(hass, IAM_T1_SERVICE_INFO)
    await hass.async_block_till_done()


async def _set_value(hass: HomeAssistant, value: int) -> None:
    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: ENTITY_ID, NumberServiceArgument.VALUE: value},
        blocking=True,
    )


async def test_set_value(hass: HomeAssistant, mock_set_calibration: AsyncMock) -> None:
    """Test the number shows the IAM-T1's CO2 calibration and writes a new one."""
    await _setup_iam_t1(hass)
    assert hass.states.get(ENTITY_ID).state == "-60"

    mock_set_calibration.return_value = _make_calibration_update(25)
    await _set_value(hass, 25)

    mock_set_calibration.assert_awaited_once_with(ANY, 25)
    assert hass.states.get(ENTITY_ID).state == "25"


async def test_set_value_error(
    hass: HomeAssistant, mock_set_calibration: AsyncMock
) -> None:
    """Test a failed write raises a translated error and keeps the value."""
    await _setup_iam_t1(hass)

    mock_set_calibration.side_effect = BleakError("No confirmation")
    with pytest.raises(HomeAssistantError) as exc_info:
        await _set_value(hass, 25)

    assert exc_info.value.translation_key == "set_co2_calibration_failed"
    assert hass.states.get(ENTITY_ID).state == "-60"
