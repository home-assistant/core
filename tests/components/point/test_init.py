"""Tests for the Point component."""

from http import HTTPStatus
import time
from typing import Any
from unittest.mock import AsyncMock, patch

from aiohttp import ClientResponseError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.application_credentials import (
    DOMAIN as APPLICATION_CREDENTIALS_DOMAIN,
    ClientCredential,
    async_import_client_credential,
)
from homeassistant.components.point import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.config_entry_oauth2_flow import (
    ImplementationUnavailableError,
)
from homeassistant.setup import async_setup_component

HOME_ID = "home_1"
DEVICE_ID = "device_1"
SMOKE_DEVICE_ID = "device_2"

DEVICE_RAW: dict[str, Any] = {
    "device_id": DEVICE_ID,
    "device_mac": "00:11:22:33:44:55",
    "description": "Kitchen",
    "hardware_version": "1",
    "firmware": {"installed": "2.0.0"},
    "home": HOME_ID,
    "last_heard_from_at": "2023-01-01T00:00:00+00:00",
    "active": True,
    "offline": False,
    "battery": {"percent": 100},
    "ongoing_events": [],
}

SMOKE_DEVICE_RAW: dict[str, Any] = {
    **DEVICE_RAW,
    "device_id": SMOKE_DEVICE_ID,
    "device_mac": "00:11:22:33:44:66",
    "description": "Smoke detector",
}

HOME_RAW: dict[str, Any] = {
    "home_id": HOME_ID,
    "name": "My Home",
    "devices": [DEVICE_ID],
    "alarm_status": "off",
}


class FakeDevice:
    """Minimal fake of pypoint.Device."""

    def __init__(
        self,
        raw: dict[str, Any],
        sensor_errors: dict[str, Exception] | None = None,
    ) -> None:
        """Initialize."""
        self._raw = raw
        self._sensor_errors = sensor_errors or {}

    @property
    def device_id(self) -> str:
        """Return the device id."""
        return self._raw["device_id"]

    @property
    def device(self) -> dict[str, Any]:
        """Return the raw representation."""
        return self._raw

    @property
    def name(self) -> str:
        """Return the device name."""
        return self._raw["description"]

    @property
    def last_update(self) -> str:
        """Return the last update timestamp."""
        return self._raw["last_heard_from_at"]

    @property
    def ongoing_events(self) -> list[str]:
        """Return ongoing events."""
        return self._raw["ongoing_events"]

    @property
    def webhook(self) -> str:
        """Return the webhook."""
        return "webhook"

    @property
    def device_status(self) -> dict[str, Any]:
        """Return the device status."""
        return {
            "active": self._raw["active"],
            "offline": self._raw["offline"],
            "last_update": self.last_update,
            "battery_level": self._raw["battery"]["percent"],
        }

    async def sensor(self, sensor_type: str) -> float:
        """Return a sensor value."""
        if error := self._sensor_errors.get(sensor_type):
            raise error
        return 1.0


class FakePointSession:
    """Minimal fake of pypoint.PointSession."""

    def __init__(
        self,
        *args: Any,
        devices: dict[str, dict[str, Any]] | None = None,
        homes: dict[str, dict[str, Any]] | None = None,
        sensor_errors: dict[str, dict[str, Exception]] | None = None,
        **kwargs: Any,
    ) -> None:
        """Initialize."""
        self._devices = devices if devices is not None else {DEVICE_ID: DEVICE_RAW}
        self._homes = homes if homes is not None else {HOME_ID: HOME_RAW}
        self._sensor_errors = sensor_errors or {}
        self.webhook = "webhook"

    async def update(self) -> bool:
        """Update the session."""
        return True

    @property
    def homes(self) -> dict[str, dict[str, Any]]:
        """Return known homes."""
        return self._homes

    @property
    def device_ids(self) -> Any:
        """Return known device ids."""
        return self._devices.keys()

    @property
    def devices(self) -> Any:
        """Return device representations."""
        return (
            FakeDevice(raw, self._sensor_errors.get(device_id))
            for device_id, raw in self._devices.items()
        )

    def device(self, device_id: str) -> FakeDevice:
        """Return a single device."""
        return FakeDevice(self._devices[device_id], self._sensor_errors.get(device_id))


@pytest.fixture
async def setup_credentials(hass: HomeAssistant) -> None:
    """Fixture to set up application credentials."""
    assert await async_setup_component(hass, APPLICATION_CREDENTIALS_DOMAIN, {})
    await async_import_client_credential(
        hass,
        DOMAIN,
        ClientCredential("1234", "5678"),
    )


async def test_oauth_implementation_not_available(
    hass: HomeAssistant,
) -> None:
    """Test that unavailable OAuth implementation raises ConfigEntryNotReady."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "auth_implementation": DOMAIN,
            "token": {
                "refresh_token": "mock-refresh-token",
                "access_token": "mock-access-token",
                "type": "Bearer",
                "expires_in": 60,
            },
        },
    )
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.point.async_get_config_entry_implementation",
        side_effect=ImplementationUnavailableError,
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY


def _create_config_entry() -> MockConfigEntry:
    """Create a mock config entry with a valid token."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id="abcd",
        data={
            "auth_implementation": DOMAIN,
            "token": {
                "refresh_token": "mock-refresh-token",
                "access_token": "mock-access-token",
                "type": "Bearer",
                "expires_in": 60,
                "expires_at": time.time() + 3600,
            },
        },
    )


@pytest.mark.usefixtures("setup_credentials")
@pytest.mark.parametrize(
    ("hardware_version", "firmware", "expected_hw_version", "expected_sw_version"),
    [
        pytest.param("1", {"installed": "2.0.0"}, "1", "2.0.0", id="strings"),
        pytest.param(1, {"installed": 2}, "1", "2", id="integers"),
        pytest.param(0, {"installed": 0}, "0", "0", id="zero-versions"),
        pytest.param(None, {"installed": None}, None, None, id="null-versions"),
        pytest.param(None, None, None, None, id="missing-firmware"),
    ],
)
async def test_device_via_device_link(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    hardware_version: str | int | None,
    firmware: dict[str, str | int | None] | None,
    expected_hw_version: str | None,
    expected_sw_version: str | None,
) -> None:
    """Test that a Point device is registered with its home and valid versions."""
    config_entry = _create_config_entry()
    config_entry.add_to_hass(hass)

    with (
        patch.dict(
            DEVICE_RAW, {"hardware_version": hardware_version, "firmware": firmware}
        ),
        patch(
            "homeassistant.components.point.PointSession",
            FakePointSession,
        ),
        patch(
            "homeassistant.components.point.async_setup_webhook",
            new=AsyncMock(),
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    home_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, HOME_ID), config_entry.entry_id
    )
    assert home_device is not None

    point_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, DEVICE_ID), config_entry.entry_id
    )
    assert point_device is not None
    assert point_device.via_device_id == home_device.id
    assert point_device.hw_version == expected_hw_version
    assert point_device.sw_version == expected_sw_version


@pytest.mark.usefixtures("setup_credentials")
async def test_setup_device_without_sound_sensor(
    hass: HomeAssistant,
) -> None:
    """Test setup succeeds when a device has no sound sensor."""
    config_entry = _create_config_entry()
    config_entry.add_to_hass(hass)
    session = FakePointSession(
        devices={DEVICE_ID: DEVICE_RAW, SMOKE_DEVICE_ID: SMOKE_DEVICE_RAW},
        homes={HOME_ID: {**HOME_RAW, "devices": [DEVICE_ID, SMOKE_DEVICE_ID]}},
        sensor_errors={
            SMOKE_DEVICE_ID: {
                "sound_pressure": ClientResponseError(
                    None, None, status=HTTPStatus.NOT_FOUND
                )
            }
        },
    )

    with (
        patch("homeassistant.components.point.PointSession", return_value=session),
        patch(
            "homeassistant.components.point.async_setup_webhook",
            new=AsyncMock(),
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert (state := hass.states.get("sensor.kitchen_temperature")) is not None
    assert state.state == "1.0"
    assert (state := hass.states.get("sensor.kitchen_humidity")) is not None
    assert state.state == "1.0"
    assert (state := hass.states.get("sensor.kitchen_sound_pressure")) is not None
    assert state.state == "1.0"
    assert (state := hass.states.get("sensor.smoke_detector_temperature")) is not None
    assert state.state == "1.0"
    assert (state := hass.states.get("sensor.smoke_detector_humidity")) is not None
    assert state.state == "1.0"
    assert (
        state := hass.states.get("sensor.smoke_detector_sound_pressure")
    ) is not None
    assert state.state == STATE_UNKNOWN


@pytest.mark.usefixtures("setup_credentials")
@pytest.mark.parametrize(
    "status",
    [
        pytest.param(HTTPStatus.UNAUTHORIZED, id="unauthorized"),
        pytest.param(HTTPStatus.FORBIDDEN, id="forbidden"),
        pytest.param(HTTPStatus.TOO_MANY_REQUESTS, id="rate-limited"),
        pytest.param(HTTPStatus.INTERNAL_SERVER_ERROR, id="server-error"),
    ],
)
async def test_setup_fails_on_sensor_error(
    hass: HomeAssistant,
    status: HTTPStatus,
) -> None:
    """Test setup retries when reading a sensor fails with a non-404 error."""
    config_entry = _create_config_entry()
    config_entry.add_to_hass(hass)
    session = FakePointSession(
        sensor_errors={
            DEVICE_ID: {
                "sound_pressure": ClientResponseError(None, None, status=status)
            }
        }
    )

    with (
        patch("homeassistant.components.point.PointSession", return_value=session),
        patch(
            "homeassistant.components.point.async_setup_webhook",
            new=AsyncMock(),
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
