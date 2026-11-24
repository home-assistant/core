"""Test the alarm outputs, alarm inputs and holidays of a Hikvision device."""

import asyncio
from functools import partial
from typing import Any
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from pyhik.image import ImageWriteResult
from pyhik.isapi import (
    InputPort,
    ISAPIAuthError,
    ISAPIConnectionError,
    ISAPIError,
    ISAPINotSupportedError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.hikvision import (
    IMAGE_SETTINGS_RETRY_INTERVAL,
    async_retire_replaced_connection,
)
from homeassistant.components.hikvision.coordinator import (
    DEVICE_SCAN_INTERVAL,
    SCAN_INTERVAL,
    HikvisionDeviceCoordinator,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_PASSWORD,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.update_coordinator import UpdateFailed

from . import setup_integration
from .conftest import TEST_DEVICE_ID

OUTPUT_1 = "switch.front_camera_alarm_output_1"
OUTPUT_2 = "switch.front_camera_alarm_output_2"
INPUT_1 = "switch.front_camera_alarm_input_1_enabled"
INPUT_1_STATE = "binary_sensor.front_camera_alarm_input_1"
HOLIDAY = "switch.front_camera_christmas"


@pytest.fixture
def platforms() -> list[Platform]:
    """Return platforms to load during test."""
    return [Platform.SWITCH, Platform.BINARY_SENSOR]


async def _async_poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    freezer.tick(DEVICE_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


def _states(hass: HomeAssistant, *entity_ids: str) -> dict[str, str]:
    return {entity_id: hass.states.get(entity_id).state for entity_id in entity_ids}


@pytest.mark.usefixtures(
    "mock_hikcamera", "mock_image_settings", "mock_device_controls"
)
async def test_an_entity_for_each_control(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test each output, input and holiday gets its entities, in Controls."""
    await setup_integration(hass, mock_config_entry)

    assert _states(hass, OUTPUT_1, OUTPUT_2, INPUT_1, INPUT_1_STATE, HOLIDAY) == {
        OUTPUT_1: STATE_OFF,
        OUTPUT_2: STATE_ON,
        INPUT_1: STATE_ON,
        INPUT_1_STATE: STATE_OFF,
        HOLIDAY: STATE_OFF,
    }
    assert hass.states.get(OUTPUT_1).name == "Front Camera Alarm output 1"
    assert hass.states.get(INPUT_1).name == "Front Camera Alarm input 1 enabled"
    assert hass.states.get(INPUT_1_STATE).name == "Front Camera Alarm input 1"
    assert hass.states.get(HOLIDAY).name == "Front Camera Christmas"
    # Its dates, as the device gives them.
    attributes = hass.states.get(HOLIDAY).attributes
    assert (attributes["mode"], attributes["start"], attributes["end"]) == (
        "date",
        "2026-12-24",
        "2026-12-26",
    )
    device = device_registry.async_get_device_by_identifier(
        ("hikvision", TEST_DEVICE_ID), mock_config_entry.entry_id
    )
    assert device is not None
    for entity_id, key in (
        (OUTPUT_1, "alarm_output_1"),
        (OUTPUT_2, "alarm_output_2"),
        (INPUT_1, "alarm_input_1"),
        (INPUT_1_STATE, "alarm_input_state_1"),
        (HOLIDAY, "holiday_1"),
    ):
        entry = entity_registry.async_get(entity_id)
        assert entry is not None
        assert entry.unique_id == f"{TEST_DEVICE_ID}_{key}"
        # Controls, on the device itself.
        assert entry.entity_category is None
        assert entry.disabled_by is None
        assert entry.device_id == device.id


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
async def test_without_image_settings(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test a device without image settings still gets its controls.

    Its client stays open for them.
    """
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(OUTPUT_1).state == STATE_OFF
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    assert isinstance(coordinator, HikvisionDeviceCoordinator)
    mock_isapi_client.return_value.close.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_none_without_controls(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test a device without any of them gets none, and its client is closed."""
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.runtime_data.image_coordinators == []
    mock_isapi_client.return_value.close.assert_called_once()
    assert not hass.states.async_entity_ids(SWITCH_DOMAIN)


@pytest.mark.usefixtures(
    "mock_hikcamera", "mock_image_settings", "mock_device_controls"
)
@pytest.mark.parametrize(
    ("service", "entity_id", "method", "args", "state"),
    [
        (SwitchService.TURN_ON, OUTPUT_1, "set_output_active", ("1", True), STATE_ON),
        (
            SwitchService.TURN_OFF,
            OUTPUT_2,
            "set_output_active",
            ("2", False),
            STATE_OFF,
        ),
        (SwitchService.TURN_OFF, INPUT_1, "set_input_enabled", ("1", False), STATE_OFF),
        (SwitchService.TURN_ON, INPUT_1, "set_input_enabled", ("1", True), STATE_ON),
        (SwitchService.TURN_ON, HOLIDAY, "set_holiday_enabled", ("1", True), STATE_ON),
        (
            SwitchService.TURN_OFF,
            HOLIDAY,
            "set_holiday_enabled",
            ("1", False),
            STATE_OFF,
        ),
    ],
)
async def test_turn_on_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    service: str,
    entity_id: str,
    method: str,
    args: tuple[object, ...],
    state: str,
) -> None:
    """Test a switch sets its control, and shows it."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        SWITCH_DOMAIN, service, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    getattr(mock_isapi_client.return_value, method).assert_called_once_with(*args)
    assert hass.states.get(entity_id).state == state


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
async def test_a_pulse_output_goes_back_at_the_next_poll(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    device_controls: dict[str, dict[str, bool]],
) -> None:
    """Test an output the device turns back off by itself shows off again."""
    await setup_integration(hass, mock_config_entry)
    client = mock_isapi_client.return_value
    # The device pulses it: it is not active by the time it is read again.
    client.set_output_active.side_effect = None
    client.set_output_active.return_value = ImageWriteResult(True, 200, "ok")

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: OUTPUT_1},
        blocking=True,
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    # Read again after the write.
    assert hass.states.get(OUTPUT_1).state == STATE_OFF
    assert device_controls["outputs"]["1"] is False


@pytest.mark.usefixtures(
    "mock_hikcamera", "mock_image_settings", "mock_device_controls"
)
async def test_a_few_requests_a_minute(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test the controls are read once a minute, every state in one request.

    The input list gives whether each input raises alarms, and the outputs are
    listed once, when the entry is set up.
    """
    await setup_integration(hass, mock_config_entry)
    client = mock_isapi_client.return_value
    statuses = client.get_io_status.call_count
    polls = client.get_image_values.call_count

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert client.get_image_values.call_count == polls + 1
    assert client.get_io_status.call_count == statuses

    await _async_poll(hass, freezer)

    assert client.get_io_status.call_count == statuses + 1
    client.get_output_ports.assert_called_once()
    assert client.get_input_ports.call_count == 2
    assert client.get_holidays.call_count == 2
    client.get_output_active.assert_not_called()
    client.get_input_active.assert_not_called()
    client.get_input_enabled.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
async def test_a_list_got_empty_by_the_retry_sets_nothing_up_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test a list the retry gets with nothing in it does not reload the entry.

    The reload would restart the event stream for nothing.
    """
    read = mock_isapi_client.return_value.get_output_ports
    read.side_effect = ISAPIConnectionError("timeout")
    await setup_integration(hass, mock_config_entry)

    read.side_effect = None
    read.return_value = []
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        for _ in range(2):
            freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL)
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)

    reload.assert_not_called()
    # At setup, then once by the retry: not asked again once got.
    assert read.call_count == 2


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
@pytest.mark.parametrize(
    ("method", "entity_id"),
    [("get_input_ports", INPUT_1), ("get_holidays", HOLIDAY)],
    ids=["inputs", "holidays"],
)
async def test_a_list_the_device_refused_at_setup_is_not_polled(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    method: str,
    entity_id: str,
) -> None:
    """Test a list the device does not allow is not asked for at each poll.

    Nothing of it was kept to update. The other controls are still polled.
    """
    read = getattr(mock_isapi_client.return_value, method)
    read.side_effect = ISAPIAuthError("Insufficient permissions", 403, "lowPrivilege")
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(entity_id) is None
    asked = read.call_count

    await _async_poll(hass, freezer)

    assert read.call_count == asked
    assert hass.states.get(OUTPUT_2).state == STATE_ON


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_state_refused_when_first_read_one_by_one_is_not_asked_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    mock_device_controls: dict[str, dict[str, bool]],
) -> None:
    """Test the states read one by one only after the setup drop what is refused.

    The status list failed for now at setup, then turned out to be missing: the
    first read of each port decides, not the first poll.
    """
    client = mock_isapi_client.return_value
    client.get_io_status.side_effect = ISAPIError("busy", 503, "deviceBusy")
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(INPUT_1_STATE).state == STATE_UNAVAILABLE

    client.get_io_status.side_effect = ISAPINotSupportedError(
        "not supported", 403, "notSupport"
    )
    del mock_device_controls["input_states"]["1"]
    await _async_poll(hass, freezer)
    asked = client.get_input_active.call_count
    await _async_poll(hass, freezer)

    assert hass.states.get(INPUT_1_STATE).state == STATE_UNAVAILABLE
    assert client.get_input_active.call_count == asked
    assert hass.states.get(OUTPUT_2).state == STATE_ON


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
@pytest.mark.parametrize("status_list", [False])
async def test_a_setup_reads_no_more_ports_once_the_device_is_out_of_reach(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test the setup skips the port reads after a timeout, not the lists.

    Each port read would wait for its timeout, holding the client: the ports are
    unavailable until the next poll. Each list it gets is kept.
    """
    client = mock_isapi_client.return_value
    client.get_output_active.side_effect = ISAPIConnectionError("timeout")

    await setup_integration(hass, mock_config_entry)

    client.get_output_active.assert_called_once()
    client.get_input_active.assert_not_called()
    client.get_holidays.assert_called_once()
    assert hass.states.get(OUTPUT_1).state == STATE_UNAVAILABLE
    assert hass.states.get(HOLIDAY).state == STATE_OFF


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
async def test_an_enabled_flag_refused_at_its_first_read_is_not_asked_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test a setup out of reach leaves the first read of an input's flag to a poll.

    The device refusing it then is as at setup: not asked again every minute.
    """
    client = mock_isapi_client.return_value
    client.get_input_ports.side_effect = lambda proxy=False: [
        InputPort(id="1", name="Door")
    ]
    outputs = client.get_output_ports.side_effect
    client.get_output_ports.side_effect = ISAPIConnectionError("timeout")
    await setup_integration(hass, mock_config_entry)
    client.get_input_enabled.assert_not_called()
    client.get_output_ports.side_effect = outputs
    client.get_input_enabled.side_effect = ISAPINotSupportedError(
        "Not supported", 403, "notSupport"
    )

    for _ in range(2):
        await _async_poll(hass, freezer)

    client.get_input_enabled.assert_called_once()


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
async def test_an_input_whose_flag_is_refused_still_shows_its_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test an input listed without its flag, which the device refuses, has a sensor.

    Whether it is active is read apart: also the only control the device has.
    """
    client = mock_isapi_client.return_value
    client.get_input_ports.side_effect = lambda proxy=False: [
        InputPort(id="1", name="Input 1")
    ]
    client.get_output_ports.side_effect = lambda proxy=False: []
    client.get_holidays.side_effect = ISAPINotSupportedError(
        "Not supported", 403, "notSupport"
    )
    client.get_input_enabled.side_effect = ISAPINotSupportedError(
        "Not supported", 403, "notSupport"
    )

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(INPUT_1_STATE) is not None


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
async def test_a_side_without_ports_kept_reads_no_status_list(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test a device with only holidays does not poll the state of its ports.

    It has none: a status list that times out would stop the holidays too.
    """
    client = mock_isapi_client.return_value
    client.get_output_ports.side_effect = lambda proxy=False: []
    client.get_input_ports.side_effect = lambda proxy=False: []
    await setup_integration(hass, mock_config_entry)
    client.get_io_status.reset_mock()
    client.get_io_status.side_effect = ISAPIConnectionError("timeout")

    await _async_poll(hass, freezer)

    client.get_io_status.assert_not_called()
    assert hass.states.get(HOLIDAY).state == STATE_OFF


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
@pytest.mark.parametrize("status_list", [False])
async def test_a_poll_stops_reading_once_the_device_is_out_of_reach(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test the reads after one that did not reach the device are not sent.

    Each would wait for its timeout, holding the client. Its ports are kept, and
    read again by the next poll.
    """
    await setup_integration(hass, mock_config_entry)
    client = mock_isapi_client.return_value
    ports = client.get_input_ports.side_effect
    client.get_input_ports.side_effect = ISAPIConnectionError("timeout")
    for read in ("get_input_ports", "get_output_active", "get_holidays"):
        getattr(client, read).reset_mock()

    await _async_poll(hass, freezer)

    client.get_input_ports.assert_called_once()
    client.get_output_active.assert_not_called()
    client.get_holidays.assert_not_called()
    assert hass.states.get(OUTPUT_1).state == STATE_UNAVAILABLE

    client.get_input_ports.side_effect = ports
    await _async_poll(hass, freezer)

    assert _states(hass, OUTPUT_1, OUTPUT_2, INPUT_1_STATE) == {
        OUTPUT_1: STATE_OFF,
        OUTPUT_2: STATE_ON,
        INPUT_1_STATE: STATE_OFF,
    }


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
@pytest.mark.parametrize("status_list", [False])
async def test_each_port_is_read_without_a_status_list(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test a device without the status list is read port by port.

    It is not asked for the list again.
    """
    await setup_integration(hass, mock_config_entry)
    client = mock_isapi_client.return_value

    assert _states(hass, OUTPUT_1, OUTPUT_2, INPUT_1_STATE) == {
        OUTPUT_1: STATE_OFF,
        OUTPUT_2: STATE_ON,
        INPUT_1_STATE: STATE_OFF,
    }
    await _async_poll(hass, freezer)

    client.get_io_status.assert_called_once()
    assert client.get_output_active.call_count == 4
    assert client.get_input_active.call_count == 2


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
@pytest.mark.parametrize("status_list", [False])
@pytest.mark.parametrize(
    ("error", "kept"),
    [
        (ISAPINotSupportedError("not supported", 403, "notSupport"), False),
        (ISAPIAuthError("Insufficient permissions", 403, "lowPrivilege"), False),
        (ISAPIError("Request failed with status 500", 500, "deviceError"), True),
    ],
)
async def test_a_listed_output_the_device_refuses_gets_no_switch(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    error: ISAPIError,
    kept: bool,
) -> None:
    """Test a listed output whose first read is refused is left out, and not polled.

    One that only failed now keeps its switch, unavailable until it is read.
    """
    read = mock_isapi_client.return_value.get_output_active
    answer = read.side_effect

    def _read(asked: str) -> bool:
        if asked == "2":
            raise error
        return answer(asked)

    read.side_effect = _read
    # A new bound method at each lookup, as with the real client.
    type(mock_isapi_client.return_value).get_output_active = property(
        lambda _: partial(read)
    )
    await setup_integration(hass, mock_config_entry)
    asked = [call.args[0] for call in read.call_args_list].count("2")

    await _async_poll(hass, freezer)

    state = hass.states.get(OUTPUT_2)
    if kept:
        assert state is not None
        assert state.state == STATE_UNAVAILABLE
        assert [call.args[0] for call in read.call_args_list].count("2") == asked + 1
    else:
        assert state is None
        assert [call.args[0] for call in read.call_args_list].count("2") == asked
    assert not hass.config_entries.flow.async_progress()


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
@pytest.mark.parametrize("status_list", [False])
@pytest.mark.parametrize(
    ("error", "kept"),
    [
        (ISAPINotSupportedError("not supported", 403, "notSupport"), False),
        (ISAPIAuthError("Insufficient permissions", 403, "lowPrivilege"), False),
        (ISAPIError("Request failed with status 500", 500, "deviceError"), True),
    ],
)
async def test_an_input_whose_signal_the_device_refuses_keeps_its_switch(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    error: ISAPIError,
    kept: bool,
) -> None:
    """Test an input whose signal is refused at its first read gets no sensor.

    Its switch stays, and its signal is not asked again. One that only failed now
    keeps its sensor, unavailable until it is read.
    """
    read = mock_isapi_client.return_value.get_input_active
    read.side_effect = error
    await setup_integration(hass, mock_config_entry)
    asked = read.call_count

    await _async_poll(hass, freezer)

    assert hass.states.get(INPUT_1).state == STATE_ON
    state = hass.states.get(INPUT_1_STATE)
    if kept:
        assert state is not None
        assert state.state == STATE_UNAVAILABLE
        assert read.call_count == asked + 1
    else:
        assert state is None
        assert read.call_count == asked
    assert not hass.config_entries.flow.async_progress()


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
@pytest.mark.parametrize(
    ("error", "state", "asked_again"),
    [
        pytest.param(
            ISAPINotSupportedError("not supported", 403, "notSupport"),
            None,
            0,
            id="refused",
        ),
        pytest.param(
            ISAPIError("Request failed with status 500", 500, "deviceError"),
            STATE_UNAVAILABLE,
            1,
            id="not_answered",
        ),
    ],
)
async def test_an_input_list_without_the_flag_is_read_port_by_port(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    error: ISAPIError,
    state: str | None,
    asked_again: int,
) -> None:
    """Test an input the list does not say is enabled is read by itself.

    One the device refuses gets no switch, and is not asked again at the next
    poll. One it did not answer is unavailable, and asked again.
    """
    client = mock_isapi_client.return_value
    client.get_input_ports.side_effect = lambda proxy=False: [
        InputPort(id="1", name="Door"),
        InputPort(id="2", name="Window"),
    ]
    read = client.get_input_enabled.side_effect
    asked: list[str] = []

    def _read(port: str) -> bool:
        asked.append(port)
        if port == "2":
            raise error
        return read(port)

    client.get_input_enabled.side_effect = _read
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(INPUT_1).state == STATE_ON
    found = hass.states.get("switch.front_camera_alarm_input_2_enabled")
    assert getattr(found, "state", None) == state

    asked.clear()
    await _async_poll(hass, freezer)

    assert asked.count("1") == 1
    assert asked.count("2") == asked_again


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
async def test_follows_the_device(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    device_controls: dict[str, dict[str, bool]],
) -> None:
    """Test a change made on the device shows at the next poll."""
    await setup_integration(hass, mock_config_entry)

    device_controls["holidays"]["1"] = True
    device_controls["inputs"]["1"] = False
    device_controls["input_states"]["1"] = True
    device_controls["outputs"]["1"] = True
    await _async_poll(hass, freezer)

    assert _states(hass, HOLIDAY, INPUT_1, INPUT_1_STATE, OUTPUT_1) == {
        HOLIDAY: STATE_ON,
        INPUT_1: STATE_OFF,
        INPUT_1_STATE: STATE_ON,
        OUTPUT_1: STATE_ON,
    }


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
@pytest.mark.parametrize(
    "error",
    [
        ISAPIError("busy", 503),
        ISAPINotSupportedError("busy", 503, "serviceUnavailable"),
    ],
)
async def test_ports_are_kept_while_the_status_list_cannot_be_read(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    error: ISAPIError,
) -> None:
    """Test the ports of a device busy at setup are not read one by one.

    Whether it has the status list is not known yet: it may refuse the ports one by
    one, which would leave them without entities for good.
    """
    client = mock_isapi_client.return_value
    status = client.get_io_status.side_effect
    client.get_io_status.side_effect = error
    client.get_output_active.side_effect = ISAPIAuthError("Not allowed", 403)
    client.get_input_active.side_effect = ISAPIAuthError("Not allowed", 403)
    await setup_integration(hass, mock_config_entry)

    assert _states(hass, OUTPUT_1, INPUT_1_STATE) == {
        OUTPUT_1: STATE_UNAVAILABLE,
        INPUT_1_STATE: STATE_UNAVAILABLE,
    }
    client.get_output_active.assert_not_called()

    client.get_io_status.side_effect = status
    await _async_poll(hass, freezer)

    assert _states(hass, OUTPUT_1, INPUT_1_STATE) == {
        OUTPUT_1: STATE_OFF,
        INPUT_1_STATE: STATE_OFF,
    }


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
async def test_unavailable_while_it_cannot_be_read(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test what cannot be read now is unavailable, and comes back.

    Without the states, the inputs' flags and the holidays are still shown.
    """
    await setup_integration(hass, mock_config_entry)
    client = mock_isapi_client.return_value
    status = client.get_io_status.side_effect
    client.get_io_status.side_effect = ISAPIError("busy", 503)

    await _async_poll(hass, freezer)

    assert _states(hass, OUTPUT_1, INPUT_1_STATE, INPUT_1, HOLIDAY) == {
        OUTPUT_1: STATE_UNAVAILABLE,
        INPUT_1_STATE: STATE_UNAVAILABLE,
        INPUT_1: STATE_ON,
        HOLIDAY: STATE_OFF,
    }

    client.get_io_status.side_effect = status
    await _async_poll(hass, freezer)

    assert hass.states.get(OUTPUT_1).state == STATE_OFF


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
async def test_retired_device_controls_ask_for_a_restart_not_for_image_settings(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the device controls of a retired connection say what applies to them.

    Saved while an unload failed: every entity waits for a restart, and a device
    may have no image settings to speak of.
    """
    await setup_integration(hass, mock_config_entry)
    device = mock_config_entry.runtime_data.image_coordinators[-1]
    assert isinstance(device, HikvisionDeviceCoordinator)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={**mock_config_entry.data, CONF_PASSWORD: "new-password"},
    )

    assert await async_retire_replaced_connection(hass, mock_config_entry)
    await hass.async_block_till_done()

    assert isinstance(device.last_exception, UpdateFailed)
    assert device.last_exception.translation_key == "restart_required"
    assert hass.states.get(OUTPUT_1).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
@pytest.mark.parametrize(
    "error",
    [ISAPIConnectionError("Out of reach"), ISAPIError("busy", 503)],
    ids=["out_of_reach", "busy"],
)
async def test_a_poll_the_device_answers_nothing_of_fails(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    error: ISAPIError,
) -> None:
    """Test a device that answers no read is reported, and comes back."""
    await setup_integration(hass, mock_config_entry)
    device = mock_config_entry.runtime_data.image_coordinators[-1]
    assert isinstance(device, HikvisionDeviceCoordinator)
    client = mock_isapi_client.return_value
    reads = (
        "get_input_ports",
        "get_input_enabled",
        "get_io_status",
        "get_output_active",
        "get_input_active",
        "get_holidays",
    )
    working = {read: getattr(client, read).side_effect for read in reads}
    for read in reads:
        getattr(client, read).side_effect = error

    await _async_poll(hass, freezer)

    assert not device.last_update_success
    assert isinstance(device.last_exception, UpdateFailed)
    assert device.last_exception.translation_key == "device_controls_update_failed"
    assert set(_states(hass, OUTPUT_1, INPUT_1, INPUT_1_STATE, HOLIDAY).values()) == {
        STATE_UNAVAILABLE
    }

    for read, side_effect in working.items():
        getattr(client, read).side_effect = side_effect
    await _async_poll(hass, freezer)

    assert device.last_update_success
    assert hass.states.get(INPUT_1).state == STATE_ON


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
@pytest.mark.parametrize(
    "answer",
    [
        ISAPINotSupportedError("not supported", 403, "notSupport"),
        ISAPIAuthError("not allowed", 403),
    ],
    ids=["not_supported", "not_allowed"],
)
async def test_a_poll_the_device_answers_in_part_works(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    answer: ISAPIError,
) -> None:
    """Test a device that refuses a read, but answers it, is still reached."""
    await setup_integration(hass, mock_config_entry)
    device = mock_config_entry.runtime_data.image_coordinators[-1]
    client = mock_isapi_client.return_value
    for read in (
        "get_input_ports",
        "get_input_enabled",
        "get_io_status",
        "get_output_active",
        "get_input_active",
    ):
        getattr(client, read).side_effect = ISAPIError("busy", 503)
    client.get_holidays.side_effect = answer

    await _async_poll(hass, freezer)

    assert device.last_update_success
    assert hass.states.get(INPUT_1).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
async def test_a_holiday_that_is_gone_is_unavailable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    device_controls: dict[str, dict[str, bool]],
) -> None:
    """Test a holiday removed on the device, or a list that fails, is unavailable.

    A holiday added meanwhile waits for the next setup.
    """
    await setup_integration(hass, mock_config_entry)
    device_controls["holidays"] = {"2": True}

    await _async_poll(hass, freezer)

    assert hass.states.get(HOLIDAY).state == STATE_UNAVAILABLE
    assert hass.states.get("switch.front_camera_holiday2") is None

    device_controls["holidays"] = {"1": True}
    await _async_poll(hass, freezer)
    assert hass.states.get(HOLIDAY).state == STATE_ON

    mock_isapi_client.return_value.get_holidays.side_effect = ISAPIError("busy", 503)
    await _async_poll(hass, freezer)
    assert hass.states.get(HOLIDAY).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("mock_device_controls")
async def test_rejected_password_while_reading_starts_reauth(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_isapi_client: MagicMock,
) -> None:
    """Test a 401 stops everything and asks for new credentials.

    Nothing more is asked with the rejected password.
    """
    await setup_integration(hass, mock_config_entry)
    client = mock_isapi_client.return_value
    client.get_input_ports.side_effect = ISAPIAuthError("Invalid credentials", 401)
    statuses = client.get_io_status.call_count

    await _async_poll(hass, freezer)

    assert client.get_io_status.call_count == statuses
    mock_hikcamera.return_value.disconnect.assert_called_once()
    assert hass.states.get(OUTPUT_1).state == STATE_UNAVAILABLE
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


@pytest.mark.usefixtures("mock_device_controls")
async def test_rejected_password_while_listing_the_ports_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_isapi_client: MagicMock,
) -> None:
    """Test a 401 when the ports are listed at setup stops everything too."""
    mock_isapi_client.return_value.get_output_ports.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )
    await setup_integration(hass, mock_config_entry)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_isapi_client.return_value.get_input_ports.assert_not_called()
    mock_hikcamera.return_value.disconnect.assert_called()
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
@pytest.mark.parametrize(
    "error",
    [
        ISAPIError("busy", 503),
        ISAPIAuthError("Insufficient permissions", 403, "lowPrivilege"),
    ],
)
async def test_what_cannot_be_listed_gets_no_entity(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    error: ISAPIError,
) -> None:
    """Test outputs or holidays that cannot be listed leave out only theirs.

    Not allowed is not a reauthentication.
    """
    client = mock_isapi_client.return_value
    client.get_output_ports.side_effect = error
    client.get_holidays.side_effect = error
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(OUTPUT_1) is None
    assert hass.states.get(HOLIDAY) is None
    assert hass.states.get(INPUT_1).state == STATE_ON
    assert not hass.config_entries.flow.async_progress()


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
async def test_refused_change(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test a change the device refuses is an error, and nothing changes."""
    await setup_integration(hass, mock_config_entry)
    client = mock_isapi_client.return_value
    client.set_holiday_enabled.side_effect = None
    client.set_holiday_enabled.return_value = ImageWriteResult(
        False, 403, "invalidOperation"
    )

    with pytest.raises(HomeAssistantError, match="invalidOperation") as err:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: HOLIDAY},
            blocking=True,
        )

    # Not an image setting: the message does not say so.
    assert err.value.translation_key == "setting_refused"
    assert hass.states.get(HOLIDAY).state == STATE_OFF


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
@pytest.mark.parametrize(
    ("method", "entity_id"),
    [
        ("set_output_active", OUTPUT_1),
        ("set_input_enabled", INPUT_1),
        ("set_holiday_enabled", HOLIDAY),
    ],
)
@pytest.mark.parametrize(
    ("result", "error", "key"),
    [
        (ImageWriteResult(False, 403, "lowPrivilege"), None, "setting_not_allowed"),
        (None, ISAPIAuthError("Insufficient permissions", 403), "setting_not_allowed"),
        (None, ISAPIError("Invalid XML"), "setting_error"),
    ],
)
async def test_change_errors_are_about_the_setting(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    method: str,
    entity_id: str,
    result: ImageWriteResult | None,
    error: ISAPIError | None,
    key: str,
) -> None:
    """Test the errors of a change are not those of an image setting."""
    await setup_integration(hass, mock_config_entry)
    before = hass.states.get(entity_id).state
    write = getattr(mock_isapi_client.return_value, method)
    write.side_effect = error
    write.return_value = result
    service = SwitchService.TURN_OFF if before == STATE_ON else SwitchService.TURN_ON

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            SWITCH_DOMAIN, service, {ATTR_ENTITY_ID: entity_id}, blocking=True
        )

    assert err.value.translation_key == key
    assert hass.states.get(entity_id).state == before


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
@pytest.mark.parametrize("entity_id", [OUTPUT_1, INPUT_1, HOLIDAY])
async def test_a_change_queued_as_new_settings_are_saved_is_about_the_controls(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
) -> None:
    """Test a change not sent once new settings were saved speaks of the controls.

    Saved while it waited for a worker, after the check before it.
    """
    await setup_integration(hass, mock_config_entry)
    before = hass.states.get(entity_id).state
    service = SwitchService.TURN_OFF if before == STATE_ON else SwitchService.TURN_ON
    executor_job = hass.async_add_executor_job

    def _late_job(target: Any, *args: Any) -> asyncio.Future[Any]:
        hass.config_entries.async_update_entry(
            mock_config_entry,
            data={**mock_config_entry.data, CONF_PASSWORD: "corrected"},
        )
        return executor_job(target, *args)

    with (
        patch.object(hass, "async_add_executor_job", _late_job),
        patch.object(hass.config_entries, "async_schedule_reload"),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN, service, {ATTR_ENTITY_ID: entity_id}, blocking=True
        )

    assert err.value.translation_key == "settings_closed"


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
async def test_a_failed_poll_is_about_the_controls(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a poll that fails, or comes once closed, does not speak of image settings."""
    await setup_integration(hass, mock_config_entry)
    device = mock_config_entry.runtime_data.image_coordinators[-1]
    assert isinstance(device, HikvisionDeviceCoordinator)

    with patch.object(device, "_async_read", side_effect=ISAPIError("busy", 503)):
        await _async_poll(hass, freezer)
    assert isinstance(device.last_exception, UpdateFailed)
    assert device.last_exception.translation_key == "device_controls_update_failed"

    device.closed = True
    await _async_poll(hass, freezer)
    assert device.last_exception.translation_key == "settings_closed"


@pytest.mark.usefixtures("mock_device_controls")
async def test_rejected_password_while_changing_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_isapi_client: MagicMock,
) -> None:
    """Test a 401 for a change stops everything and asks for new credentials."""
    await setup_integration(hass, mock_config_entry)
    mock_isapi_client.return_value.set_output_active.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )

    with pytest.raises(HomeAssistantError, match="rejected the username or password"):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: OUTPUT_1},
            blocking=True,
        )
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_hikcamera.return_value.disconnect.assert_called_once()
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


@pytest.mark.usefixtures("mock_hik_nvr", "mock_device_controls")
@pytest.mark.parametrize("amount_of_channels", [2])
async def test_nvr_cameras_ports_are_on_their_channels(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    device_controls: dict[str, dict[str, bool]],
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the ports of an NVR's cameras are on their channel, by their own number.

    The NVR's own stay on the NVR. Their states come from the NVR's proxy, in one
    request.
    """
    device_controls["proxy_outputs"] = {"201": True}
    device_controls["proxy_inputs"] = {"203": False}
    device_controls["input_states"]["203"] = True
    await setup_integration(hass, mock_config_entry)

    channel_output = "switch.front_camera_channel_2_alarm_output_1"
    channel_input = "switch.front_camera_channel_2_alarm_input_3_enabled"
    channel_state = "binary_sensor.front_camera_channel_2_alarm_input_3"
    assert _states(hass, channel_output, channel_input, channel_state, OUTPUT_1) == {
        channel_output: STATE_ON,
        channel_input: STATE_OFF,
        channel_state: STATE_ON,
        OUTPUT_1: STATE_OFF,
    }
    for entity_id, unique_id, identifier in (
        (channel_output, f"{TEST_DEVICE_ID}_alarm_output_201", f"{TEST_DEVICE_ID}_2"),
        (channel_input, f"{TEST_DEVICE_ID}_alarm_input_203", f"{TEST_DEVICE_ID}_2"),
        (OUTPUT_1, f"{TEST_DEVICE_ID}_alarm_output_1", TEST_DEVICE_ID),
    ):
        entry = entity_registry.async_get(entity_id)
        assert entry is not None
        assert entry.unique_id == unique_id
        device = device_registry.async_get(entry.device_id)
        assert device is not None
        assert device.identifiers == {("hikvision", identifier)}
    client = mock_isapi_client.return_value
    assert {
        call.kwargs.get("proxy") for call in client.get_io_status.call_args_list
    } == {
        False,
        True,
    }

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: channel_output},
        blocking=True,
    )
    client.set_output_active.assert_called_once_with("201", False)


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
@pytest.mark.parametrize("platforms", [[Platform.SWITCH]])
async def test_no_input_sensor_without_its_platform(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the inputs' switches do not need the binary sensor platform."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(INPUT_1).state == STATE_ON
    assert hass.states.get(INPUT_1_STATE) is None


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
@pytest.mark.parametrize(
    ("method", "entity_id"),
    [
        pytest.param("get_output_ports", OUTPUT_1, id="outputs"),
        pytest.param("get_input_ports", INPUT_1, id="inputs"),
        pytest.param("get_holidays", HOLIDAY, id="holidays"),
    ],
)
@pytest.mark.parametrize(
    ("error", "found_later"),
    [
        pytest.param(ISAPIError("busy", 503, "serviceUnavailable"), True, id="busy"),
        # How some firmware says it is busy.
        pytest.param(
            ISAPINotSupportedError("busy", 503, "serviceUnavailable"),
            True,
            id="busy_as_not_supported",
        ),
        pytest.param(ISAPIConnectionError("timeout"), True, id="out_of_reach"),
        pytest.param(
            ISAPINotSupportedError("not supported", 403, "notSupport"),
            False,
            id="not_supported",
        ),
    ],
)
async def test_a_list_not_got_at_setup_is_read_again_later(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    method: str,
    entity_id: str,
    error: ISAPIError,
    found_later: bool,
) -> None:
    """Test a list the device did not give at setup, busy or out of reach, comes.

    The retry of the setup reads it again, and sets the entry up again once it
    comes. One the device does not support is not asked again. The lists after
    one out of reach are still read.
    """
    client = mock_isapi_client.return_value
    read = getattr(client, method)
    answer = read.side_effect
    read.side_effect = error
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(entity_id) is None
    assert client.get_holidays.called

    # Still not given: the retry asks for that list, and sets nothing up again.
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
    reload.assert_not_called()

    read.side_effect = answer
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (hass.states.get(entity_id) is not None) is found_later


@pytest.mark.usefixtures("mock_hikcamera", "mock_device_controls")
@pytest.mark.parametrize("has_ports", [True, False], ids=["ports", "holidays_only"])
async def test_nothing_got_at_setup_is_read_again_later(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    has_ports: bool,
) -> None:
    """Test a device busy for every list at setup gets its controls once it answers.

    Each list is read again: also the holidays of a device without alarm ports.
    """
    client = mock_isapi_client.return_value
    reads = ("get_output_ports", "get_input_ports", "get_io_status", "get_holidays")
    working = {read: getattr(client, read).side_effect for read in reads}
    for read in reads:
        getattr(client, read).side_effect = ISAPIError("busy", 503)
    await setup_integration(hass, mock_config_entry)
    assert all(
        hass.states.get(entity_id) is None for entity_id in (OUTPUT_1, INPUT_1, HOLIDAY)
    )

    for read, side_effect in working.items():
        getattr(client, read).side_effect = side_effect
    if not has_ports:
        for read in ("get_output_ports", "get_input_ports"):
            getattr(client, read).side_effect = ISAPINotSupportedError(
                "not supported", 403, "notSupport"
            )
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(HOLIDAY).state == STATE_OFF
    assert (hass.states.get(OUTPUT_1) is not None) is has_ports
    assert (hass.states.get(INPUT_1) is not None) is has_ports


@pytest.mark.usefixtures(
    "mock_hikcamera", "mock_image_settings", "mock_device_controls"
)
async def test_a_control_poll_stops_asking_once_the_entry_unloads(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test the reads after an unload began are not sent.

    The unload waits for the poll, which holds the client its reload or removal
    needs.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = [
        coordinator
        for coordinator in mock_config_entry.runtime_data.image_coordinators
        if isinstance(coordinator, HikvisionDeviceCoordinator)
    ]
    client = mock_isapi_client.return_value
    read_inputs = client.get_input_ports.side_effect

    def _inputs(*args: Any, **kwargs: Any) -> Any:
        # The unload begins while the inputs are listed.
        coordinator.unloading = True
        return read_inputs(*args, **kwargs)

    client.get_input_ports.side_effect = _inputs
    client.get_io_status.reset_mock()
    client.get_holidays.reset_mock()

    await _async_poll(hass, freezer)
    coordinator.unloading = False

    # As for a device's controls, not its image settings.
    assert coordinator.last_exception.translation_key == "settings_closed"
    client.get_io_status.assert_not_called()
    client.get_holidays.assert_not_called()
