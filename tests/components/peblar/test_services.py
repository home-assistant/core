"""Tests for the Peblar integration services."""

import asyncio
from datetime import UTC, time
from typing import Any
from unittest.mock import MagicMock

from peblar import (
    PeblarAuthenticationError,
    PeblarConnectionError,
    PeblarError,
    PeblarRfidToken,
    PeblarScheduledCharging,
    PeblarScheduleSlot,
    PeblarVehicleToken,
)
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.peblar.const import DOMAIN
from homeassistant.components.peblar.services import PeblarService
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError


async def test_services_registered_on_setup(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test that services are registered when entry is loaded."""
    assert hass.services.has_service(DOMAIN, PeblarService.LIST_RFID_TOKENS)
    assert hass.services.has_service(DOMAIN, PeblarService.ADD_RFID_TOKEN)
    assert hass.services.has_service(DOMAIN, PeblarService.DELETE_RFID_TOKEN)
    assert hass.services.has_service(DOMAIN, PeblarService.GET_CHARGING_SCHEDULE)
    assert hass.services.has_service(DOMAIN, PeblarService.SET_CHARGING_SCHEDULE)


async def test_services_survive_entry_unload(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test services stay registered when the last Peblar entry unloads."""
    await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()

    assert hass.services.has_service(DOMAIN, PeblarService.LIST_RFID_TOKENS)
    assert hass.services.has_service(DOMAIN, PeblarService.ADD_RFID_TOKEN)
    assert hass.services.has_service(DOMAIN, PeblarService.DELETE_RFID_TOKEN)
    assert hass.services.has_service(DOMAIN, PeblarService.GET_CHARGING_SCHEDULE)
    assert hass.services.has_service(DOMAIN, PeblarService.SET_CHARGING_SCHEDULE)


async def test_list_rfid_tokens(
    hass: HomeAssistant,
    mock_peblar: MagicMock,
    init_integration: MockConfigEntry,
) -> None:
    """Test list_rfid_tokens returns token list."""
    # Setting up reads the list too, and this is about what the action does.
    mock_peblar.rfid_tokens.reset_mock()
    mock_peblar.rfid_tokens.return_value = [
        PeblarRfidToken(
            rfid_token_uid="AA:BB:CC:DD",
            rfid_token_description="My Card",
        ),
        PeblarRfidToken(
            rfid_token_uid="11:22:33:44",
            rfid_token_description="Work Badge",
        ),
    ]

    result = await hass.services.async_call(
        DOMAIN,
        PeblarService.LIST_RFID_TOKENS,
        {"config_entry_id": init_integration.entry_id},
        blocking=True,
        return_response=True,
    )

    assert result == {
        "tokens": [
            {"uid": "AA:BB:CC:DD", "description": "My Card"},
            {"uid": "11:22:33:44", "description": "Work Badge"},
        ]
    }
    mock_peblar.rfid_tokens.assert_called_once_with()


async def test_add_rfid_token(
    hass: HomeAssistant,
    mock_peblar: MagicMock,
    init_integration: MockConfigEntry,
) -> None:
    """Test add_rfid_token calls library with correct args."""
    await hass.services.async_call(
        DOMAIN,
        PeblarService.ADD_RFID_TOKEN,
        {
            "config_entry_id": init_integration.entry_id,
            "uid": "AA:BB:CC:DD",
            "description": "My Card",
        },
        blocking=True,
    )

    mock_peblar.add_rfid_token.assert_called_once_with(
        rfid_token_uid="AA:BB:CC:DD",
        rfid_token_description="My Card",
    )


async def test_delete_rfid_token(
    hass: HomeAssistant,
    mock_peblar: MagicMock,
    init_integration: MockConfigEntry,
) -> None:
    """Test delete_rfid_token calls library with correct args."""
    await hass.services.async_call(
        DOMAIN,
        PeblarService.DELETE_RFID_TOKEN,
        {
            "config_entry_id": init_integration.entry_id,
            "uid": "AA:BB:CC:DD",
        },
        blocking=True,
    )

    mock_peblar.delete_rfid_token.assert_called_once_with(uid="AA:BB:CC:DD")


async def test_unloaded_config_entry_raises(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_peblar: MagicMock,
    init_integration: MockConfigEntry,
) -> None:
    """Test service raises ServiceValidationError for an unloaded entry."""
    second_entry = MockConfigEntry(
        domain=DOMAIN,
        data=mock_config_entry.data,
        unique_id="second-charger",
    )
    second_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(second_entry.entry_id)
    await hass.async_block_till_done()

    await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError) as excinfo:
        await hass.services.async_call(
            DOMAIN,
            PeblarService.LIST_RFID_TOKENS,
            {"config_entry_id": init_integration.entry_id},
            blocking=True,
            return_response=True,
        )

    assert excinfo.value.translation_key == "service_config_entry_not_loaded"


SCHEDULE_SERVICE_DATA = {
    "monday": [{"start_time": "00:00", "current_limit": 6}],
}

RFID_SERVICE_CALLS: list[tuple[str, str, dict[str, Any]]] = [
    (PeblarService.LIST_RFID_TOKENS, "rfid_tokens", {}),
    (
        PeblarService.ADD_RFID_TOKEN,
        "add_rfid_token",
        {"uid": "AA:BB:CC:DD", "description": "My Card"},
    ),
    (PeblarService.DELETE_RFID_TOKEN, "delete_rfid_token", {"uid": "AA:BB:CC:DD"}),
]

SERVICE_CALLS: list[tuple[str, str, dict[str, Any]]] = [
    *RFID_SERVICE_CALLS,
    (PeblarService.GET_CHARGING_SCHEDULE, "scheduled_charging", {}),
    (
        PeblarService.SET_CHARGING_SCHEDULE,
        "set_scheduled_charging",
        SCHEDULE_SERVICE_DATA,
    ),
]

RESPONSE_SERVICES = {
    PeblarService.LIST_RFID_TOKENS,
    PeblarService.GET_CHARGING_SCHEDULE,
}


@pytest.mark.parametrize(("service", "method_name", "service_data"), SERVICE_CALLS)
@pytest.mark.parametrize(
    ("error", "translation_key"),
    [
        (PeblarConnectionError("Could not connect"), "communication_error"),
        (PeblarError("Something went wrong"), "unknown_error"),
    ],
)
async def test_service_communication_error(
    hass: HomeAssistant,
    mock_peblar: MagicMock,
    init_integration: MockConfigEntry,
    service: str,
    method_name: str,
    service_data: dict[str, Any],
    error: Exception,
    translation_key: str,
) -> None:
    """Test Peblar library errors are translated into Home Assistant errors."""
    getattr(mock_peblar, method_name).side_effect = error

    with pytest.raises(HomeAssistantError) as excinfo:
        await hass.services.async_call(
            DOMAIN,
            service,
            {"config_entry_id": init_integration.entry_id, **service_data},
            blocking=True,
            return_response=service in RESPONSE_SERVICES,
        )

    assert excinfo.value.translation_domain == DOMAIN
    assert excinfo.value.translation_key == translation_key
    assert excinfo.value.translation_placeholders == {"error": str(error)}


@pytest.mark.parametrize(("service", "method_name", "service_data"), SERVICE_CALLS)
async def test_service_authentication_error(
    hass: HomeAssistant,
    mock_peblar: MagicMock,
    init_integration: MockConfigEntry,
    service: str,
    method_name: str,
    service_data: dict[str, Any],
) -> None:
    """Test an authentication error triggers a reauthentication flow."""
    getattr(mock_peblar, method_name).side_effect = PeblarAuthenticationError(
        "Authentication error"
    )
    mock_peblar.login.side_effect = PeblarAuthenticationError("Authentication error")

    with pytest.raises(HomeAssistantError) as excinfo:
        await hass.services.async_call(
            DOMAIN,
            service,
            {"config_entry_id": init_integration.entry_id, **service_data},
            blocking=True,
            return_response=service in RESPONSE_SERVICES,
        )

    assert excinfo.value.translation_domain == DOMAIN
    assert excinfo.value.translation_key == "authentication_error"
    assert not excinfo.value.translation_placeholders

    await hass.async_block_till_done()
    assert init_integration.state is ConfigEntryState.SETUP_ERROR

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["step_id"] == "reauth_confirm"
    assert flows[0]["context"].get("source") == SOURCE_REAUTH
    assert flows[0]["context"].get("entry_id") == init_integration.entry_id


async def test_invalid_config_entry_raises(
    hass: HomeAssistant,
    mock_peblar: MagicMock,
    init_integration: MockConfigEntry,
) -> None:
    """Test service raises ServiceValidationError for unknown entry ID."""
    with pytest.raises(ServiceValidationError) as excinfo:
        await hass.services.async_call(
            DOMAIN,
            PeblarService.LIST_RFID_TOKENS,
            {"config_entry_id": "nonexistent-entry-id"},
            blocking=True,
            return_response=True,
        )

    assert excinfo.value.translation_key == "service_config_entry_not_found"


@pytest.mark.parametrize(("service", "method_name", "service_data"), RFID_SERVICE_CALLS)
@pytest.mark.parametrize("mock_peblar", [{"HwHasRfid": False}], indirect=True)
async def test_charger_without_rfid_reader(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    service: str,
    method_name: str,
    service_data: dict[str, Any],
) -> None:
    """A charger without a reader has no standalone list to manage."""
    with pytest.raises(ServiceValidationError) as excinfo:
        await hass.services.async_call(
            DOMAIN,
            service,
            {"config_entry_id": init_integration.entry_id, **service_data},
            blocking=True,
            return_response=service == PeblarService.LIST_RFID_TOKENS,
        )

    assert excinfo.value.translation_domain == DOMAIN
    assert excinfo.value.translation_key == "no_rfid_hardware"


async def test_list_vehicle_tokens(
    hass: HomeAssistant,
    mock_peblar: MagicMock,
    init_integration: MockConfigEntry,
) -> None:
    """Test list_vehicle_tokens returns the vehicles on the charger."""
    mock_peblar.vehicle_tokens.return_value = [
        PeblarVehicleToken(evcc_id="EVCC-1234", alias="The blue one"),
        PeblarVehicleToken(evcc_id="EVCC-5678", alias="The other one"),
    ]

    result = await hass.services.async_call(
        DOMAIN,
        PeblarService.LIST_VEHICLE_TOKENS,
        {"config_entry_id": init_integration.entry_id},
        blocking=True,
        return_response=True,
    )

    assert result == {
        "vehicles": [
            {"evcc_id": "EVCC-1234", "alias": "The blue one"},
            {"evcc_id": "EVCC-5678", "alias": "The other one"},
        ]
    }
    mock_peblar.vehicle_tokens.assert_called_once_with()


async def test_add_vehicle_token(
    hass: HomeAssistant,
    mock_peblar: MagicMock,
    init_integration: MockConfigEntry,
) -> None:
    """Test add_vehicle_token calls the library with the right arguments."""
    await hass.services.async_call(
        DOMAIN,
        PeblarService.ADD_VEHICLE_TOKEN,
        {
            "config_entry_id": init_integration.entry_id,
            "evcc_id": "EVCC-1234",
            "alias": "The blue one",
        },
        blocking=True,
    )

    mock_peblar.add_vehicle_token.assert_called_once_with(
        evcc_id="EVCC-1234",
        alias="The blue one",
    )


async def test_delete_vehicle_token(
    hass: HomeAssistant,
    mock_peblar: MagicMock,
    init_integration: MockConfigEntry,
) -> None:
    """Test delete_vehicle_token calls the library with the right arguments."""
    await hass.services.async_call(
        DOMAIN,
        PeblarService.DELETE_VEHICLE_TOKEN,
        {
            "config_entry_id": init_integration.entry_id,
            "evcc_id": "EVCC-1234",
        },
        blocking=True,
    )

    mock_peblar.delete_vehicle_token.assert_called_once_with(evcc_id="EVCC-1234")


AUTOCHARGE_CALLS: list[tuple[str, dict[str, Any]]] = [
    (PeblarService.LIST_VEHICLE_TOKENS, {}),
    (
        PeblarService.ADD_VEHICLE_TOKEN,
        {"evcc_id": "EVCC-1234", "alias": "The blue one"},
    ),
    (PeblarService.DELETE_VEHICLE_TOKEN, {"evcc_id": "EVCC-1234"}),
]


@pytest.mark.parametrize("mock_peblar", [{"HwHasRfid": False}], indirect=True)
@pytest.mark.parametrize(("service", "service_data"), AUTOCHARGE_CALLS)
@pytest.mark.usefixtures("mock_peblar")
async def test_autocharge_does_not_need_an_rfid_reader(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    service: str,
    service_data: dict[str, Any],
) -> None:
    """Test the autocharge list is a separate one from the RFID list.

    Autocharge identifies a car by what its own controller presents, so it
    has nothing to do with the reader.
    """
    await hass.services.async_call(
        DOMAIN,
        service,
        {"config_entry_id": init_integration.entry_id, **service_data},
        blocking=True,
        return_response=service == PeblarService.LIST_VEHICLE_TOKENS,
    )


@pytest.mark.parametrize("mock_peblar", [{"HwHasPlc": False}], indirect=True)
@pytest.mark.parametrize(("service", "service_data"), AUTOCHARGE_CALLS)
@pytest.mark.usefixtures("mock_peblar")
async def test_autocharge_needs_power_line_communication(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    service: str,
    service_data: dict[str, Any],
) -> None:
    """Test a charger that cannot do autocharge is turned away.

    Checked against a charger without the hardware: it answers 200 with
    null on the list, and 403 on adding and deleting. Letting that come
    back as a failed request tells the user nothing.
    """
    with pytest.raises(ServiceValidationError) as excinfo:
        await hass.services.async_call(
            DOMAIN,
            service,
            {"config_entry_id": init_integration.entry_id, **service_data},
            blocking=True,
            return_response=service == PeblarService.LIST_VEHICLE_TOKENS,
        )

    assert excinfo.value.translation_domain == DOMAIN
    assert excinfo.value.translation_key == "no_autocharge_hardware"


@pytest.mark.parametrize(
    ("service_data", "expected"),
    [
        ({"uid": "0123456789ABCD"}, {"token": "0123456789ABCD", "name": None}),
        ({"description": "My card"}, {"token": None, "name": "My card"}),
    ],
    ids=["by uid", "by description"],
)
async def test_authorize_charge_session(
    hass: HomeAssistant,
    mock_peblar: MagicMock,
    init_integration: MockConfigEntry,
    service_data: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    """Test the token can be presented by either of the two names for it."""
    await hass.services.async_call(
        DOMAIN,
        PeblarService.AUTHORIZE_CHARGE_SESSION,
        {"config_entry_id": init_integration.entry_id, **service_data},
        blocking=True,
    )

    mock_peblar.rest_api.return_value.authorize_charge_session.assert_called_once_with(
        **expected
    )


@pytest.mark.parametrize(
    "service_data",
    [
        {},
        {"uid": "0123456789ABCD", "description": "My card"},
    ],
    ids=["neither", "both"],
)
async def test_authorize_charge_session_needs_exactly_one_token(
    hass: HomeAssistant,
    mock_peblar: MagicMock,
    init_integration: MockConfigEntry,
    service_data: dict[str, Any],
) -> None:
    """Test the charger is told which token to present, and only one."""
    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            PeblarService.AUTHORIZE_CHARGE_SESSION,
            {"config_entry_id": init_integration.entry_id, **service_data},
            blocking=True,
        )

    mock_peblar.rest_api.return_value.authorize_charge_session.assert_not_called()


@pytest.mark.parametrize(
    ("mock_peblar", "translation_key"),
    [
        ({"HwHasRfid": False}, "no_rfid_hardware"),
        ({"SeccOcppActive": True}, "managed_by_backoffice"),
        ({"SessionManagerChargeWithoutAuth": True}, "authorization_not_required"),
    ],
    ids=["no reader", "managed over OCPP", "no authorization needed"],
    indirect=["mock_peblar"],
)
async def test_authorize_charge_session_is_refused(
    hass: HomeAssistant,
    mock_peblar: MagicMock,
    init_integration: MockConfigEntry,
    translation_key: str,
) -> None:
    """Test a charger that cannot or need not authorize is turned away.

    The API refuses this outright on a charger managed over OCPP, and a
    charger that charges without authorization has nothing to authorize.
    """
    with pytest.raises(ServiceValidationError) as excinfo:
        await hass.services.async_call(
            DOMAIN,
            PeblarService.AUTHORIZE_CHARGE_SESSION,
            {
                "config_entry_id": init_integration.entry_id,
                "uid": "0123456789ABCD",
            },
            blocking=True,
        )

    assert excinfo.value.translation_domain == DOMAIN
    assert excinfo.value.translation_key == translation_key
    mock_peblar.rest_api.return_value.authorize_charge_session.assert_not_called()


async def test_get_charging_schedule(
    hass: HomeAssistant,
    mock_peblar: MagicMock,
    init_integration: MockConfigEntry,
) -> None:
    """Test get_charging_schedule returns every day in a readable form."""
    mock_peblar.scheduled_charging.reset_mock()
    result = await hass.services.async_call(
        DOMAIN,
        PeblarService.GET_CHARGING_SCHEDULE,
        {"config_entry_id": init_integration.entry_id},
        blocking=True,
        return_response=True,
    )

    assert result == {
        "monday": [
            {"start_time": "00:00", "current_limit": 0},
            {"start_time": "23:00", "current_limit": 10},
        ],
        "tuesday": [{"start_time": "01:00", "current_limit": 16}],
        "wednesday": [],
        "thursday": [{"start_time": "07:00", "current_limit": 6}],
        "friday": [{"start_time": "00:00", "current_limit": 0}],
        "saturday": [{"start_time": "09:00", "current_limit": 10}],
        "sunday": [{"start_time": "00:00", "current_limit": 0}],
    }
    mock_peblar.scheduled_charging.assert_called_once_with()


async def test_set_charging_schedule_keeps_other_days(
    hass: HomeAssistant,
    mock_peblar: MagicMock,
    init_integration: MockConfigEntry,
) -> None:
    """Test setting days replaces them and sorts slots, keeping the rest."""
    mock_peblar.scheduled_charging.reset_mock()
    await hass.services.async_call(
        DOMAIN,
        PeblarService.SET_CHARGING_SCHEDULE,
        {
            "config_entry_id": init_integration.entry_id,
            "monday": [
                {"start_time": "23:00:00", "current_limit": 8},
                {"start_time": "00:00", "current_limit": 32},
            ],
        },
        blocking=True,
    )

    mock_peblar.set_scheduled_charging.assert_called_once_with(
        PeblarScheduledCharging(
            monday=[
                PeblarScheduleSlot(current_limit=32, start_time=0),
                PeblarScheduleSlot(current_limit=8, start_time=23 * 60),
            ],
            tuesday=[PeblarScheduleSlot(current_limit=16, start_time=60)],
            wednesday=[],
            thursday=[PeblarScheduleSlot(current_limit=6, start_time=420)],
            friday=[PeblarScheduleSlot(current_limit=0, start_time=0)],
            saturday=[PeblarScheduleSlot(current_limit=10, start_time=540)],
            sunday=[PeblarScheduleSlot(current_limit=0, start_time=0)],
        )
    )
    mock_peblar.scheduled_charging.assert_called_once_with()

    state = hass.states.get("sensor.peblar_ev_charger_charging_schedule")
    assert state
    assert state.attributes["monday"] == [
        {"start_time": "00:00", "current_limit": 32},
        {"start_time": "23:00", "current_limit": 8},
    ]


async def test_set_charging_schedule_full_week(
    hass: HomeAssistant,
    mock_peblar: MagicMock,
    init_integration: MockConfigEntry,
) -> None:
    """Test a full week is written without reading the current schedule."""
    mock_peblar.scheduled_charging.reset_mock()
    await hass.services.async_call(
        DOMAIN,
        PeblarService.SET_CHARGING_SCHEDULE,
        {
            "config_entry_id": init_integration.entry_id,
            **{
                day: [{"start_time": "00:00", "current_limit": 6}]
                for day in (
                    "monday",
                    "tuesday",
                    "wednesday",
                    "thursday",
                    "friday",
                    "saturday",
                    "sunday",
                )
            },
        },
        blocking=True,
    )

    mock_peblar.set_scheduled_charging.assert_called_once_with(
        PeblarScheduledCharging(
            monday=[PeblarScheduleSlot(current_limit=6, start_time=0)],
            tuesday=[PeblarScheduleSlot(current_limit=6, start_time=0)],
            wednesday=[PeblarScheduleSlot(current_limit=6, start_time=0)],
            thursday=[PeblarScheduleSlot(current_limit=6, start_time=0)],
            friday=[PeblarScheduleSlot(current_limit=6, start_time=0)],
            saturday=[PeblarScheduleSlot(current_limit=6, start_time=0)],
            sunday=[PeblarScheduleSlot(current_limit=6, start_time=0)],
        )
    )
    mock_peblar.scheduled_charging.assert_not_called()


async def test_set_charging_schedule_serializes_concurrent_updates(
    hass: HomeAssistant,
    mock_peblar: MagicMock,
    init_integration: MockConfigEntry,
) -> None:
    """Test concurrent schedule updates do not overwrite each other."""
    current_schedule: PeblarScheduledCharging = (
        mock_peblar.scheduled_charging.return_value
    )
    read_started = asyncio.Event()
    release_read = asyncio.Event()
    first_read = True

    async def _read_schedule() -> PeblarScheduledCharging:
        nonlocal first_read
        schedule = current_schedule
        if first_read:
            first_read = False
            read_started.set()
            await release_read.wait()
        return schedule

    async def _write_schedule(schedule: PeblarScheduledCharging) -> None:
        nonlocal current_schedule
        await asyncio.sleep(0)
        current_schedule = schedule

    mock_peblar.scheduled_charging.reset_mock()
    mock_peblar.scheduled_charging.side_effect = _read_schedule
    mock_peblar.set_scheduled_charging.side_effect = _write_schedule

    first = asyncio.create_task(
        hass.services.async_call(
            DOMAIN,
            PeblarService.SET_CHARGING_SCHEDULE,
            {
                "config_entry_id": init_integration.entry_id,
                "monday": [{"start_time": "00:00", "current_limit": 16}],
            },
            blocking=True,
        )
    )
    await read_started.wait()
    second = asyncio.create_task(
        hass.services.async_call(
            DOMAIN,
            PeblarService.SET_CHARGING_SCHEDULE,
            {
                "config_entry_id": init_integration.entry_id,
                "tuesday": [{"start_time": "00:00", "current_limit": 10}],
            },
            blocking=True,
        )
    )
    try:
        for _ in range(10):
            await asyncio.sleep(0)
        assert mock_peblar.scheduled_charging.call_count == 1
    finally:
        release_read.set()
    await asyncio.gather(first, second)

    assert current_schedule.monday == [
        PeblarScheduleSlot(current_limit=16, start_time=0)
    ]
    assert current_schedule.tuesday == [
        PeblarScheduleSlot(current_limit=10, start_time=0)
    ]


@pytest.mark.parametrize(
    "mock_peblar", [{"ScheduledChargingAllowed": False}], indirect=True
)
@pytest.mark.parametrize(
    ("service", "service_data", "return_response"),
    [
        (PeblarService.GET_CHARGING_SCHEDULE, {}, True),
        (PeblarService.SET_CHARGING_SCHEDULE, SCHEDULE_SERVICE_DATA, False),
    ],
    ids=["get", "set"],
)
async def test_charging_schedule_is_refused(
    hass: HomeAssistant,
    mock_peblar: MagicMock,
    init_integration: MockConfigEntry,
    service: str,
    service_data: dict[str, Any],
    return_response: bool,
) -> None:
    """Test a charger that does not allow scheduled charging is turned away."""
    mock_peblar.scheduled_charging.reset_mock()
    with pytest.raises(ServiceValidationError) as excinfo:
        await hass.services.async_call(
            DOMAIN,
            service,
            {"config_entry_id": init_integration.entry_id, **service_data},
            blocking=True,
            return_response=return_response,
        )

    assert excinfo.value.translation_domain == DOMAIN
    assert excinfo.value.translation_key == "scheduled_charging_not_allowed"
    mock_peblar.scheduled_charging.assert_not_called()
    mock_peblar.set_scheduled_charging.assert_not_called()


@pytest.mark.parametrize(
    "day_data",
    [
        [{"start_time": "00:00:30", "current_limit": 6}],
        [{"start_time": "00:00:00:00", "current_limit": 6}],
        [{"start_time": time(0, 0, tzinfo=UTC), "current_limit": 6}],
        [{"start_time": "00:00", "current_limit": -1}],
        [{"start_time": "00:00", "current_limit": 33}],
        [{"start_time": "00:00", "current_limit": 6.5}],
    ],
    ids=[
        "seconds",
        "extra time segment",
        "time zone",
        "negative limit",
        "above maximum",
        "fractional limit",
    ],
)
async def test_set_charging_schedule_rejects_invalid_slots(
    hass: HomeAssistant,
    mock_peblar: MagicMock,
    init_integration: MockConfigEntry,
    day_data: list[dict[str, Any]],
) -> None:
    """Test invalid schedule slots are rejected before reaching the charger."""
    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            PeblarService.SET_CHARGING_SCHEDULE,
            {
                "config_entry_id": init_integration.entry_id,
                "monday": day_data,
            },
            blocking=True,
        )

    mock_peblar.set_scheduled_charging.assert_not_called()
