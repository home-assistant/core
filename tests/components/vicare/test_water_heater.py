"""Test ViCare water heater entity."""

from typing import Any
from unittest.mock import patch

import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from PyViCare.PyViCareUtils import (
    PyViCareCommandError,
    PyViCareInternalServerError,
    PyViCareNotSupportedFeatureError,
    PyViCareRateLimitError,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.vicare.const import DOMAIN
from homeassistant.const import ATTR_ENTITY_ID, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_component import async_update_entity

from . import MODULE, setup_integration
from .conftest import Fixture, MockPyViCare

ENTITY_WATER_HEATER = "water_heater.model0_domestic_hot_water"
CIRCULATION_SCHEDULE_FIXTURES = [Fixture({"type:heatpump"}, "vicare/Vitocal250A.json")]


async def _setup_water_heater(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_vicare: MockPyViCare
) -> None:
    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=mock_vicare),
        patch(f"{MODULE}.PLATFORMS", [Platform.WATER_HEATER]),
    ):
        await setup_integration(hass, mock_config_entry)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    await _setup_water_heater(
        hass,
        mock_config_entry,
        MockPyViCare([Fixture({"type:boiler"}, "vicare/Vitodens300W.json")]),
    )

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_dhw_active_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test water heater uses direct DHW status for on/off state."""
    await _setup_water_heater(
        hass,
        mock_config_entry,
        MockPyViCare([Fixture({"type:boiler"}, "vicare/Vitodens300W.json")]),
    )
    await async_update_entity(hass, ENTITY_WATER_HEATER)

    state = hass.states.get(ENTITY_WATER_HEATER)
    assert state.state == "on"


async def test_get_circulation_schedule(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test reading the DHW circulation schedule."""
    await _setup_water_heater(
        hass, mock_config_entry, MockPyViCare(CIRCULATION_SCHEDULE_FIXTURES)
    )

    response = await hass.services.async_call(
        DOMAIN,
        "get_circulation_schedule",
        {ATTR_ENTITY_ID: ENTITY_WATER_HEATER},
        blocking=True,
        return_response=True,
    )

    assert response == snapshot


async def test_set_circulation_schedule(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setting the circulation schedule only replaces the passed days."""
    mock_vicare = MockPyViCare(CIRCULATION_SCHEDULE_FIXTURES)
    await _setup_water_heater(hass, mock_config_entry, mock_vicare)
    device = mock_vicare.devices[0]
    current = device.service.getProperty(
        device.accessor, "heating.dhw.pumps.circulation.schedule"
    )["properties"]["entries"]["value"]

    await hass.services.async_call(
        DOMAIN,
        "set_circulation_schedule",
        {
            ATTR_ENTITY_ID: ENTITY_WATER_HEATER,
            "monday": [
                {"from": "06:00:00", "to": "08:30", "mode": "on"},
                {"from": "22:00", "to": "24:00", "mode": "on"},
            ],
            "tuesday": [{"from": "23:00:00", "to": "24:00:00", "mode": "on"}],
            "wednesday": [{"from": "18:00", "to": "00:00", "mode": "on"}],
            "sunday": [],
        },
        blocking=True,
    )

    device.service.setProperty.assert_called_once_with(
        device.accessor,
        "heating.dhw.pumps.circulation.schedule",
        "setSchedule",
        {
            "newSchedule": {
                **current,
                "mon": [
                    {"start": "06:00", "end": "08:30", "mode": "on", "position": 0},
                    {"start": "22:00", "end": "24:00", "mode": "on", "position": 1},
                ],
                "tue": [
                    {"start": "23:00", "end": "24:00", "mode": "on", "position": 0}
                ],
                "wed": [
                    {"start": "18:00", "end": "24:00", "mode": "on", "position": 0}
                ],
                "sun": [],
            }
        },
    )


@pytest.mark.parametrize(
    "fixture",
    [
        pytest.param("vicare/Vitocal250A.json", id="vitocal250a"),
        pytest.param("vicare/Vitocal222G_Vitovent300W.json", id="vitocal222g"),
    ],
)
async def test_circulation_schedule_round_trip(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fixture: str,
) -> None:
    """Test the schedule returned by get can be passed to set unchanged."""
    mock_vicare = MockPyViCare([Fixture({"type:heatpump"}, fixture)])
    await _setup_water_heater(hass, mock_config_entry, mock_vicare)
    device = mock_vicare.devices[0]
    current = device.service.getProperty(
        device.accessor, "heating.dhw.pumps.circulation.schedule"
    )["properties"]["entries"]["value"]

    response = await hass.services.async_call(
        DOMAIN,
        "get_circulation_schedule",
        {ATTR_ENTITY_ID: ENTITY_WATER_HEATER},
        blocking=True,
        return_response=True,
    )
    await hass.services.async_call(
        DOMAIN,
        "set_circulation_schedule",
        {ATTR_ENTITY_ID: ENTITY_WATER_HEATER, **response[ENTITY_WATER_HEATER]},
        blocking=True,
    )

    device.service.setProperty.assert_called_once_with(
        device.accessor,
        "heating.dhw.pumps.circulation.schedule",
        "setSchedule",
        {"newSchedule": current},
    )


@pytest.mark.parametrize(
    "slot",
    [
        pytest.param({"from": "06:05", "to": "08:00", "mode": "on"}, id="off_grid"),
        pytest.param(
            {"from": "06:00:30", "to": "08:00", "mode": "on"}, id="with_seconds"
        ),
        pytest.param({"from": "25:00", "to": "08:00", "mode": "on"}, id="bad_hour"),
        pytest.param(
            {"from": "08:00", "to": "06:00", "mode": "on"}, id="to_before_from"
        ),
        pytest.param({"from": "06:00", "to": "06:00", "mode": "on"}, id="empty_range"),
        pytest.param({"from": "06:00", "to": "08:00"}, id="missing_mode"),
        pytest.param(
            {"from": "06:00", "to": "08:00", "mode": "5/25-cycles"}, id="vicare_mode"
        ),
    ],
)
async def test_set_circulation_schedule_invalid_slot(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    slot: dict[str, str],
) -> None:
    """Test invalid slots are rejected by the service schema."""
    await _setup_water_heater(
        hass, mock_config_entry, MockPyViCare(CIRCULATION_SCHEDULE_FIXTURES)
    )

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "set_circulation_schedule",
            {ATTR_ENTITY_ID: ENTITY_WATER_HEATER, "monday": [slot]},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("side_effect", "message"),
    [
        pytest.param(
            PyViCareCommandError("invalid mode"),
            'Unable to set the circulation schedule: Command failed with message "invalid mode"',
            id="command_error",
        ),
        pytest.param(
            PyViCareInternalServerError(
                {"statusCode": 0, "message": "unreachable", "viErrorId": "n/a"}
            ),
            "Unable to communicate with the ViCare API",
            id="server_error",
        ),
        pytest.param(
            PyViCareRateLimitError(
                {
                    "extendedPayload": {
                        "name": "rate limit",
                        "requestCountLimit": 1450,
                        "limitReset": 1584462010106,
                    }
                }
            ),
            "Unable to communicate with the ViCare API",
            id="rate_limit",
        ),
    ],
)
async def test_set_circulation_schedule_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    side_effect: Exception,
    message: str,
) -> None:
    """Test a failing schedule write is reported to the user."""
    mock_vicare = MockPyViCare(CIRCULATION_SCHEDULE_FIXTURES)
    await _setup_water_heater(hass, mock_config_entry, mock_vicare)
    mock_vicare.devices[0].service.setProperty.side_effect = side_effect

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            "set_circulation_schedule",
            {
                ATTR_ENTITY_ID: ENTITY_WATER_HEATER,
                "monday": [{"from": "06:00", "to": "08:00", "mode": "on"}],
            },
            blocking=True,
        )
    assert str(exc_info.value) == message


async def test_get_circulation_schedule_api_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a failing schedule read is reported to the user."""
    mock_vicare = MockPyViCare(CIRCULATION_SCHEDULE_FIXTURES)
    await _setup_water_heater(hass, mock_config_entry, mock_vicare)

    with (
        patch.object(
            mock_vicare.devices[0].service,
            "getProperty",
            side_effect=PyViCareInternalServerError(
                {"statusCode": 0, "message": "unreachable", "viErrorId": "n/a"}
            ),
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            DOMAIN,
            "get_circulation_schedule",
            {ATTR_ENTITY_ID: ENTITY_WATER_HEATER},
            blocking=True,
            return_response=True,
        )
    assert exc_info.value.translation_key == "api_error"


@pytest.mark.parametrize(
    ("service", "data", "return_response"),
    [
        pytest.param("get_circulation_schedule", {}, True, id="get"),
        pytest.param(
            "set_circulation_schedule",
            {"monday": [{"from": "06:00", "to": "08:00", "mode": "on"}]},
            False,
            id="set",
        ),
    ],
)
async def test_circulation_schedule_not_supported(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    service: str,
    data: dict[str, Any],
    return_response: bool,
) -> None:
    """Test devices without a circulation schedule raise a validation error."""
    await _setup_water_heater(
        hass,
        mock_config_entry,
        MockPyViCare([Fixture({"type:boiler"}, "vicare/Vitodens300W.json")]),
    )

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            service,
            {ATTR_ENTITY_ID: ENTITY_WATER_HEATER, **data},
            blocking=True,
            return_response=return_response,
        )
    assert exc_info.value.translation_key == "circulation_schedule_not_supported"


async def test_set_circulation_schedule_unsupported_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a mode the device does not support is rejected before sending."""
    mock_vicare = MockPyViCare(CIRCULATION_SCHEDULE_FIXTURES)
    await _setup_water_heater(hass, mock_config_entry, mock_vicare)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            "set_circulation_schedule",
            {
                ATTR_ENTITY_ID: ENTITY_WATER_HEATER,
                "monday": [{"from": "06:00", "to": "08:00", "mode": "cycles_5_25"}],
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "circulation_mode_not_supported"
    assert exc_info.value.translation_placeholders == {
        "mode": "cycles_5_25",
        "modes": "on",
    }
    mock_vicare.devices[0].service.setProperty.assert_not_called()


async def test_set_circulation_schedule_read_only(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a readable schedule without a set command raises a validation error."""
    mock_vicare = MockPyViCare(CIRCULATION_SCHEDULE_FIXTURES)
    await _setup_water_heater(hass, mock_config_entry, mock_vicare)

    with (
        patch(
            "PyViCare.PyViCareHeatingDevice.HeatingDevice."
            "getDomesticHotWaterCirculationScheduleModes",
            side_effect=PyViCareNotSupportedFeatureError("setSchedule"),
        ),
        pytest.raises(ServiceValidationError) as exc_info,
    ):
        await hass.services.async_call(
            DOMAIN,
            "set_circulation_schedule",
            {
                ATTR_ENTITY_ID: ENTITY_WATER_HEATER,
                "monday": [{"from": "06:00", "to": "08:00", "mode": "on"}],
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "circulation_schedule_not_supported"
    mock_vicare.devices[0].service.setProperty.assert_not_called()


HOT_WATER_SCHEDULE_FIXTURES = [Fixture({"type:heatpump"}, "vicare/Vitocal250A.json")]


async def test_get_hot_water_schedule(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test reading the domestic hot water schedule."""
    await _setup_water_heater(
        hass, mock_config_entry, MockPyViCare(HOT_WATER_SCHEDULE_FIXTURES)
    )

    response = await hass.services.async_call(
        DOMAIN,
        "get_hot_water_schedule",
        {ATTR_ENTITY_ID: ENTITY_WATER_HEATER},
        blocking=True,
        return_response=True,
    )

    assert response == snapshot


async def test_set_hot_water_schedule(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setting the hot water schedule only replaces the passed days."""
    mock_vicare = MockPyViCare(HOT_WATER_SCHEDULE_FIXTURES)
    await _setup_water_heater(hass, mock_config_entry, mock_vicare)
    device = mock_vicare.devices[0]
    current = device.service.getProperty(device.accessor, "heating.dhw.schedule")[
        "properties"
    ]["entries"]["value"]

    await hass.services.async_call(
        DOMAIN,
        "set_hot_water_schedule",
        {
            ATTR_ENTITY_ID: ENTITY_WATER_HEATER,
            "monday": [
                {"from": "13:00", "to": "15:00", "mode": "on"},
                {"from": "05:30:00", "to": "07:00", "mode": "on"},
            ],
            "tuesday": [{"from": "22:00", "to": "00:00", "mode": "on"}],
            "sunday": [],
        },
        blocking=True,
    )

    device.service.setProperty.assert_called_once_with(
        device.accessor,
        "heating.dhw.schedule",
        "setSchedule",
        {
            "newSchedule": {
                **current,
                "mon": [
                    {"start": "13:00", "end": "15:00", "mode": "on", "position": 0},
                    {"start": "05:30", "end": "07:00", "mode": "on", "position": 1},
                ],
                "tue": [
                    {"start": "22:00", "end": "24:00", "mode": "on", "position": 0}
                ],
                "sun": [],
            }
        },
    )


@pytest.mark.parametrize(
    "fixture",
    [
        pytest.param("vicare/Vitocal250A.json", id="vitocal250a"),
        pytest.param("vicare/Vitocal222G_Vitovent300W.json", id="vitocal222g"),
    ],
)
async def test_hot_water_schedule_round_trip(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fixture: str,
) -> None:
    """Test the schedule returned by get can be passed to set unchanged."""
    mock_vicare = MockPyViCare([Fixture({"type:heatpump"}, fixture)])
    await _setup_water_heater(hass, mock_config_entry, mock_vicare)
    device = mock_vicare.devices[0]
    current = device.service.getProperty(device.accessor, "heating.dhw.schedule")[
        "properties"
    ]["entries"]["value"]

    response = await hass.services.async_call(
        DOMAIN,
        "get_hot_water_schedule",
        {ATTR_ENTITY_ID: ENTITY_WATER_HEATER},
        blocking=True,
        return_response=True,
    )
    await hass.services.async_call(
        DOMAIN,
        "set_hot_water_schedule",
        {ATTR_ENTITY_ID: ENTITY_WATER_HEATER, **response[ENTITY_WATER_HEATER]},
        blocking=True,
    )

    device.service.setProperty.assert_called_once_with(
        device.accessor,
        "heating.dhw.schedule",
        "setSchedule",
        {"newSchedule": current},
    )


async def test_set_hot_water_schedule_overlap_allowed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test overlapping slots and other modes are sent when the device allows them."""
    mock_vicare = MockPyViCare(
        [Fixture({"type:heatpump"}, "vicare/Vitocal222G_Vitovent300W.json")]
    )
    await _setup_water_heater(hass, mock_config_entry, mock_vicare)

    await hass.services.async_call(
        DOMAIN,
        "set_hot_water_schedule",
        {
            ATTR_ENTITY_ID: ENTITY_WATER_HEATER,
            "monday": [
                {"from": "05:30", "to": "22:00", "mode": "normal"},
                {"from": "06:00", "to": "07:00", "mode": "temp_2"},
                {"from": "18:00", "to": "19:00", "mode": "top"},
            ],
        },
        blocking=True,
    )

    new_schedule = mock_vicare.devices[0].service.setProperty.call_args.args[3][
        "newSchedule"
    ]
    assert [slot["mode"] for slot in new_schedule["mon"]] == [
        "normal",
        "temp-2",
        "top",
    ]


async def test_set_hot_water_schedule_resolution(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test times are checked against the resolution the device reports."""
    mock_vicare = MockPyViCare(HOT_WATER_SCHEDULE_FIXTURES)
    await _setup_water_heater(hass, mock_config_entry, mock_vicare)
    device = mock_vicare.devices[0]
    device.service.getProperty(device.accessor, "heating.dhw.schedule")["commands"][
        "setSchedule"
    ]["params"]["newSchedule"]["constraints"]["resolution"] = 5

    await hass.services.async_call(
        DOMAIN,
        "set_hot_water_schedule",
        {
            ATTR_ENTITY_ID: ENTITY_WATER_HEATER,
            "monday": [{"from": "06:05", "to": "06:55", "mode": "on"}],
        },
        blocking=True,
    )

    device.service.setProperty.assert_called_once()


@pytest.mark.parametrize(
    "slot",
    [
        pytest.param(
            {"from": "06:00:30", "to": "08:00", "mode": "on"}, id="with_seconds"
        ),
        pytest.param({"from": "25:00", "to": "08:00", "mode": "on"}, id="bad_hour"),
        pytest.param(
            {"from": "08:00", "to": "06:00", "mode": "on"}, id="to_before_from"
        ),
        pytest.param({"from": "06:00", "to": "08:00"}, id="missing_mode"),
        pytest.param(
            {"from": "06:00", "to": "08:00", "mode": "temp-2"}, id="vicare_mode"
        ),
    ],
)
async def test_set_hot_water_schedule_invalid_slot(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    slot: dict[str, str],
) -> None:
    """Test invalid slots are rejected by the service schema."""
    await _setup_water_heater(
        hass, mock_config_entry, MockPyViCare(HOT_WATER_SCHEDULE_FIXTURES)
    )

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "set_hot_water_schedule",
            {ATTR_ENTITY_ID: ENTITY_WATER_HEATER, "monday": [slot]},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("slots", "translation_key", "placeholders"),
    [
        pytest.param(
            [{"from": "06:00", "to": "08:00", "mode": "top"}],
            "schedule_mode_not_supported",
            {"mode": "top", "modes": "on"},
            id="unsupported_mode",
        ),
        pytest.param(
            [
                {"from": f"0{hour}:00", "to": f"0{hour}:30", "mode": "on"}
                for hour in range(5)
            ],
            "schedule_too_many_slots",
            {"day": "monday", "max_entries": "4"},
            id="too_many_slots",
        ),
        pytest.param(
            [
                {"from": "06:00", "to": "08:00", "mode": "on"},
                {"from": "07:00", "to": "09:00", "mode": "on"},
            ],
            "schedule_slots_overlap",
            {"day": "monday"},
            id="overlap",
        ),
        pytest.param(
            [{"from": "06:05", "to": "08:00", "mode": "on"}],
            "schedule_time_off_grid",
            {"time": "06:05", "resolution": "10"},
            id="off_grid",
        ),
    ],
)
async def test_set_hot_water_schedule_constraint_violation(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    slots: list[dict[str, str]],
    translation_key: str,
    placeholders: dict[str, str],
) -> None:
    """Test slots the device does not allow are rejected before sending."""
    mock_vicare = MockPyViCare(HOT_WATER_SCHEDULE_FIXTURES)
    await _setup_water_heater(hass, mock_config_entry, mock_vicare)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            "set_hot_water_schedule",
            {ATTR_ENTITY_ID: ENTITY_WATER_HEATER, "monday": slots},
            blocking=True,
        )
    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == placeholders
    mock_vicare.devices[0].service.setProperty.assert_not_called()


@pytest.mark.parametrize(
    ("side_effect", "message"),
    [
        pytest.param(
            PyViCareCommandError("invalid schedule"),
            'Unable to set the domestic hot water schedule: Command failed with message "invalid schedule"',
            id="command_error",
        ),
        pytest.param(
            PyViCareInternalServerError(
                {"statusCode": 0, "message": "unreachable", "viErrorId": "n/a"}
            ),
            "Unable to communicate with the ViCare API",
            id="server_error",
        ),
    ],
)
async def test_set_hot_water_schedule_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    side_effect: Exception,
    message: str,
) -> None:
    """Test a failing schedule write is reported to the user."""
    mock_vicare = MockPyViCare(HOT_WATER_SCHEDULE_FIXTURES)
    await _setup_water_heater(hass, mock_config_entry, mock_vicare)
    mock_vicare.devices[0].service.setProperty.side_effect = side_effect

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            "set_hot_water_schedule",
            {
                ATTR_ENTITY_ID: ENTITY_WATER_HEATER,
                "monday": [{"from": "06:00", "to": "08:00", "mode": "on"}],
            },
            blocking=True,
        )
    assert str(exc_info.value) == message


@pytest.mark.parametrize(
    ("service", "data", "return_response"),
    [
        pytest.param("get_hot_water_schedule", {}, True, id="get"),
        pytest.param(
            "set_hot_water_schedule",
            {"monday": [{"from": "06:00", "to": "08:00", "mode": "on"}]},
            False,
            id="set",
        ),
    ],
)
async def test_hot_water_schedule_not_supported(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    service: str,
    data: dict[str, Any],
    return_response: bool,
) -> None:
    """Test devices without a hot water schedule raise a validation error."""
    await _setup_water_heater(
        hass,
        mock_config_entry,
        MockPyViCare([Fixture({"type:boiler"}, "vicare/Vitodens300W.json")]),
    )

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            service,
            {ATTR_ENTITY_ID: ENTITY_WATER_HEATER, **data},
            blocking=True,
            return_response=return_response,
        )
    assert exc_info.value.translation_key == "hot_water_schedule_not_supported"


async def test_set_hot_water_schedule_read_only(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a readable schedule without a set command raises a validation error."""
    mock_vicare = MockPyViCare(HOT_WATER_SCHEDULE_FIXTURES)
    await _setup_water_heater(hass, mock_config_entry, mock_vicare)
    device = mock_vicare.devices[0]
    del device.service.getProperty(device.accessor, "heating.dhw.schedule")["commands"][
        "setSchedule"
    ]

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            "set_hot_water_schedule",
            {
                ATTR_ENTITY_ID: ENTITY_WATER_HEATER,
                "monday": [{"from": "06:00", "to": "08:00", "mode": "on"}],
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "hot_water_schedule_not_supported"
    device.service.setProperty.assert_not_called()
