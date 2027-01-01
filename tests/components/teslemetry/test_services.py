"""Test the Teslemetry services."""

from copy import deepcopy
from datetime import time
from typing import Any
from unittest.mock import AsyncMock, patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion
from tesla_fleet_api.const import NavigationOrder, Scope
from tesla_fleet_api.exceptions import InvalidResource
from tesla_fleet_api.tesla.powerwall import (
    PowerwallCommandError,
    PowerwallConnectionError,
    PowerwallError,
    PowerwallNotSupportedError,
    PowerwallProtocolError,
)

from homeassistant.components.teslemetry.const import (
    CONF_SITE_ID,
    DOMAIN,
    SUBENTRY_TYPE_ENERGY_SITE,
)
from homeassistant.components.teslemetry.services import (
    TeslemetryService,
    TeslemetryServiceArgument,
)
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.const import (
    CONF_HOST,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_PASSWORD,
    CommonServiceArgument,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.util.yaml import parse_yaml

from . import mock_config_entry, setup_platform
from .const import CHARGING_HISTORY, COMMAND_ERROR, COMMAND_OK, METADATA, SITE_INFO, VIN

lat = -27.9699373
lon = 153.3726526

SITE_ID = 123456

# PowerwallClient parses the PEM at construction time, so tests
# that build one need a real (if undersized, for speed) RSA key rather than
# arbitrary bytes.
_TEST_RSA_KEY_PEM = rsa.generate_private_key(
    public_exponent=65537, key_size=1024
).private_bytes(
    encoding=serialization.Encoding.PEM,
    format=serialization.PrivateFormat.TraditionalOpenSSL,
    encryption_algorithm=serialization.NoEncryption(),
)

LOCAL_BATTERY_SERVICES = [
    pytest.param(
        TeslemetryService.DISPATCH_BATTERY_POWER,
        {
            TeslemetryServiceArgument.POWER: -5000,
            TeslemetryServiceArgument.DURATION: 1800,
        },
        "dispatch_battery_power",
        id="dispatch_battery_power",
    ),
    pytest.param(
        TeslemetryService.RESUME_BATTERY_OPERATION,
        {},
        "resume_battery_operation",
        id="resume_battery_operation",
    ),
]


PAIRED_SITE = ConfigSubentryData(
    subentry_type=SUBENTRY_TYPE_ENERGY_SITE,
    unique_id=str(SITE_ID),
    title="Energy Site",
    data={
        CONF_SITE_ID: SITE_ID,
        CONF_HOST: "192.168.91.1",
        CONF_PASSWORD: "abcde",
    },
)


async def _setup_site(
    hass: HomeAssistant, subentries: list[ConfigSubentryData]
) -> MockConfigEntry:
    """Set up an entry whose energy site has the given local-control subentry."""
    entry = mock_config_entry()
    entry = MockConfigEntry(
        domain=entry.domain,
        version=entry.version,
        minor_version=entry.minor_version,
        unique_id=entry.unique_id,
        data=dict(entry.data),
        subentries_data=subentries,
    )
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.teslemetry._async_get_rsa_key_pem",
            return_value=_TEST_RSA_KEY_PEM,
        ),
        patch("homeassistant.components.teslemetry.PLATFORMS", []),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_services(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Tests that the custom services are correct."""

    await setup_platform(hass)

    # Get a vehicle device ID
    vehicle_device = entity_registry.async_get("sensor.test_charging").device_id
    energy_device = entity_registry.async_get(
        "sensor.energy_site_battery_power"
    ).device_id

    # Test set_scheduled_charging with enable=False (time should default to 0)
    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.set_scheduled_charging",
        return_value=COMMAND_OK,
    ) as set_scheduled_charging_off:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.SET_SCHEDULED_CHARGING,
            {
                CommonServiceArgument.DEVICE_ID: vehicle_device,
                TeslemetryServiceArgument.ENABLE: False,
            },
            blocking=True,
        )
        set_scheduled_charging_off.assert_called_once_with(enable=False, time=0)

    # Test set_scheduled_departure with enable=False (times should default to 0)
    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.set_scheduled_departure",
        return_value=COMMAND_OK,
    ) as set_scheduled_departure_off:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.SET_SCHEDULED_DEPARTURE,
            {
                CommonServiceArgument.DEVICE_ID: vehicle_device,
                TeslemetryServiceArgument.ENABLE: False,
            },
            blocking=True,
        )
        set_scheduled_departure_off.assert_called_once_with(
            False, False, False, 0, False, False, 0
        )

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.navigation_gps_request",
        return_value=COMMAND_OK,
    ) as navigation_gps_request:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.NAVIGATION_GPS_REQUEST,
            {
                CommonServiceArgument.DEVICE_ID: vehicle_device,
                TeslemetryServiceArgument.GPS: {
                    CONF_LATITUDE: lat,
                    CONF_LONGITUDE: lon,
                },
            },
            blocking=True,
        )
        navigation_gps_request.assert_called_once()

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.set_scheduled_charging",
        return_value=COMMAND_OK,
    ) as set_scheduled_charging:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.SET_SCHEDULED_CHARGING,
            {
                CommonServiceArgument.DEVICE_ID: vehicle_device,
                TeslemetryServiceArgument.ENABLE: True,
                TeslemetryServiceArgument.TIME: "06:00",  # 6:00 AM
            },
            blocking=True,
        )
        set_scheduled_charging.assert_called_once()

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.set_scheduled_departure",
        return_value=COMMAND_OK,
    ) as set_scheduled_departure:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.SET_SCHEDULED_DEPARTURE,
            {
                CommonServiceArgument.DEVICE_ID: vehicle_device,
                TeslemetryServiceArgument.ENABLE: True,
                TeslemetryServiceArgument.PRECONDITIONING_ENABLED: True,
                TeslemetryServiceArgument.PRECONDITIONING_WEEKDAYS_ONLY: False,
                TeslemetryServiceArgument.DEPARTURE_TIME: "06:00",  # 6:00 AM
                TeslemetryServiceArgument.OFF_PEAK_CHARGING_ENABLED: True,
                TeslemetryServiceArgument.OFF_PEAK_CHARGING_WEEKDAYS_ONLY: False,
                TeslemetryServiceArgument.END_OFF_PEAK_TIME: "05:00",  # 5:00 AM
            },
            blocking=True,
        )
        set_scheduled_departure.assert_called_once()

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.set_valet_mode",
        return_value=COMMAND_OK,
    ) as set_valet_mode:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.VALET_MODE,
            {
                CommonServiceArgument.DEVICE_ID: vehicle_device,
                TeslemetryServiceArgument.ENABLE: True,
                TeslemetryServiceArgument.PIN: 1234,
            },
            blocking=True,
        )
        set_valet_mode.assert_called_once()

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.speed_limit_activate",
        return_value=COMMAND_OK,
    ) as speed_limit_activate:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.SPEED_LIMIT,
            {
                CommonServiceArgument.DEVICE_ID: vehicle_device,
                TeslemetryServiceArgument.ENABLE: True,
                TeslemetryServiceArgument.PIN: 1234,
            },
            blocking=True,
        )
        speed_limit_activate.assert_called_once()

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.speed_limit_deactivate",
        return_value=COMMAND_OK,
    ) as speed_limit_deactivate:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.SPEED_LIMIT,
            {
                CommonServiceArgument.DEVICE_ID: vehicle_device,
                TeslemetryServiceArgument.ENABLE: False,
                TeslemetryServiceArgument.PIN: 1234,
            },
            blocking=True,
        )
        speed_limit_deactivate.assert_called_once()

    with patch(
        "tesla_fleet_api.teslemetry.EnergySite.time_of_use_settings",
        return_value=COMMAND_OK,
    ) as set_time_of_use:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.TIME_OF_USE,
            {
                CommonServiceArgument.DEVICE_ID: energy_device,
                TeslemetryServiceArgument.TOU_SETTINGS: {"utility": "test"},
            },
            blocking=True,
        )
        set_time_of_use.assert_called_once_with({"utility": "test"})

    # Test that tariff_content_v2 wrapper is unwrapped before passing to SDK
    with patch(
        "tesla_fleet_api.teslemetry.EnergySite.time_of_use_settings",
        return_value=COMMAND_OK,
    ) as set_time_of_use:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.TIME_OF_USE,
            {
                CommonServiceArgument.DEVICE_ID: energy_device,
                TeslemetryServiceArgument.TOU_SETTINGS: {
                    "tariff_content_v2": {"utility": "test"},
                },
            },
            blocking=True,
        )
        set_time_of_use.assert_called_once_with({"utility": "test"})

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.add_charge_schedule",
        return_value=COMMAND_OK,
    ) as add_charge_schedule:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.ADD_CHARGE_SCHEDULE,
            {
                CommonServiceArgument.DEVICE_ID: vehicle_device,
                TeslemetryServiceArgument.DAYS_OF_WEEK: ["Monday", "Tuesday"],
                TeslemetryServiceArgument.ENABLE: True,
                TeslemetryServiceArgument.LOCATION: {
                    CONF_LATITUDE: lat,
                    CONF_LONGITUDE: lon,
                },
                TeslemetryServiceArgument.START_TIME: time(7, 0, 0),  # 7:00 AM
                TeslemetryServiceArgument.END_TIME: time(18, 0, 0),  # 6:00 PM
                TeslemetryServiceArgument.ONE_TIME: False,
                TeslemetryServiceArgument.NAME: "Test Schedule",
            },
            blocking=True,
        )
        add_charge_schedule.assert_called_once()

    # Test add_charge_schedule with minimal required parameters
    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.add_charge_schedule",
        return_value=COMMAND_OK,
    ) as add_charge_schedule_minimal:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.ADD_CHARGE_SCHEDULE,
            {
                CommonServiceArgument.DEVICE_ID: vehicle_device,
                TeslemetryServiceArgument.DAYS_OF_WEEK: ["Monday", "Tuesday"],
                TeslemetryServiceArgument.ENABLE: True,
            },
            blocking=True,
        )
        add_charge_schedule_minimal.assert_called_once()

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.remove_charge_schedule",
        return_value=COMMAND_OK,
    ) as remove_charge_schedule:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.REMOVE_CHARGE_SCHEDULE,
            {
                CommonServiceArgument.DEVICE_ID: vehicle_device,
                TeslemetryServiceArgument.ID: 123,
            },
            blocking=True,
        )
        remove_charge_schedule.assert_called_once()

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.add_precondition_schedule",
        return_value=COMMAND_OK,
    ) as add_precondition_schedule:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.ADD_PRECONDITION_SCHEDULE,
            {
                CommonServiceArgument.DEVICE_ID: vehicle_device,
                TeslemetryServiceArgument.DAYS_OF_WEEK: ["Monday", "Tuesday"],
                TeslemetryServiceArgument.ENABLE: True,
                TeslemetryServiceArgument.LOCATION: {
                    CONF_LATITUDE: lat,
                    CONF_LONGITUDE: lon,
                },
                TeslemetryServiceArgument.PRECONDITION_TIME: time(7, 0, 0),  # 7:00 AM
                TeslemetryServiceArgument.ONE_TIME: False,
                TeslemetryServiceArgument.NAME: "Test Precondition Schedule",
            },
            blocking=True,
        )
        add_precondition_schedule.assert_called_once()

    # Test add_precondition_schedule with minimal required parameters
    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.add_precondition_schedule",
        return_value=COMMAND_OK,
    ) as add_precondition_schedule_minimal:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.ADD_PRECONDITION_SCHEDULE,
            {
                CommonServiceArgument.DEVICE_ID: vehicle_device,
                TeslemetryServiceArgument.DAYS_OF_WEEK: ["Monday", "Tuesday"],
                TeslemetryServiceArgument.ENABLE: True,
                TeslemetryServiceArgument.PRECONDITION_TIME: time(8, 0, 0),  # 8:00 AM
            },
            blocking=True,
        )
        add_precondition_schedule_minimal.assert_called_once()

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.remove_precondition_schedule",
        return_value=COMMAND_OK,
    ) as remove_precondition_schedule:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.REMOVE_PRECONDITION_SCHEDULE,
            {
                CommonServiceArgument.DEVICE_ID: vehicle_device,
                TeslemetryServiceArgument.ID: 123,
            },
            blocking=True,
        )
        remove_precondition_schedule.assert_called_once()

    with (
        patch(
            "tesla_fleet_api.teslemetry.EnergySite.time_of_use_settings",
            return_value=COMMAND_ERROR,
        ) as set_time_of_use,
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.TIME_OF_USE,
            {
                CommonServiceArgument.DEVICE_ID: energy_device,
                TeslemetryServiceArgument.TOU_SETTINGS: {},
            },
            blocking=True,
        )


async def test_service_validation_errors(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Tests that the custom services handle bad data."""

    await setup_platform(hass)
    vehicle_device = entity_registry.async_get("sensor.test_charging").device_id

    # Bad device ID - verify translation key is used
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.NAVIGATION_GPS_REQUEST,
            {
                CommonServiceArgument.DEVICE_ID: "nope",
                TeslemetryServiceArgument.GPS: {
                    CONF_LATITUDE: lat,
                    CONF_LONGITUDE: lon,
                },
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "service_device_not_found"

    # Test set_scheduled_charging validation error (enable=True but no time)
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.SET_SCHEDULED_CHARGING,
            {
                CommonServiceArgument.DEVICE_ID: vehicle_device,
                TeslemetryServiceArgument.ENABLE: True,
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "set_scheduled_charging_time"

    # Test set_scheduled_departure validation error
    # (preconditioning_enabled=True but no departure_time)
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.SET_SCHEDULED_DEPARTURE,
            {
                CommonServiceArgument.DEVICE_ID: vehicle_device,
                TeslemetryServiceArgument.PRECONDITIONING_ENABLED: True,
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "set_scheduled_departure_preconditioning"

    # Test set_scheduled_departure validation error
    # (off_peak_charging_enabled=True but no end_off_peak_time)
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.SET_SCHEDULED_DEPARTURE,
            {
                CommonServiceArgument.DEVICE_ID: vehicle_device,
                TeslemetryServiceArgument.OFF_PEAK_CHARGING_ENABLED: True,
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "set_scheduled_departure_off_peak"

    energy_device = entity_registry.async_get(
        "sensor.energy_site_battery_power"
    ).device_id

    # Vehicle-only service targeting an energy-site device -> no vehicle match
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.NAVIGATION_GPS_REQUEST,
            {
                CommonServiceArgument.DEVICE_ID: energy_device,
                TeslemetryServiceArgument.GPS: {
                    CONF_LATITUDE: lat,
                    CONF_LONGITUDE: lon,
                },
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "no_vehicle_data_for_device"

    # Energy-only service targeting a vehicle device -> no energy-site match
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.TIME_OF_USE,
            {
                CommonServiceArgument.DEVICE_ID: vehicle_device,
                TeslemetryServiceArgument.TOU_SETTINGS: {"utility": "test"},
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "no_energy_site_data_for_device"

    other_entry = MockConfigEntry(domain="other")
    other_entry.add_to_hass(hass)
    other_device = device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id,
        identifiers={("other", "unrelated")},
    )

    # Teslemetry service targeting a device with no Teslemetry config entry
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.NAVIGATION_GPS_REQUEST,
            {
                CommonServiceArgument.DEVICE_ID: other_device.id,
                TeslemetryServiceArgument.GPS: {
                    CONF_LATITUDE: lat,
                    CONF_LONGITUDE: lon,
                },
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "service_device_wrong_domain"


@pytest.mark.parametrize(
    ("data", "expected_order"),
    [
        pytest.param({}, NavigationOrder.REPLACE, id="omitted"),
        pytest.param({"order": "replace"}, NavigationOrder.REPLACE, id="replace"),
        pytest.param({"order": "prepend"}, NavigationOrder.PREPEND, id="prepend"),
        pytest.param({"order": "append"}, NavigationOrder.APPEND, id="append"),
        pytest.param({"order": 0}, NavigationOrder.REPLACE, id="number_0"),
        pytest.param({"order": 1}, NavigationOrder.REPLACE, id="number_1"),
        pytest.param({"order": 2}, NavigationOrder.PREPEND, id="number_2"),
        pytest.param({"order": 3}, NavigationOrder.APPEND, id="number_3"),
    ],
)
async def test_navigation_order(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    data: dict[str, str | int],
    expected_order: NavigationOrder,
) -> None:
    """Test order names and the Fleet API's order numbers reach the library as its enum."""
    await setup_platform(hass)
    vehicle_device = entity_registry.async_get("sensor.test_charging").device_id

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.navigation_gps_request",
        return_value=COMMAND_OK,
    ) as navigation_gps_request:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.NAVIGATION_GPS_REQUEST,
            {
                CommonServiceArgument.DEVICE_ID: vehicle_device,
                TeslemetryServiceArgument.GPS: {
                    CONF_LATITUDE: lat,
                    CONF_LONGITUDE: lon,
                },
                **data,
            },
            blocking=True,
        )
    navigation_gps_request.assert_awaited_once_with(
        lat=lat, lon=lon, order=expected_order
    )


@pytest.mark.parametrize("order", [4, "first"])
async def test_navigation_order_invalid(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, order: str | int
) -> None:
    """Test an order that is neither a known name nor a known number is refused."""
    await setup_platform(hass)
    vehicle_device = entity_registry.async_get("sensor.test_charging").device_id

    with (
        patch(
            "tesla_fleet_api.teslemetry.Vehicle.navigation_gps_request",
            return_value=COMMAND_OK,
        ) as navigation_gps_request,
        pytest.raises(probatio.Invalid, match="order"),
    ):
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.NAVIGATION_GPS_REQUEST,
            {
                CommonServiceArgument.DEVICE_ID: vehicle_device,
                TeslemetryServiceArgument.GPS: {
                    CONF_LATITUDE: lat,
                    CONF_LONGITUDE: lon,
                },
                TeslemetryServiceArgument.ORDER: order,
            },
            blocking=True,
        )
    navigation_gps_request.assert_not_called()


@pytest.mark.parametrize(
    ("service", "data", "method", "expected_args"),
    [
        pytest.param(
            TeslemetryService.DISPATCH_BATTERY_POWER,
            {
                TeslemetryServiceArgument.POWER: -5000,
                TeslemetryServiceArgument.DURATION: 1800,
            },
            "dispatch_battery_power",
            (-5000, 1800),
            id="dispatch_battery_power",
        ),
        pytest.param(
            TeslemetryService.DISPATCH_BATTERY_POWER,
            {
                TeslemetryServiceArgument.POWER: 10000,
                TeslemetryServiceArgument.DURATION: 1800,
            },
            "dispatch_battery_power",
            (10000, 1800),
            id="dispatch_battery_power_10kw",
        ),
        pytest.param(
            TeslemetryService.DISPATCH_BATTERY_POWER,
            {
                TeslemetryServiceArgument.POWER: 100000,
                TeslemetryServiceArgument.DURATION: 1800,
            },
            "dispatch_battery_power",
            (100000, 1800),
            id="dispatch_battery_power_max",
        ),
        pytest.param(
            TeslemetryService.RESUME_BATTERY_OPERATION,
            {},
            "resume_battery_operation",
            (),
            id="resume_battery_operation",
        ),
    ],
)
async def test_local_battery_services(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    service: str,
    data: dict[str, int],
    method: str,
    expected_args: tuple[int, ...],
) -> None:
    """Test the local battery services call the paired gateway."""
    entry = await _setup_site(hass, [PAIRED_SITE])
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, str(SITE_ID)), entry.entry_id
    )
    assert device

    with patch(
        f"tesla_fleet_api.tesla.powerwall.PowerwallClient.{method}"
    ) as mock_method:
        await hass.services.async_call(
            DOMAIN,
            service,
            {CommonServiceArgument.DEVICE_ID: device.id, **data},
            blocking=True,
        )
    mock_method.assert_awaited_once_with(*expected_args)


@pytest.mark.parametrize(("service", "data", "method"), LOCAL_BATTERY_SERVICES)
@pytest.mark.parametrize(
    ("error", "translation_key"),
    [
        pytest.param(
            PowerwallNotSupportedError("dispatch_battery_power", 12, ""),
            "local_command_not_supported",
            id="not_supported",
        ),
        pytest.param(
            PowerwallCommandError("dispatch_battery_power", 3, "invalid"),
            "local_command_failed",
            id="command_error",
        ),
        pytest.param(
            PowerwallCommandError(
                "dispatch_battery_power",
                11,
                "power 10100.000000 exceeds discharge limit 10000",
            ),
            "local_command_out_of_range",
            id="out_of_range",
        ),
        pytest.param(
            PowerwallProtocolError("malformed response"),
            "local_command_failed",
            id="protocol_error",
        ),
    ],
)
async def test_local_battery_services_errors(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    service: str,
    data: dict[str, int],
    method: str,
    error: PowerwallError,
    translation_key: str,
) -> None:
    """Test the local battery services translate gateway errors the cloud is not retried for."""
    entry = await _setup_site(hass, [PAIRED_SITE])
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, str(SITE_ID)), entry.entry_id
    )
    assert device

    with (
        patch(
            f"tesla_fleet_api.tesla.powerwall.PowerwallClient.{method}",
            side_effect=error,
        ),
        patch(
            f"tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.{method}"
        ) as mock_cloud,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            DOMAIN,
            service,
            {CommonServiceArgument.DEVICE_ID: device.id, **data},
            blocking=True,
        )
    assert exc_info.value.translation_key == translation_key
    assert not exc_info.value.translation_placeholders
    mock_cloud.assert_not_called()


async def test_dispatch_battery_power_out_of_range_message(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the gateway's own out of range text is logged, not shown to the user."""
    entry = await _setup_site(hass, [PAIRED_SITE])
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, str(SITE_ID)), entry.entry_id
    )
    assert device

    with (
        patch(
            "tesla_fleet_api.tesla.powerwall.PowerwallClient.dispatch_battery_power",
            side_effect=PowerwallCommandError(
                "dispatch_battery_power",
                11,
                "power 10100.000000 exceeds discharge limit 10000",
            ),
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.DISPATCH_BATTERY_POWER,
            {
                CommonServiceArgument.DEVICE_ID: device.id,
                TeslemetryServiceArgument.POWER: 10100,
                TeslemetryServiceArgument.DURATION: 1800,
            },
            blocking=True,
        )
    assert str(exc_info.value) == (
        "The Powerwall gateway rejected the requested power, "
        "change the power value and try again"
    )
    assert "exceeds discharge limit" not in str(exc_info.value)
    assert "power 10100.000000 exceeds discharge limit 10000" in caplog.text


@pytest.mark.parametrize(("service", "data", "method"), LOCAL_BATTERY_SERVICES)
async def test_local_battery_services_unreachable_gateway(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    service: str,
    data: dict[str, int],
    method: str,
) -> None:
    """Test the energy site router sends the command to the cloud when the gateway is unreachable."""
    entry = await _setup_site(hass, [PAIRED_SITE])
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, str(SITE_ID)), entry.entry_id
    )
    assert device

    with (
        patch(
            f"tesla_fleet_api.tesla.powerwall.PowerwallClient.{method}",
            side_effect=PowerwallConnectionError("unreachable"),
        ) as mock_local,
        patch(
            f"tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.{method}",
            return_value=COMMAND_OK,
        ) as mock_cloud,
    ):
        await hass.services.async_call(
            DOMAIN,
            service,
            {CommonServiceArgument.DEVICE_ID: device.id, **data},
            blocking=True,
        )
    mock_local.assert_awaited_once()
    mock_cloud.assert_awaited_once()


@pytest.mark.parametrize(
    ("service", "data", "method", "expected_args"),
    [
        pytest.param(
            TeslemetryService.DISPATCH_BATTERY_POWER,
            {
                TeslemetryServiceArgument.POWER: -5000,
                TeslemetryServiceArgument.DURATION: 1800,
            },
            "dispatch_battery_power",
            (-5000, 1800),
            id="dispatch_battery_power",
        ),
        pytest.param(
            TeslemetryService.RESUME_BATTERY_OPERATION,
            {},
            "resume_battery_operation",
            (),
            id="resume_battery_operation",
        ),
    ],
)
@pytest.mark.parametrize(
    "subentries",
    [
        pytest.param([], id="not_added"),
        pytest.param(
            [
                ConfigSubentryData(
                    subentry_type=SUBENTRY_TYPE_ENERGY_SITE,
                    unique_id=str(SITE_ID),
                    title="Energy Site",
                    data={CONF_SITE_ID: SITE_ID},
                )
            ],
            id="added_without_credentials",
        ),
    ],
)
async def test_battery_services_cloud(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    service: str,
    data: dict[str, int],
    method: str,
    expected_args: tuple[int, ...],
    subentries: list[ConfigSubentryData],
) -> None:
    """Test the battery services call the cloud for a site without a local gateway."""
    entry = await _setup_site(hass, subentries)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, str(SITE_ID)), entry.entry_id
    )
    assert device

    with (
        patch(
            f"tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.{method}",
            return_value=COMMAND_OK,
        ) as mock_method,
        patch(
            f"tesla_fleet_api.tesla.powerwall.PowerwallClient.{method}"
        ) as mock_local,
    ):
        await hass.services.async_call(
            DOMAIN,
            service,
            {CommonServiceArgument.DEVICE_ID: device.id, **data},
            blocking=True,
        )
    mock_method.assert_awaited_once_with(*expected_args)
    mock_local.assert_not_called()


@pytest.mark.parametrize(
    ("power", "duration"),
    [
        pytest.param(5000, 0, id="duration_too_short"),
        pytest.param(5000, 86401, id="duration_too_long"),
        pytest.param(-100001, 1800, id="charge_power_too_high"),
        pytest.param(100001, 1800, id="discharge_power_too_high"),
    ],
)
async def test_dispatch_battery_power_out_of_range(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    power: int,
    duration: int,
) -> None:
    """Test a power or duration outside the allowed range is rejected."""
    entry = await _setup_site(hass, [PAIRED_SITE])
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, str(SITE_ID)), entry.entry_id
    )
    assert device

    with (
        patch(
            "tesla_fleet_api.tesla.powerwall.PowerwallClient.dispatch_battery_power"
        ) as mock_method,
        pytest.raises(probatio.Invalid),
    ):
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.DISPATCH_BATTERY_POWER,
            {
                CommonServiceArgument.DEVICE_ID: device.id,
                TeslemetryServiceArgument.POWER: power,
                TeslemetryServiceArgument.DURATION: duration,
            },
            blocking=True,
        )
    mock_method.assert_not_called()


def _metadata_with_paired(paired: bool | None) -> dict[str, Any]:
    """Return a copy of the metadata with the energy site paired flag set."""
    metadata = deepcopy(METADATA)
    metadata["energy_sites"][str(SITE_ID)]["paired"] = paired
    return metadata


@pytest.mark.parametrize(("service", "data", "method"), LOCAL_BATTERY_SERVICES)
@pytest.mark.parametrize(
    ("subentries", "paired", "local_calls", "cloud_calls"),
    [
        pytest.param([PAIRED_SITE], False, 1, 0, id="local_only"),
        pytest.param([], True, 0, 1, id="paired_only"),
        pytest.param([PAIRED_SITE], True, 1, 0, id="local_and_paired"),
    ],
)
async def test_battery_services_signed_command_available(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    service: str,
    data: dict[str, int],
    method: str,
    subentries: list[ConfigSubentryData],
    paired: bool,
    local_calls: int,
    cloud_calls: int,
) -> None:
    """Test the battery services send when the site is local or paired with Teslemetry."""
    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=_metadata_with_paired(paired),
    ):
        entry = await _setup_site(hass, subentries)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, str(SITE_ID)), entry.entry_id
    )
    assert device

    with (
        patch(
            f"tesla_fleet_api.tesla.powerwall.PowerwallClient.{method}"
        ) as mock_local,
        patch(
            f"tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.{method}",
            return_value=COMMAND_OK,
        ) as mock_cloud,
    ):
        await hass.services.async_call(
            DOMAIN,
            service,
            {CommonServiceArgument.DEVICE_ID: device.id, **data},
            blocking=True,
        )
    assert mock_local.await_count == local_calls
    assert mock_cloud.await_count == cloud_calls


@pytest.mark.parametrize(("service", "data", "method"), LOCAL_BATTERY_SERVICES)
@pytest.mark.parametrize(
    "paired", [pytest.param(False, id="not_paired"), pytest.param(None, id="unknown")]
)
async def test_battery_services_refused_without_pairing(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    service: str,
    data: dict[str, int],
    method: str,
    paired: bool | None,
) -> None:
    """Test the battery services refuse a site neither local nor paired with Teslemetry."""
    with patch(
        "tesla_fleet_api.teslemetry.Teslemetry.metadata",
        return_value=_metadata_with_paired(paired),
    ):
        entry = await _setup_site(hass, [])
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, str(SITE_ID)), entry.entry_id
    )
    assert device

    with (
        patch(
            f"tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.{method}"
        ) as mock_cloud,
        pytest.raises(ServiceValidationError) as exc_info,
    ):
        await hass.services.async_call(
            DOMAIN,
            service,
            {CommonServiceArgument.DEVICE_ID: device.id, **data},
            blocking=True,
        )
    assert exc_info.value.translation_key == "energy_site_not_paired"
    assert str(exc_info.value) == (
        "Teslemetry is not paired with the Powerwall system for Energy Site, "
        "pair it in the Teslemetry console, or set up local control if its "
        "Powerwall gateway runs firmware older than 27.2"
    )
    mock_cloud.assert_not_called()


def _site_info_with_version(version: str | None) -> dict[str, Any]:
    """Return a copy of the site info with the gateway firmware version set."""
    site_info = deepcopy(SITE_INFO)
    site_info["response"]["version"] = version
    return site_info


@pytest.mark.parametrize(("service", "data", "method"), LOCAL_BATTERY_SERVICES)
@pytest.mark.parametrize(
    ("version", "subentries", "local_calls", "cloud_calls"),
    [
        pytest.param("27.1.9 abcdef12", [PAIRED_SITE], 1, 0, id="before_27_2_local"),
        pytest.param("27.1.9 abcdef12", [], 0, 1, id="before_27_2_cloud"),
        pytest.param("27.2.0 ce38fd36", [PAIRED_SITE], 0, 1, id="27_2_local"),
        pytest.param("27.2.0 ce38fd36", [], 0, 1, id="27_2_cloud"),
        pytest.param(None, [PAIRED_SITE], 0, 1, id="unknown_local"),
    ],
)
async def test_battery_services_route_by_firmware(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    service: str,
    data: dict[str, int],
    method: str,
    version: str | None,
    subentries: list[ConfigSubentryData],
    local_calls: int,
    cloud_calls: int,
) -> None:
    """Test firmware 27.2 and later sends battery commands through the cloud."""
    with (
        patch(
            "tesla_fleet_api.teslemetry.Teslemetry.metadata",
            return_value=_metadata_with_paired(True),
        ),
        patch(
            "tesla_fleet_api.tesla.energysite.EnergySite.site_info",
            return_value=_site_info_with_version(version),
        ),
    ):
        entry = await _setup_site(hass, subentries)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, str(SITE_ID)), entry.entry_id
    )
    assert device

    with (
        patch(
            f"tesla_fleet_api.tesla.powerwall.PowerwallClient.{method}"
        ) as mock_local,
        patch(
            f"tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.{method}",
            return_value=COMMAND_OK,
        ) as mock_cloud,
    ):
        await hass.services.async_call(
            DOMAIN,
            service,
            {CommonServiceArgument.DEVICE_ID: device.id, **data},
            blocking=True,
        )
    assert mock_local.await_count == local_calls
    assert mock_cloud.await_count == cloud_calls


@pytest.mark.parametrize(("service", "data", "method"), LOCAL_BATTERY_SERVICES)
async def test_battery_services_27_2_local_needs_cloud_pairing(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    service: str,
    data: dict[str, int],
    method: str,
) -> None:
    """Test local pairing alone cannot send battery commands on firmware 27.2."""
    with (
        patch(
            "tesla_fleet_api.teslemetry.Teslemetry.metadata",
            return_value=_metadata_with_paired(False),
        ),
        patch(
            "tesla_fleet_api.tesla.energysite.EnergySite.site_info",
            return_value=_site_info_with_version("27.2.0 ce38fd36"),
        ),
    ):
        entry = await _setup_site(hass, [PAIRED_SITE])
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, str(SITE_ID)), entry.entry_id
    )
    assert device

    with (
        patch(
            f"tesla_fleet_api.tesla.powerwall.PowerwallClient.{method}"
        ) as mock_local,
        pytest.raises(ServiceValidationError) as exc_info,
    ):
        await hass.services.async_call(
            DOMAIN,
            service,
            {CommonServiceArgument.DEVICE_ID: device.id, **data},
            blocking=True,
        )
    assert exc_info.value.translation_key == "energy_site_not_paired"
    mock_local.assert_not_called()


@pytest.mark.parametrize(("service", "data", "method"), LOCAL_BATTERY_SERVICES)
async def test_battery_services_remote_services_disabled(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
    service: str,
    data: dict[str, int],
    method: str,
) -> None:
    """Test a Remote Services refusal raises a repair that clears on success."""
    with patch(
        "tesla_fleet_api.tesla.energysite.EnergySite.site_info",
        return_value=_site_info_with_version("27.2.0 ce38fd36"),
    ):
        entry = await _setup_site(hass, [PAIRED_SITE])
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, str(SITE_ID)), entry.entry_id
    )
    assert device
    issue_id = f"remote_services_disabled_{entry.entry_id}_{SITE_ID}"

    with (
        patch(
            f"tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.{method}",
            side_effect=InvalidResource(
                {
                    "response": None,
                    "error": "energy_remote_access_disabled",
                    "error_description": (
                        "The Powerwall refused this command because Remote "
                        "Services is off. Turn on Remote Services for this "
                        "energy site in the Tesla app, then try again."
                    ),
                }
            ),
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            DOMAIN,
            service,
            {CommonServiceArgument.DEVICE_ID: device.id, **data},
            blocking=True,
        )
    assert exc_info.value.translation_key == "remote_services_disabled"
    assert str(exc_info.value) == (
        "The Powerwall system for Energy Site refused the command because "
        "Remote Services is off, turn on Remote Services for Energy Site in "
        "the Tesla app and try again"
    )
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue
    assert issue.translation_key == "remote_services_disabled"
    assert issue.is_persistent
    assert issue.translation_placeholders == {"site": "Energy Site"}

    with patch(
        f"tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.{method}",
        return_value=COMMAND_OK,
    ):
        await hass.services.async_call(
            DOMAIN,
            service,
            {CommonServiceArgument.DEVICE_ID: device.id, **data},
            blocking=True,
        )
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_battery_services_other_invalid_resource(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a cloud refusal for another reason raises no Remote Services repair."""
    entry = await _setup_site(hass, [])
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, str(SITE_ID)), entry.entry_id
    )
    assert device

    with (
        patch(
            "tesla_fleet_api.teslemetry.energysite.TeslemetryEnergySite.dispatch_battery_power",
            side_effect=InvalidResource(
                {"response": None, "error": "energy_signed_command_fault"}
            ),
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.DISPATCH_BATTERY_POWER,
            {
                CommonServiceArgument.DEVICE_ID: device.id,
                TeslemetryServiceArgument.POWER: 5000,
                TeslemetryServiceArgument.DURATION: 1800,
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "command_exception"
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"remote_services_disabled_{entry.entry_id}_{SITE_ID}"
        )
        is None
    )


@pytest.mark.parametrize(
    ("service", "enable", "command", "pin_field"),
    [
        pytest.param(
            TeslemetryService.VALET_MODE,
            True,
            "set_valet_mode",
            "password",
            id="valet_mode_on",
        ),
        pytest.param(
            TeslemetryService.VALET_MODE,
            False,
            "set_valet_mode",
            "password",
            id="valet_mode_off",
        ),
        pytest.param(
            TeslemetryService.SPEED_LIMIT,
            True,
            "speed_limit_activate",
            "pin",
            id="speed_limit_on",
        ),
        pytest.param(
            TeslemetryService.SPEED_LIMIT,
            False,
            "speed_limit_deactivate",
            "pin",
            id="speed_limit_off",
        ),
    ],
)
@pytest.mark.parametrize(
    ("pin", "sent"),
    [
        pytest.param("0123", "0123", id="leading_zero"),
        pytest.param(1000, "1000", id="lowest_number"),
        pytest.param(9999, "9999", id="highest_number"),
        pytest.param(1234.0, "1234", id="number_selector_float"),
    ],
)
async def test_pin_reaches_command(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_request: AsyncMock,
    service: TeslemetryService,
    enable: bool,
    command: str,
    pin_field: str,
    pin: str | float,
    sent: str,
) -> None:
    """Test a PIN keeps its leading zero, and numbers in automations still work."""
    entry = await setup_platform(hass, [Platform.LOCK])
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, VIN), entry.entry_id
    )
    assert device

    await hass.services.async_call(
        DOMAIN,
        service,
        {
            CommonServiceArgument.DEVICE_ID: device.id,
            TeslemetryServiceArgument.ENABLE: enable,
            TeslemetryServiceArgument.PIN: pin,
        },
        blocking=True,
    )

    assert [
        call.kwargs["json"][pin_field]
        for call in mock_request.call_args_list
        if call.args[1] == f"api/1/vehicles/{VIN}/command/{command}"
    ] == [sent]


@pytest.mark.parametrize(
    "service", [TeslemetryService.VALET_MODE, TeslemetryService.SPEED_LIMIT]
)
@pytest.mark.parametrize(
    "pin_yaml",
    [
        # YAML reads this as octal 83, so the typed PIN is already lost
        pytest.param("0123", id="unquoted_leading_zero"),
        pytest.param("10000", id="long_number"),
        pytest.param("'123'", id="short_text"),
        pytest.param("'01234'", id="long_text"),
        pytest.param("'12a4'", id="letter"),
    ],
)
async def test_invalid_pin_refused(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_request: AsyncMock,
    service: TeslemetryService,
    pin_yaml: str,
) -> None:
    """Test a PIN that is not four digits is refused with a hint about quotes."""
    entry = await setup_platform(hass, [Platform.LOCK])
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, VIN), entry.entry_id
    )
    assert device
    mock_request.reset_mock()

    with pytest.raises(probatio.Invalid, match='in quotes, such as "0123"'):
        await hass.services.async_call(
            DOMAIN,
            service,
            {
                CommonServiceArgument.DEVICE_ID: device.id,
                TeslemetryServiceArgument.ENABLE: True,
                TeslemetryServiceArgument.PIN: parse_yaml(pin_yaml),
            },
            blocking=True,
        )

    mock_request.assert_not_called()


async def test_get_charging_history(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_charging_history: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the charging history action returns the sessions of a vehicle."""
    entry = await setup_platform(hass, [Platform.LOCK])
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, VIN), entry.entry_id
    )
    assert device
    mock_charging_history.return_value = CHARGING_HISTORY

    response = await hass.services.async_call(
        DOMAIN,
        TeslemetryService.GET_CHARGING_HISTORY,
        {CommonServiceArgument.DEVICE_ID: device.id},
        blocking=True,
        return_response=True,
    )

    assert response == snapshot
    mock_charging_history.assert_called_with(
        vin=VIN, startTime=None, endTime=None, pageNo=1, pageSize=50
    )


@pytest.mark.parametrize(
    ("start_time", "end_time", "expected_start", "expected_end"),
    [
        pytest.param(
            "2026-08-01T00:00:00+00:00",
            "2026-08-31T23:59:00+00:00",
            "2026-08-01T00:00:00Z",
            "2026-08-31T23:59:00Z",
            id="with_offset",
        ),
        pytest.param(
            "2026-08-01 00:00:00",
            "2026-08-31 23:59:00",
            "2026-07-31T14:00:00Z",
            "2026-08-31T13:59:00Z",
            id="local_time",
        ),
    ],
)
async def test_get_charging_history_date_range(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_charging_history: AsyncMock,
    start_time: str,
    end_time: str,
    expected_start: str,
    expected_end: str,
) -> None:
    """Test a time without an offset is read in Home Assistant's time zone."""
    await hass.config.async_set_time_zone("Australia/Brisbane")
    entry = await setup_platform(hass, [Platform.LOCK])
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, VIN), entry.entry_id
    )
    assert device

    response = await hass.services.async_call(
        DOMAIN,
        TeslemetryService.GET_CHARGING_HISTORY,
        {
            CommonServiceArgument.DEVICE_ID: device.id,
            TeslemetryServiceArgument.START_TIME: start_time,
            TeslemetryServiceArgument.END_TIME: end_time,
        },
        blocking=True,
        return_response=True,
    )

    assert response == {"sessions": []}
    mock_charging_history.assert_called_with(
        vin=VIN,
        startTime=expected_start,
        endTime=expected_end,
        pageNo=1,
        pageSize=50,
    )


async def test_get_charging_history_session_without_times(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_charging_history: AsyncMock,
) -> None:
    """Test a session without times is returned with empty times."""
    entry = await setup_platform(hass, [Platform.LOCK])
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, VIN), entry.entry_id
    )
    assert device
    mock_charging_history.return_value = {
        "data": [{"sessionId": 100000003, "vin": VIN}],
        "totalResults": 1,
    }

    response = await hass.services.async_call(
        DOMAIN,
        TeslemetryService.GET_CHARGING_HISTORY,
        {CommonServiceArgument.DEVICE_ID: device.id},
        blocking=True,
        return_response=True,
    )

    assert response == {
        "sessions": [
            {
                "session_id": "100000003",
                "vin": VIN,
                "site_location_name": None,
                "charge_start_date_time": None,
                "charge_stop_date_time": None,
                "unlatch_date_time": None,
                "country_code": None,
                "billing_type": None,
                "energy": None,
                "costs": {},
                "fees": [],
                "invoices": [],
            }
        ]
    }


async def test_get_charging_history_missing_scope(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_metadata: AsyncMock,
    mock_charging_history: AsyncMock,
) -> None:
    """Test the charging history action is refused without its scope."""
    metadata = deepcopy(METADATA)
    metadata["scopes"].remove(Scope.VEHICLE_CHARGING_CMDS)
    mock_metadata.return_value = metadata
    entry = await setup_platform(hass, [Platform.LOCK])
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, VIN), entry.entry_id
    )
    assert device
    mock_charging_history.reset_mock()

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            TeslemetryService.GET_CHARGING_HISTORY,
            {CommonServiceArgument.DEVICE_ID: device.id},
            blocking=True,
            return_response=True,
        )

    assert exc_info.value.translation_key == "missing_scope"
    mock_charging_history.assert_not_called()
