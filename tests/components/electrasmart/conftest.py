"""Common fixtures for the Electra Smart tests."""

from collections.abc import Callable
from functools import partial
from unittest.mock import AsyncMock, Mock, patch

from electrasmart.api import WriteResult
from electrasmart.device import ElectraAirConditioner, OperationMode
from electrasmart.device.const import Feature
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.electrasmart.const import (
    CONF_IMEI,
    CONF_PHONE_NUMBER,
    DOMAIN,
)
from homeassistant.const import CONF_TOKEN
from homeassistant.core import HomeAssistant

from . import ACCEPTED_ANSWER

MEASUREMENTS = {
    "WI_FI_RSSI": "-53",
    "I_ICT": "21",
    "O_OCT": "25",
    "I_BAD_ICT": "NORM",
    "I_BAD_RAT": "NORM",
}


def _mock_device(mac: str, name: str) -> Mock:
    """Return a mocked Electra AC device."""
    device = Mock(
        mac=mac,
        # The id the account knows the AC by, so a device built again for the
        # same unit is the same device to the library's registry.
        id=mac,
        model="Electra A/C",
        manufactor="Electra",
        serial_number="J4B60300391",
        fm_version="611V4-C20",
        hw_version="1.0",
        measurements=dict(MEASUREMENTS),
        features=[Feature.V_SWING, Feature.H_SWING],
        # No moment by default: the mode this device reports is one it was told
        # rather than one the cloud reported, which is what a mock stands in for
        # unless a test says otherwise.
        current_mode_at=None,
        is_disconnected=Mock(return_value=False),
        is_on=Mock(return_value=False),
        is_horizontal_swing=Mock(return_value=False),
        is_vertical_swing=Mock(return_value=False),
        get_fan_speed=Mock(return_value=OperationMode.FAN_SPEED_AUTO),
        get_filter_clean_required=Mock(return_value=False),
        get_mode=Mock(return_value=OperationMode.MODE_COOL),
        get_last_mode=Mock(return_value=OperationMode.MODE_COOL),
        get_sensor_temperature=Mock(return_value=24),
        get_temperature=Mock(return_value=22),
        get_shabat_mode=Mock(return_value=False),
        turn_on=Mock(return_value=True),
        turn_off=Mock(return_value=None),
        set_fan_speed=Mock(return_value=None),
        set_horizontal_swing=Mock(return_value=None),
        set_mode=Mock(return_value=None),
        set_shabat_mode=Mock(return_value=None),
        set_temperature=Mock(return_value=None),
        set_vertical_swing=Mock(return_value=None),
    )
    # `name` is a reserved Mock kwarg, so it must be set after construction.
    device.name = name
    # The mode a legacy unit was last running in, kept by the library on the
    # device object; the entity restores it into here on setup.
    device.current_mode = OperationMode.MODE_COOL
    # The library reads the telemetry off the device object and this mock
    # carries it, so bind the library's own accessors to the mock: a test that
    # changes or drops a field then sees the getter follow it, and the real
    # decoding runs. The filter reminder is left as a plain mock: it reads the
    # OPER map through a private helper, and pyElectra's own tests cover that
    # decoding, including the unit that does not report the field.
    device.get_measurement_temperature = Mock(
        side_effect=partial(ElectraAirConditioner.get_measurement_temperature, device)
    )
    device.get_measurement_fault = Mock(
        side_effect=partial(ElectraAirConditioner.get_measurement_fault, device)
    )
    device.get_indoor_coil_sensor_fault = Mock(
        side_effect=partial(ElectraAirConditioner.get_indoor_coil_sensor_fault, device)
    )
    device.get_return_air_sensor_fault = Mock(
        side_effect=partial(ElectraAirConditioner.get_return_air_sensor_fault, device)
    )
    return device


@pytest.fixture(name="mock_device")
def mock_device_fixture() -> Mock:
    """Return a mocked Electra AC device."""
    return _mock_device("a8032ab12345", "Living Room")


@pytest.fixture(name="temperature")
def temperature_fixture(mock_device: Mock) -> dict[str, int]:
    """Return the target temperature the device object carries.

    The device object keeps its own state, so the getter and the setter share
    one value: a test reads and moves it through the dict.
    """
    value = {"value": 22}
    mock_device.get_temperature = Mock(side_effect=lambda: value["value"])
    mock_device.set_temperature = Mock(
        side_effect=lambda new_value: value.update(value=new_value)
    )
    return value


@pytest.fixture(name="device_factory")
def device_factory_fixture() -> Callable[[str, str], Mock]:
    """Return a factory for mocked Electra AC devices."""
    return _mock_device


@pytest.fixture(name="second_device")
def second_device_fixture() -> Mock:
    """Return a second mocked AC on the same account."""
    return _mock_device("a8032ab67890", "Bedroom")


@pytest.fixture(name="mock_api")
def mock_api_fixture(mock_device: Mock) -> Mock:
    """Return a mocked Electra API holding a single AC.

    The library is the one that says what became of a write and whether the
    state it serves has caught up with it, so the mock answers for both: a test
    that wants a write outstanding, or the API still serving the state from
    before one, points ``state_is_settled`` at it, and one that wants the answer
    a write brings gives ``settle`` its side effect.
    """
    return Mock(
        devices=[mock_device],
        fetch_devices=AsyncMock(),
        get_last_telemtry=AsyncMock(),
        settle=AsyncMock(return_value=None),
        settle_pending_writes=AsyncMock(),
        set_state=AsyncMock(return_value=WriteResult.from_response(ACCEPTED_ANSWER)),
        state_is_settled=Mock(return_value=True),
    )


@pytest.fixture(name="config_entry")
def mock_config_entry() -> MockConfigEntry:
    """Return a config entry for an Electra account."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id="0521234567",
        data={
            CONF_TOKEN: "token",
            CONF_IMEI: "2b950000024051000000000000000000",
            CONF_PHONE_NUMBER: "0521234567",
        },
    )


@pytest.fixture(name="setup_integration")
async def setup_integration(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Set up the integration with a single mocked AC.

    Takes the freezer so that the integration is set up with a frozen clock:
    the coordinator schedules its polls against the event loop's clock, so a
    test that freezes only after setup would see a first poll immediately.
    """
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
