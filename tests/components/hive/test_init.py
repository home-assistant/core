"""Tests for the Hive integration __init__."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import ClientError
from aiohttp.web_exceptions import HTTPError
from apyhiveapi.helper.hive_exceptions import (
    HiveApiError,
    HiveAuthError,
    HiveInvalidDeviceAuthentication,
    HiveReauthRequired,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateService,
    ClimateServiceArgument,
)
from homeassistant.components.hive.const import DOMAIN
from homeassistant.components.hive.services import HiveService
from homeassistant.components.sensor import (
    SensorEntityCapabilityAttribute,
    SensorStateClass,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_USERNAME,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er

_ENTRY_DATA = {
    CONF_USERNAME: "user@example.com",
    CONF_PASSWORD: "password",
    "tokens": {
        "AuthenticationResult": {
            "AccessToken": "mock-access-token",
            "RefreshToken": "mock-refresh-token",
        },
        "ChallengeName": "SUCCESS",
    },
}

_HUB_BASE = {
    "device_id": "hive-hub-id",
    "hiveName": "Hive Hub",
    "deviceData": {
        "model": "Hub",
        "version": "1.2.3",
        "manufacturer": "Hive",
        "online": True,
    },
}

_CHILD_BINARY_SENSOR = {
    "device_id": "hive-child-id",
    "hiveID": "hive-child-id",
    "hiveName": "Hive Hub Connectivity",
    "haName": "Hub Connectivity",
    "device_name": "Hive Hub",
    "hiveType": "Connectivity",
    "parentDevice": "hive-hub-id",
    "deviceData": {
        "model": "Hub",
        "version": "1.2.3",
        "manufacturer": "Hive",
        "online": True,
    },
    "status": {"state": True},
}

_GLASS_BREAK_BINARY_SENSOR = {
    "device_id": "hive-glass-break-id",
    "hiveID": "hive-glass-break-id",
    "hiveName": "Glass Break",
    "haName": "Glass Break",
    "device_name": "Glass Break Sensor",
    "hiveType": "GLASS_BREAK",
    "parentDevice": "hive-hub-id",
    "deviceData": {
        "model": "Glass Break Sensor",
        "version": "1.2.3",
        "manufacturer": "Hive",
        "online": True,
    },
    "status": {"state": False},
}

_BATTERY_SENSOR = {
    "device_id": "hive-trv-id",
    "hiveID": "hive-trv-id",
    "hiveName": "Lounge TRV",
    "haName": "Lounge TRV Battery",
    "device_name": "Lounge TRV",
    "hiveType": "Battery",
    "parentDevice": "hive-hub-id",
    "deviceData": {
        "model": "TRV",
        "version": "1.2.3",
        "manufacturer": "Hive",
        "online": True,
    },
    "status": {"state": 87},
}

# The hub's own diagnostic sensor reports the hub as its own parent
# (parentDevice == device_id), which would link the hub device to itself.
_HUB_BINARY_SENSOR = {
    "device_id": "hive-hub-id",
    "hiveID": "hive-hub-id",
    "hiveName": "Hive Hub Status",
    "haName": "Hive Hub Status",
    "device_name": "Hive Hub",
    "hiveType": "Connectivity",
    "parentDevice": "hive-hub-id",
    "deviceData": {
        "model": "Hub",
        "version": "1.2.3",
        "manufacturer": "Hive",
        "online": True,
    },
    "status": {"state": True},
}


def _make_mock_hive(
    hub_extra: dict, extra_devices: dict[str, list[dict[str, Any]]] | None = None
) -> MagicMock:
    """Return a mocked Hive instance.

    startSession returns a minimal devices dict.
    """
    hub_data = {**_HUB_BASE, **hub_extra}
    devices = {"parent": [hub_data], **(extra_devices or {})}
    mock_hive = MagicMock()
    mock_hive.session.startSession = AsyncMock(return_value=devices)
    mock_hive.session.deviceList = devices
    return mock_hive


async def test_hub_device_registers_mac_connection(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Hub device entry includes a MAC connection when macAddress is present."""
    entry = MockConfigEntry(domain=DOMAIN, data=_ENTRY_DATA)
    entry.add_to_hass(hass)

    mock_hive = _make_mock_hive({"macAddress": "00:1C:2B:1C:2E:68"})

    with patch(
        "homeassistant.components.hive.Hive",
        return_value=mock_hive,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "hive-hub-id"), entry.entry_id
    )
    assert device is not None
    assert (dr.CONNECTION_NETWORK_MAC, "00:1c:2b:1c:2e:68") in device.connections


async def test_hub_device_no_mac_connection_when_absent(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Hub device entry has no MAC connection when macAddress is absent."""
    entry = MockConfigEntry(domain=DOMAIN, data=_ENTRY_DATA)
    entry.add_to_hass(hass)

    mock_hive = _make_mock_hive({})  # no macAddress key

    with patch(
        "homeassistant.components.hive.Hive",
        return_value=mock_hive,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "hive-hub-id"), entry.entry_id
    )
    assert device is not None
    assert not any(
        conn_type == dr.CONNECTION_NETWORK_MAC for conn_type, _ in device.connections
    )


async def test_child_device_links_to_hub_via_device_id(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A child device's via_device_id should point at the hub device's id."""
    entry = MockConfigEntry(domain=DOMAIN, data=_ENTRY_DATA)
    entry.add_to_hass(hass)

    mock_hive = _make_mock_hive(
        {"macAddress": "00:1C:2B:1C:2E:68"},
        {"binary_sensor": [_CHILD_BINARY_SENSOR], "sensor": []},
    )
    mock_hive.session.updateData = AsyncMock()
    mock_hive.sensor.getSensor = AsyncMock(side_effect=lambda device: device)

    with patch(
        "homeassistant.components.hive.Hive",
        return_value=mock_hive,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    hub_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "hive-hub-id"), entry.entry_id
    )
    child_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "hive-child-id"), entry.entry_id
    )
    assert hub_device is not None
    assert child_device is not None
    assert child_device.via_device_id == hub_device.id


async def test_hub_diagnostic_sensor_not_linked_to_itself(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """The hub's own diagnostic sensor must not link the hub device to itself."""
    entry = MockConfigEntry(domain=DOMAIN, data=_ENTRY_DATA)
    entry.add_to_hass(hass)

    mock_hive = _make_mock_hive(
        {"macAddress": "00:1C:2B:1C:2E:68"},
        {"binary_sensor": [_HUB_BINARY_SENSOR], "sensor": []},
    )
    mock_hive.session.updateData = AsyncMock()
    mock_hive.sensor.getSensor = AsyncMock(side_effect=lambda device: device)

    with patch(
        "homeassistant.components.hive.Hive",
        return_value=mock_hive,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    hub_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "hive-hub-id"), entry.entry_id
    )
    assert hub_device is not None
    assert hub_device.via_device_id is None


async def test_glass_break_device_class(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the glass break binary sensor device class."""
    entry = MockConfigEntry(domain=DOMAIN, data=_ENTRY_DATA)
    entry.add_to_hass(hass)

    mock_hive = _make_mock_hive(
        {"macAddress": "00:1C:2B:1C:2E:68"},
        {"binary_sensor": [_GLASS_BREAK_BINARY_SENSOR], "sensor": []},
    )
    mock_hive.session.updateData = AsyncMock()
    mock_hive.sensor.getSensor = AsyncMock(side_effect=lambda device: device)

    with patch(
        "homeassistant.components.hive.Hive",
        return_value=mock_hive,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        "binary_sensor", DOMAIN, "hive-glass-break-id-GLASS_BREAK"
    )
    assert entity_id
    state = hass.states.get(entity_id)
    assert state
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == BinarySensorDeviceClass.GLASS_BREAK
    )


@pytest.mark.parametrize(
    "exception",
    [
        pytest.param(HiveReauthRequired, id="reauth_required"),
        pytest.param(HiveInvalidDeviceAuthentication, id="device_not_registered"),
    ],
)
async def test_auth_failure_starts_reauth(
    hass: HomeAssistant, exception: type[Exception]
) -> None:
    """An auth failure during setup starts a reauth flow."""
    entry = MockConfigEntry(domain=DOMAIN, data=_ENTRY_DATA)
    entry.add_to_hass(hass)

    mock_hive = _make_mock_hive({})
    mock_hive.session.startSession.side_effect = exception

    with (
        patch(
            "homeassistant.components.hive.Hive",
            return_value=mock_hive,
        ),
        # Stop the reauth flow at its 2FA step.
        patch(
            "homeassistant.components.hive.config_flow.Auth.login",
            return_value={"ChallengeName": "SMS_MFA"},
        ),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


@pytest.mark.parametrize(
    "exception",
    [
        pytest.param(ClientError("connection failed"), id="client_error"),
        pytest.param(HTTPError(), id="http_exception"),
        pytest.param(TimeoutError("timed out"), id="timeout_error"),
    ],
)
async def test_setup_entry_not_ready(hass: HomeAssistant, exception: Exception) -> None:
    """Transient network errors during setup trigger a setup retry."""
    entry = MockConfigEntry(domain=DOMAIN, data=_ENTRY_DATA)
    entry.add_to_hass(hass)

    mock_hive = _make_mock_hive({})
    mock_hive.session.startSession.side_effect = exception

    with patch(
        "homeassistant.components.hive.Hive",
        return_value=mock_hive,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_all_platforms_forwarded_without_devices(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """All platforms are set up and the entry reloads on a device-less account."""
    entry = MockConfigEntry(domain=DOMAIN, data=_ENTRY_DATA)
    entry.add_to_hass(hass)

    mock_hive = _make_mock_hive({})

    with patch(
        "homeassistant.components.hive.Hive",
        return_value=mock_hive,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert entry.state is ConfigEntryState.LOADED
        # Entity services must not depend on device discovery.
        assert hass.services.has_service(DOMAIN, HiveService.BOOST_HOT_WATER)
        assert hass.services.has_service(DOMAIN, HiveService.BOOST_HEATING_ON)
        assert hass.services.has_service(DOMAIN, HiveService.BOOST_HEATING_OFF)

        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert "Error setting up entry" not in caplog.text
    assert "Error unloading entry" not in caplog.text


async def test_battery_sensor_has_measurement_state_class(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """The battery sensor records long-term statistics."""
    entry = MockConfigEntry(domain=DOMAIN, data=_ENTRY_DATA)
    entry.add_to_hass(hass)

    mock_hive = _make_mock_hive({}, {"sensor": [_BATTERY_SENSOR]})
    mock_hive.session.updateData = AsyncMock()
    mock_hive.sensor.getSensor = AsyncMock(side_effect=lambda device: device)

    with patch(
        "homeassistant.components.hive.Hive",
        return_value=mock_hive,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, "hive-trv-id-Battery"
    )
    assert entity_id
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "87"
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )


def _thermostat(device_id: str, name: str) -> dict[str, Any]:
    """Return a Hive heating zone."""
    return {
        "device_id": device_id,
        "hiveID": device_id,
        "hiveName": name,
        "haName": name,
        "device_name": name,
        "hiveType": "Heating",
        "parentDevice": "hive-hub-id",
        "temperatureunit": "C",
        "min_temp": 5,
        "max_temp": 32,
        "deviceData": {
            "model": "Thermostat",
            "version": "1.2.3",
            "manufacturer": "Hive",
            "online": True,
        },
        "status": {
            "mode": "MANUAL",
            "action": False,
            "current_temperature": 19.5,
            "target_temperature": 20,
            "boost": "OFF",
        },
    }


async def _setup_thermostats(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, *zones: dict[str, Any]
) -> tuple[MagicMock, list[str]]:
    """Set up Hive with the given heating zones and return their entity ids."""
    entry = MockConfigEntry(domain=DOMAIN, data=_ENTRY_DATA)
    entry.add_to_hass(hass)
    mock_hive = _make_mock_hive({}, {"climate": list(zones)})
    mock_hive.session.updateData = AsyncMock()
    mock_hive.heating.getClimate = AsyncMock(side_effect=lambda device: device)
    mock_hive.heating.setTargetTemperature = AsyncMock()
    mock_hive.heating.setBoostOn = AsyncMock()

    with patch(
        "homeassistant.components.hive.Hive",
        return_value=mock_hive,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    entity_ids = []
    for zone in zones:
        entity_id = entity_registry.async_get_entity_id(
            CLIMATE_DOMAIN, DOMAIN, f"{zone['hiveID']}-Heating"
        )
        assert entity_id
        entity_ids.append(entity_id)
    return mock_hive, entity_ids


@pytest.mark.parametrize(
    "error",
    [
        HiveApiError(),
        HiveAuthError("Token expired or forbidden"),
        HiveInvalidDeviceAuthentication(),
        HTTPError(),
        ClientError(),
        TimeoutError(),
    ],
    ids=[
        "api_error",
        "auth_error",
        "invalid_device_authentication",
        "http_error",
        "client_error",
        "timeout",
    ],
)
async def test_failed_command_raises_home_assistant_error(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    error: Exception,
) -> None:
    """A command the Hive API rejects raises a translated HomeAssistantError."""
    mock_hive, (entity_id,) = await _setup_thermostats(
        hass, entity_registry, _thermostat("zone-1-id", "Zone 1")
    )
    mock_hive.heating.setTargetTemperature.side_effect = error

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: entity_id, ClimateServiceArgument.TEMPERATURE: 19},
            blocking=True,
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "command_failed"
    assert exc_info.value.__cause__ is error


async def test_failed_boost_raises_home_assistant_error(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """A rejected Hive boost action raises a translated HomeAssistantError."""
    mock_hive, (entity_id,) = await _setup_thermostats(
        hass, entity_registry, _thermostat("zone-1-id", "Zone 1")
    )
    mock_hive.heating.setBoostOn.side_effect = HiveAuthError("Forbidden")

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            HiveService.BOOST_HEATING_ON,
            {TargetKey.ENTITY_ID: entity_id, "time_period": "00:30:00"},
            blocking=True,
        )

    assert exc_info.value.translation_key == "command_failed"
