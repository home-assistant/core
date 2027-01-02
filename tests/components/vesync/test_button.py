"""Tests for the button module."""

import asyncio
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from unittest.mock import ANY, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    load_json_object_fixture,
    snapshot_platform,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pyvesync.base_devices.fryer_base import VeSyncFryer
from pyvesync.const import AirFryerCookStatus, AirFryerSyncType, TemperatureUnits
from pyvesync.utils.errors import VeSyncAPIResponseError
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.components.vesync.const import (
    DOMAIN,
    UPDATE_INTERVAL,
    UPDATE_INTERVAL_FIRMWARE,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import Event, EventStateChangedData, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.update_coordinator import REQUEST_REFRESH_DEFAULT_COOLDOWN

from .common import mock_devices_response, mock_firmware

ENTITY_RESET_FILTER = "button.air_purifier_200s_reset_filter"
RESET_FILTER = "pyvesync.devices.vesyncpurifier.VeSyncAirBypass.reset_filter"
BUSY = "only be sent to a basket"
UPDATE_ALL_DEVICES = "pyvesync.vesync.VeSync.update_all_devices"


async def test_button_state(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test the resulting setup state is as expected for the platform."""

    mock_devices_response(aioclient_mock, "Air Purifier 200s")

    with patch("homeassistant.components.vesync.PLATFORMS", [Platform.BUTTON]):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


async def test_reset_filter(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test pressing the reset filter button resets the filter and refreshes."""

    mock_devices_response(aioclient_mock, "Air Purifier 200s")

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    with (
        patch(RESET_FILTER, return_value=True) as method_mock,
        patch(UPDATE_ALL_DEVICES) as update_mock,
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: ENTITY_RESET_FILTER},
            blocking=True,
        )

        freezer.tick(timedelta(seconds=REQUEST_REFRESH_DEFAULT_COOLDOWN))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    method_mock.assert_called_once()
    update_mock.assert_called_once()


@pytest.mark.parametrize(
    ("reset_filter", "message"),
    [
        pytest.param(
            {"return_value": False},
            "Failed to send command to VeSync, no response received",
            id="returns_false",
        ),
        pytest.param(
            {"side_effect": VeSyncAPIResponseError("API error")},
            "Invalid response from the VeSync API",
            id="raises",
        ),
    ],
)
async def test_reset_filter_raises_error(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    reset_filter: dict[str, Any],
    message: str,
) -> None:
    """Test a failed filter reset raises HomeAssistantError and skips the refresh."""

    mock_devices_response(aioclient_mock, "Air Purifier 200s")

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    with (
        patch(RESET_FILTER, **reset_filter) as method_mock,
        patch(UPDATE_ALL_DEVICES) as update_mock,
    ):
        with pytest.raises(HomeAssistantError, match=message):
            await hass.services.async_call(
                BUTTON_DOMAIN,
                ButtonService.PRESS,
                {TargetKey.ENTITY_ID: ENTITY_RESET_FILTER},
                blocking=True,
            )

        freezer.tick(timedelta(seconds=REQUEST_REFRESH_DEFAULT_COOLDOWN))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    method_mock.assert_called_once()
    update_mock.assert_not_called()


FRYER = "CS158-AF Air Fryer Cooking"
FRYER_CLASS = "pyvesync.devices.vesynckitchen.VeSyncAirFryer158"


async def test_fryer_button_state(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test the air fryer buttons are created."""

    mock_devices_response(aioclient_mock, FRYER)

    with patch("homeassistant.components.vesync.PLATFORMS", [Platform.BUTTON]):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.mark.parametrize(
    ("entity_id", "method"),
    [
        ("button.cs158_af_air_fryer_cooking_stop_cooking", "end"),
        ("button.cs158_af_air_fryer_cooking_pause_cooking", "stop"),
        ("button.cs158_af_air_fryer_cooking_resume_cooking", "resume"),
    ],
)
async def test_fryer_button_press(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    entity_id: str,
    method: str,
) -> None:
    """Test pressing an air fryer button sends the command and refreshes."""

    mock_devices_response(aioclient_mock, FRYER)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    with (
        patch(f"{FRYER_CLASS}.{method}", return_value=True) as method_mock,
        patch(UPDATE_ALL_DEVICES) as update_mock,
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

        freezer.tick(timedelta(seconds=REQUEST_REFRESH_DEFAULT_COOLDOWN))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    method_mock.assert_called_once_with(1)
    update_mock.assert_called_once()


async def test_fryer_button_press_fails(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a rejected air fryer command raises HomeAssistantError."""

    mock_devices_response(aioclient_mock, FRYER)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    with (
        patch(f"{FRYER_CLASS}.end", return_value=False),
        pytest.raises(
            HomeAssistantError,
            match="Failed to send command to VeSync, no response received",
        ),
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: ("button.cs158_af_air_fryer_cooking_stop_cooking")},
            blocking=True,
        )


DUAL_FRYER_CLASS = "pyvesync.devices.vesynckitchen.VeSyncDualAirFryer"


def mock_dual_fryer(aioclient_mock: AiohttpClientMocker, device_type: str) -> None:
    """Mock a dual basket air fryer of the given type with both baskets cooking."""
    aioclient_mock.post(
        "https://smartapi.vesync.com/cloud/v1/deviceManaged/devices",
        json={
            "traceId": "1234",
            "code": 0,
            "msg": None,
            "module": None,
            "stacktrace": None,
            "result": {
                "total": 1,
                "pageSize": 1,
                "pageNo": 1,
                "list": [
                    {
                        "deviceRegion": "EU",
                        "isOwner": True,
                        "deviceName": "Dual Fryer",
                        "deviceImg": "",
                        "cid": "DualFryer",
                        "deviceStatus": "on",
                        "connectionStatus": "online",
                        "connectionType": "wifi",
                        "deviceType": device_type,
                        "type": "SKA",
                        "uuid": "##_REDACTED_##",
                        "configModule": f"VS_WFON_{device_type}_EU",
                        "currentFirmVersion": None,
                        "subDeviceNo": None,
                        "subDeviceType": None,
                    }
                ],
            },
        },
    )
    aioclient_mock.post(
        "https://smartapi.vesync.com/cloud/v2/deviceManaged/bypassV2",
        json=load_json_object_fixture("air-fryer-CAF-DC111S-AEU-detail.json", DOMAIN),
    )
    mock_firmware(aioclient_mock)


@pytest.mark.parametrize(
    "device_type",
    [
        "CAF-DC111S-AEU",  # dual basket, can pause
        "CAF-TF101S",  # dual basket, cannot pause
    ],
)
async def test_dual_fryer_button_state(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    device_type: str,
) -> None:
    """Test dual basket fryers get the buttons once per basket."""

    mock_dual_fryer(aioclient_mock, device_type)

    with patch("homeassistant.components.vesync.PLATFORMS", [Platform.BUTTON]):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.mark.parametrize(
    ("entity_id", "method", "args"),
    [
        ("button.dual_fryer_basket_1_stop_cooking", "end", (1,)),
        ("button.dual_fryer_basket_2_stop_cooking", "end", (2,)),
        ("button.dual_fryer_basket_1_pause_cooking", "stop", (1,)),
        ("button.dual_fryer_basket_2_pause_cooking", "stop", (2,)),
        ("button.dual_fryer_basket_1_resume_cooking", "resume", (1,)),
        ("button.dual_fryer_basket_2_resume_cooking", "resume", (2,)),
        ("button.dual_fryer_end_basket_sync", "quit_sync", ()),
    ],
)
async def test_dual_fryer_button_press(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    entity_id: str,
    method: str,
    args: tuple[int, ...],
) -> None:
    """Test each button sends its command, basket buttons for their own basket."""

    mock_dual_fryer(aioclient_mock, "CAF-DC111S-AEU")

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    with (
        patch(f"{DUAL_FRYER_CLASS}.{method}", return_value=True) as method_mock,
        patch(UPDATE_ALL_DEVICES),
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

    method_mock.assert_called_once_with(*args)


@pytest.mark.parametrize(
    ("device_name", "device_class", "basket", "chamber", "mode", "temperature"),
    [
        # The CS158 is set to Fahrenheit: 180 °C is rounded to 360 °F
        (
            "CS158-AF Air Fryer Standby",
            FRYER_CLASS,
            "cs158_af_air_fryer_standby",
            1,
            "desserts",
            360,
        ),
        ("Dual Air Fryer", DUAL_FRYER_CLASS, "dual_air_fryer_basket_2", 2, "bake", 180),
    ],
)
async def test_fryer_send_cook(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    device_name: str,
    device_class: str,
    basket: str,
    chamber: int,
    mode: str,
    temperature: int,
) -> None:
    """Test sending the selected cook waits for the start button on the fryer."""
    mock_devices_response(aioclient_mock, device_name)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: f"select.{basket}_cooking_mode",
            SelectServiceArgument.OPTION: mode,
        },
        blocking=True,
    )
    for setting, value in (("temperature", "180"), ("time", "25")):
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: f"number.{basket}_cooking_{setting}",
                NumberServiceArgument.VALUE: value,
            },
            blocking=True,
        )

    with (
        patch(f"{device_class}.set_mode_from_recipe", return_value=True) as send_mock,
        patch(UPDATE_ALL_DEVICES),
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: f"button.{basket}_send_to_fryer"},
            blocking=True,
        )

    send_mock.assert_called_once_with(ANY, chamber=chamber, ready_start=True)
    recipe = send_mock.call_args.args[0]
    assert recipe.cook_mode.lower() == mode
    assert recipe.target_temp == temperature
    assert recipe.cook_time == 25 * 60


async def test_fryer_send_cook_busy(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a cook is not sent to a basket that is cooking."""
    mock_devices_response(aioclient_mock, FRYER)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    with (
        patch(f"{FRYER_CLASS}.set_mode_from_recipe") as send_mock,
        pytest.raises(ServiceValidationError, match=BUSY),
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: "button.cs158_af_air_fryer_cooking_send_to_fryer"},
            blocking=True,
        )

    send_mock.assert_not_called()


async def test_fryer_send_cook_update_fails(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test nothing is sent when the basket state can't be refreshed first."""
    mock_devices_response(aioclient_mock, "CS158-AF Air Fryer Standby")

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    status_entity = "sensor.cs158_af_air_fryer_standby_cooking_status"
    assert (state := hass.states.get(status_entity))
    assert state.state == "standby"

    async def update() -> None:
        # The entities write their state before the update fails
        config_entry.runtime_data.async_update_listeners()
        raise VeSyncAPIResponseError("API")

    with (
        patch(f"{FRYER_CLASS}.update", side_effect=update),
        patch(f"{FRYER_CLASS}.set_mode_from_recipe") as send_mock,
        pytest.raises(HomeAssistantError, match="Invalid response from the VeSync API"),
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: "button.cs158_af_air_fryer_standby_send_to_fryer"},
            blocking=True,
        )

    send_mock.assert_not_called()
    assert (state := hass.states.get(status_entity))
    assert state.state == "standby"


@pytest.mark.parametrize(
    "response",
    [
        pytest.param(None, id="no_response"),
        pytest.param({"result": None}, id="no_result"),
        pytest.param(
            {"result": {"returnStatus": {"cookStatus": "new_status"}}},
            id="new_status",
        ),
    ],
)
async def test_fryer_send_cook_without_fresh_status(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    response: dict[str, Any] | None,
) -> None:
    """Test the standby status of the last poll doesn't count when sending."""
    mock_devices_response(aioclient_mock, "CS158-AF Air Fryer Standby")

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    fryer = config_entry.runtime_data.manager.devices.air_fryers[0]
    assert fryer.state_chamber_1.cook_status == AirFryerCookStatus.STANDBY

    with (
        patch(f"{FRYER_CLASS}.call_158_api", return_value=response),
        patch(f"{FRYER_CLASS}.set_mode_from_recipe") as send_mock,
        pytest.raises(HomeAssistantError, match="did not report"),
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: "button.cs158_af_air_fryer_standby_send_to_fryer"},
            blocking=True,
        )

    send_mock.assert_not_called()
    # The last reported status is kept
    assert fryer.state_chamber_1.cook_status == AirFryerCookStatus.STANDBY


async def test_fryer_send_cook_waits_for_poll(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a poll can't run while the basket is checked and the cook is sent."""
    mock_devices_response(aioclient_mock, "CS158-AF Air Fryer Standby")

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    calls: list[str] = []

    async def update(fryer: VeSyncFryer) -> None:
        # The next poll is due while the basket is checked
        freezer.tick(timedelta(seconds=UPDATE_INTERVAL))
        async_fire_time_changed(hass)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        fryer.state_chamber_1.cook_status = AirFryerCookStatus.STANDBY
        calls.append("update")

    async def send(*args: Any, **kwargs: Any) -> bool:
        calls.append("send")
        return True

    async def poll() -> None:
        calls.append("poll")

    with (
        patch(f"{FRYER_CLASS}.update", autospec=True, side_effect=update),
        patch(f"{FRYER_CLASS}.set_mode_from_recipe", side_effect=send),
        patch(UPDATE_ALL_DEVICES, side_effect=poll),
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: "button.cs158_af_air_fryer_standby_send_to_fryer"},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert calls[:3] == ["update", "send", "poll"]


async def test_fryer_send_cook_waits_for_running_poll(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the basket is checked after a running poll is completely done."""
    mock_devices_response(aioclient_mock, "CS158-AF Air Fryer Standby")

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    calls: list[str] = []

    async def check_firmware() -> None:
        # Send is pressed during the last step of the poll
        hass.async_create_task(
            hass.services.async_call(
                BUTTON_DOMAIN,
                ButtonService.PRESS,
                {
                    TargetKey.ENTITY_ID: (
                        "button.cs158_af_air_fryer_standby_send_to_fryer"
                    )
                },
                blocking=True,
            )
        )
        for _ in range(5):
            await asyncio.sleep(0)
        calls.append("firmware")

    async def update(fryer: VeSyncFryer) -> None:
        calls.append("update")
        fryer.state_chamber_1.cook_status = AirFryerCookStatus.STANDBY

    with (
        patch(f"{FRYER_CLASS}.update", autospec=True, side_effect=update),
        patch(f"{FRYER_CLASS}.set_mode_from_recipe", return_value=True) as send_mock,
        patch(UPDATE_ALL_DEVICES),
        patch("pyvesync.vesync.VeSync.check_firmware", side_effect=check_firmware),
    ):
        freezer.tick(timedelta(seconds=UPDATE_INTERVAL_FIRMWARE))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert calls == ["firmware", "update"]
    send_mock.assert_called_once()


async def test_fryer_send_cook_keeps_status_during_check(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a setting changed during the check doesn't make the status unknown."""
    mock_devices_response(aioclient_mock, "CS158-AF Air Fryer Standby")

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    cook_time = "number.cs158_af_air_fryer_standby_cooking_time"
    status = "sensor.cs158_af_air_fryer_standby_cooking_status"
    assert hass.states.get(status).state == "standby"

    changes: list[Event[EventStateChangedData]] = []
    async_track_state_change_event(hass, status, changes.append)

    async def update(fryer: VeSyncFryer) -> None:
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {TargetKey.ENTITY_ID: cook_time, NumberServiceArgument.VALUE: 7},
            blocking=True,
        )
        fryer.state_chamber_1.cook_status = AirFryerCookStatus.STANDBY

    with (
        patch(f"{FRYER_CLASS}.update", autospec=True, side_effect=update),
        patch(f"{FRYER_CLASS}.set_mode_from_recipe", return_value=True) as send_mock,
        patch(UPDATE_ALL_DEVICES),
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: "button.cs158_af_air_fryer_standby_send_to_fryer"},
            blocking=True,
        )
        await hass.async_block_till_done()

    send_mock.assert_called_once()
    assert changes == []
    assert hass.states.get(status).state == "standby"
    # The changed setting shows once the check is done
    assert hass.states.get(cook_time).state == "7"


def _status(status: AirFryerCookStatus | None) -> Callable[[VeSyncFryer], None]:
    """Return an update that leaves the basket with the given status."""

    def refreshed(fryer: VeSyncFryer) -> None:
        fryer.state_chamber_1.cook_status = status

    return refreshed


def _celsius(fryer: VeSyncFryer) -> None:
    fryer.temp_unit = TemperatureUnits.CELSIUS


@pytest.mark.parametrize(
    ("refreshed", "error", "message"),
    [
        pytest.param(
            _status(status), ServiceValidationError, BUSY, id=status.name.lower()
        )
        for status in (
            AirFryerCookStatus.COOKING,
            AirFryerCookStatus.HEATING,
            AirFryerCookStatus.HOLD,
            AirFryerCookStatus.COOK_STOP,
            AirFryerCookStatus.PREHEAT_STOP,
            AirFryerCookStatus.PREHEAT_END,
            AirFryerCookStatus.PULL_OUT,
            AirFryerCookStatus.READY,
            AirFryerCookStatus.APPOINTING,
        )
    ]
    + [
        pytest.param(
            _status(None), HomeAssistantError, "did not report", id="unknown_status"
        ),
        pytest.param(
            _celsius, ServiceValidationError, "temperature unit", id="unit_changed"
        ),
    ],
)
async def test_fryer_send_cook_checks_refreshed_state(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    refreshed: Callable[[VeSyncFryer], None],
    error: type[HomeAssistantError],
    message: str,
) -> None:
    """Test the basket state read right before sending decides, not the last poll."""
    mock_devices_response(aioclient_mock, "CS158-AF Air Fryer Standby")

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    fryer = config_entry.runtime_data.manager.devices.air_fryers[0]
    assert fryer.state_chamber_1.cook_status == AirFryerCookStatus.STANDBY

    with (
        patch(f"{FRYER_CLASS}.update", autospec=True, side_effect=refreshed),
        patch(f"{FRYER_CLASS}.set_mode_from_recipe") as send_mock,
        pytest.raises(error, match=message),
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: "button.cs158_af_air_fryer_standby_send_to_fryer"},
            blocking=True,
        )

    send_mock.assert_not_called()


async def test_fryer_send_cook_after_finished_cook(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a basket that finished its cook can get the next one."""
    mock_devices_response(aioclient_mock, "CS158-AF Air Fryer Standby")

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    with (
        patch(
            f"{FRYER_CLASS}.update",
            autospec=True,
            side_effect=_status(AirFryerCookStatus.COOK_END),
        ),
        patch(f"{FRYER_CLASS}.set_mode_from_recipe", return_value=True) as send_mock,
        patch(UPDATE_ALL_DEVICES),
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: "button.cs158_af_air_fryer_standby_send_to_fryer"},
            blocking=True,
        )

    send_mock.assert_called_once()


async def test_fryer_send_cook_shows_refreshed_state(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test the state read before sending shows on the fryer's other entities."""
    mock_devices_response(aioclient_mock, "CS158-AF Air Fryer Standby")

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    status = "sensor.cs158_af_air_fryer_standby_cooking_status"
    assert hass.states.get(status).state == "standby"

    with (
        patch(
            f"{FRYER_CLASS}.update",
            autospec=True,
            side_effect=_status(AirFryerCookStatus.COOKING),
        ),
        pytest.raises(ServiceValidationError),
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: "button.cs158_af_air_fryer_standby_send_to_fryer"},
            blocking=True,
        )

    assert hass.states.get(status).state == "cooking"


SEND_BOTH = "button.dual_fryer_send_with_basket_"


@pytest.mark.parametrize(
    ("button", "sync_type", "sent"),
    [
        pytest.param(
            "sync",
            AirFryerSyncType.SYNC,
            [("AirFry", 180, 25 * 60), ("Bake", 150, 40 * 60)],
            id="sync",
        ),
        pytest.param(
            "match", AirFryerSyncType.MATCH, [("AirFry", 180, 25 * 60)], id="match"
        ),
    ],
)
async def test_dual_fryer_send_both(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    button: str,
    sync_type: AirFryerSyncType,
    sent: list[tuple[str, int, int]],
) -> None:
    """Test Sync sends each basket's cook and Match sends basket 1's to both."""
    mock_dual_fryer(aioclient_mock, "CAF-DC111S-AEU")

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: "select.dual_fryer_basket_2_cooking_mode",
            SelectServiceArgument.OPTION: "bake",
        },
        blocking=True,
    )
    for setting, value in (
        ("basket_1_cooking_temperature", 180),
        ("basket_1_cooking_time", 25),
        ("basket_2_cooking_temperature", 150),
        ("basket_2_cooking_time", 40),
    ):
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: f"number.dual_fryer_{setting}",
                NumberServiceArgument.VALUE: value,
            },
            blocking=True,
        )

    with (
        patch(f"{DUAL_FRYER_CLASS}.update", autospec=True, side_effect=_both_standby),
        patch(f"{DUAL_FRYER_CLASS}.set_chamber_modes", return_value=True) as send_mock,
        patch(UPDATE_ALL_DEVICES),
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: f"{SEND_BOTH}{button}"},
            blocking=True,
        )

    send_mock.assert_called_once_with(
        *[ANY] * len(sent), sync_type=sync_type, ready_start=True
    )
    assert [
        (recipe.cook_mode, recipe.target_temp, recipe.cook_time)
        for recipe in send_mock.call_args.args
    ] == sent


def _both_standby(fryer: VeSyncFryer) -> None:
    fryer.state_chamber_1.set_standby()
    fryer.state_chamber_2.set_standby()


def _basket_1_cooking(fryer: VeSyncFryer) -> None:
    fryer.state_chamber_1.set_state(cook_status=AirFryerCookStatus.COOKING)
    fryer.state_chamber_2.set_standby()


def _basket_2_cooking(fryer: VeSyncFryer) -> None:
    fryer.state_chamber_1.set_standby()
    fryer.state_chamber_2.set_state(cook_status=AirFryerCookStatus.COOKING)


def _basket_1_unreported(fryer: VeSyncFryer) -> None:
    fryer.state_chamber_2.set_standby()


def _basket_2_unreported(fryer: VeSyncFryer) -> None:
    fryer.state_chamber_1.set_standby()


def _fahrenheit(fryer: VeSyncFryer) -> None:
    _both_standby(fryer)
    fryer.temp_unit = TemperatureUnits.FAHRENHEIT


@pytest.mark.parametrize("button", ["sync", "match"])
@pytest.mark.parametrize(
    ("refreshed", "error", "message"),
    [
        pytest.param(
            _basket_1_cooking, ServiceValidationError, BUSY, id="basket_1_busy"
        ),
        pytest.param(
            _basket_2_cooking, ServiceValidationError, BUSY, id="basket_2_busy"
        ),
        pytest.param(
            _fahrenheit, ServiceValidationError, "temperature unit", id="unit_changed"
        ),
    ],
)
async def test_dual_fryer_send_both_checks_both_baskets(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    button: str,
    refreshed: Callable[[VeSyncFryer], None],
    error: type[HomeAssistantError],
    message: str,
) -> None:
    """Test nothing is sent unless both baskets are free."""
    mock_dual_fryer(aioclient_mock, "CAF-DC111S-AEU")

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    with (
        patch(f"{DUAL_FRYER_CLASS}.update", autospec=True, side_effect=refreshed),
        patch(f"{DUAL_FRYER_CLASS}.set_chamber_modes") as send_mock,
        pytest.raises(error, match=message),
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: f"{SEND_BOTH}{button}"},
            blocking=True,
        )

    send_mock.assert_not_called()


@pytest.mark.parametrize(
    ("refreshed", "statuses"),
    [
        pytest.param(_basket_1_unreported, ["cooking", "standby"], id="basket_1"),
        pytest.param(_basket_2_unreported, ["standby", "cooking"], id="basket_2"),
    ],
)
async def test_dual_fryer_send_both_without_fresh_status(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    refreshed: Callable[[VeSyncFryer], None],
    statuses: list[str],
) -> None:
    """Test a basket that reports no status blocks sending and keeps its last one."""
    mock_dual_fryer(aioclient_mock, "CAF-DC111S-AEU")

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    with (
        patch(f"{DUAL_FRYER_CLASS}.update", autospec=True, side_effect=refreshed),
        patch(f"{DUAL_FRYER_CLASS}.set_chamber_modes") as send_mock,
        pytest.raises(HomeAssistantError, match="did not report"),
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: f"{SEND_BOTH}sync"},
            blocking=True,
        )

    send_mock.assert_not_called()
    assert [
        hass.states.get(f"sensor.dual_fryer_basket_{basket}_cooking_status").state
        for basket in (1, 2)
    ] == statuses
