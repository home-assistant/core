"""Fixtures for Tado tests."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from PyTado.http import DeviceActivationStatus
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_fixture,
    async_load_json_object_fixture,
    load_json_object_fixture,
)
import requests_mock

from homeassistant.components.tado import CONF_REFRESH_TOKEN, DOMAIN
from homeassistant.core import HomeAssistant


@pytest.fixture
def mock_tado_api() -> Generator[MagicMock]:
    """Mock the Tado API."""
    with (
        patch("homeassistant.components.tado.Tado") as mock_tado,
        patch("homeassistant.components.tado.config_flow.Tado", new=mock_tado),
    ):
        client = mock_tado.return_value
        client.device_verification_url.return_value = (
            "https://login.tado.com/oauth2/device?user_code=TEST"
        )
        client.device_activation_status.return_value = DeviceActivationStatus.COMPLETED
        client.get_me.return_value = load_json_object_fixture("me.json", DOMAIN)
        client.get_refresh_token.return_value = "refresh"
        client.rate_limit_info.return_value = {
            "limit": "1000",
            "remaining": "999",
        }
        yield client


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Mock the setup entry."""
    with patch(
        "homeassistant.components.tado.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Mock a config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_REFRESH_TOKEN: "refresh",
        },
        unique_id="1",
        version=2,
    )


@pytest.fixture
def zone_states_overrides() -> dict[str, str]:
    """Return zone state fixtures to use instead of the ones in zone_states.json."""
    return {}


@pytest.fixture
def zones_overrides() -> list[dict[str, Any]] | None:
    """Return zones to use instead of the ones in zones.json."""
    return None


@pytest.fixture
async def init_integration(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    zone_states_overrides: dict[str, str],
    zones_overrides: list[dict[str, Any]] | None,
):
    """Set up the tado integration in Home Assistant."""

    token_fixture = "token.json"
    devices_fixture = "devices.json"
    mobile_devices_fixture = "mobile_devices.json"
    me_fixture = "me.json"
    weather_fixture = "weather.json"
    home_fixture = "home.json"
    home_state_fixture = "home_state.json"
    zones_fixture = "zones.json"
    zone_states_fixture = "zone_states.json"

    # WR1 Device
    device_wr1_fixture = "device_wr1.json"

    # Smart AC with fanLevel, Vertical and Horizontal swings
    zone_6_state_fixture = "smartac4.with_fanlevel.json"
    zone_6_capabilities_fixture = "zone_with_fanlevel_horizontal_vertical_swing.json"

    # Smart AC with Swing
    zone_5_state_fixture = "smartac3.with_swing.json"
    zone_5_capabilities_fixture = "zone_with_swing_capabilities.json"

    # Water Heater 2
    zone_4_state_fixture = "tadov2.water_heater.heating.json"
    zone_4_capabilities_fixture = "water_heater_zone_capabilities.json"

    # Smart AC
    zone_3_state_fixture = "smartac3.cool_mode.json"
    zone_3_capabilities_fixture = "zone_capabilities.json"

    # Water Heater
    zone_2_state_fixture = "tadov2.water_heater.auto_mode.json"
    zone_2_capabilities_fixture = "water_heater_zone_capabilities.json"

    # Tado V2 with manual heating
    zone_1_state_fixture = "tadov2.heating.manual_mode.json"
    zone_1_capabilities_fixture = "tadov2.zone_capabilities.json"

    # Device Temp Offset
    device_temp_offset = "device_temp_offset.json"

    # Zone Default Overlay
    zone_def_overlay = "zone_default_overlay.json"

    zone_states = await async_load_json_object_fixture(
        hass, zone_states_fixture, DOMAIN
    )
    for zone_id, fixture in zone_states_overrides.items():
        zone_states["zoneStates"][zone_id] = await async_load_json_object_fixture(
            hass, fixture, DOMAIN
        )

    with (
        requests_mock.mock() as m,
        patch(
            "PyTado.interface.Tado.rate_limit_info",
            return_value={"per-day": 1000, "remaining": 100},
        ),
    ):
        m.post(
            "https://auth.tado.com/oauth/token",
            text=await async_load_fixture(hass, token_fixture, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/me",
            text=await async_load_fixture(hass, me_fixture, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/",
            text=await async_load_fixture(hass, home_fixture, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/weather",
            text=await async_load_fixture(hass, weather_fixture, DOMAIN),
            headers={
                "RateLimit-Policy": '"perday";q=20000;w=86400',
                "RateLimit": '"perday";r=15211',
            },
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/state",
            text=await async_load_fixture(hass, home_state_fixture, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/devices",
            text=await async_load_fixture(hass, devices_fixture, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/mobileDevices",
            text=await async_load_fixture(hass, mobile_devices_fixture, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/devices/WR1/",
            text=await async_load_fixture(hass, device_wr1_fixture, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/devices/WR1/temperatureOffset",
            text=await async_load_fixture(hass, device_temp_offset, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/devices/WR4/temperatureOffset",
            text=await async_load_fixture(hass, device_temp_offset, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/heatingCircuits",
            text=await async_load_fixture(hass, "heating_circuits.json", DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/zones/1/control",
            text=await async_load_fixture(hass, "zone_control.json", DOMAIN),
        )
        zones_mock_kwargs: dict[str, Any] = (
            {"json": zones_overrides}
            if zones_overrides is not None
            else {"text": await async_load_fixture(hass, zones_fixture, DOMAIN)}
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/zones",
            **zones_mock_kwargs,
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/zoneStates",
            json=zone_states,
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/zones/6/capabilities",
            text=await async_load_fixture(hass, zone_6_capabilities_fixture, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/zones/5/capabilities",
            text=await async_load_fixture(hass, zone_5_capabilities_fixture, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/zones/4/capabilities",
            text=await async_load_fixture(hass, zone_4_capabilities_fixture, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/zones/3/capabilities",
            text=await async_load_fixture(hass, zone_3_capabilities_fixture, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/zones/2/capabilities",
            text=await async_load_fixture(hass, zone_2_capabilities_fixture, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/zones/1/capabilities",
            text=await async_load_fixture(hass, zone_1_capabilities_fixture, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/zones/1/defaultOverlay",
            text=await async_load_fixture(hass, zone_def_overlay, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/zones/2/defaultOverlay",
            text=await async_load_fixture(hass, zone_def_overlay, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/zones/3/defaultOverlay",
            text=await async_load_fixture(hass, zone_def_overlay, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/zones/4/defaultOverlay",
            text=await async_load_fixture(hass, zone_def_overlay, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/zones/5/defaultOverlay",
            text=await async_load_fixture(hass, zone_def_overlay, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/zones/6/defaultOverlay",
            text=await async_load_fixture(hass, zone_def_overlay, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/zones/6/state",
            text=await async_load_fixture(hass, zone_6_state_fixture, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/zones/5/state",
            text=await async_load_fixture(hass, zone_5_state_fixture, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/zones/4/state",
            text=await async_load_fixture(hass, zone_4_state_fixture, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/zones/3/state",
            text=await async_load_fixture(hass, zone_3_state_fixture, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/zones/2/state",
            text=await async_load_fixture(hass, zone_2_state_fixture, DOMAIN),
        )
        m.get(
            "https://my.tado.com/api/v2/homes/1/zones/1/state",
            text=await async_load_fixture(hass, zone_1_state_fixture, DOMAIN),
        )
        m.post(
            "https://login.tado.com/oauth2/token",
            text=await async_load_fixture(hass, token_fixture, DOMAIN),
        )

        entry = MockConfigEntry(
            domain=DOMAIN,
            version=2,
            data={
                CONF_REFRESH_TOKEN: "mock-token",
            },
            options={"fallback": "NEXT_TIME_BLOCK"},
        )
        entry.add_to_hass(hass)

        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        # Some data, like the child lock, is only filled by a later poll. The
        # interval depends on the rate limit and the time of day.
        freezer.tick(entry.runtime_data.update_interval)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

        yield
