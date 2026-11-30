"""Tests for the SolarEdge V2 API client."""

import asyncio
from datetime import date, datetime, timedelta
import time
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from aiosolaredge.v2 import (
    AuthenticationError,
    BatteryTelemetry,
    Consumption,
    Device,
    InvalidResponseError,
    Inventory,
    Overview,
    PermissionDeniedError,
    Production,
    RateLimitError,
    Reading,
    Site,
    SolarEdgeV2ConnectionError,
    SolarEdgeV2Error,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.solaredge.api import (
    SolarEdgeApiError,
    SolarEdgeAuthError,
    SolarEdgeConnectionError,
    SolarEdgeNotFoundError,
    SolarEdgeRateLimitError,
    SolarEdgeV2,
    _latest_storage_values,
)
from homeassistant.components.solaredge.const import CONF_SITE_ID, DOMAIN
from homeassistant.const import CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    OAuth2TokenRequestConnectionError,
    OAuth2TokenRequestReauthError,
    OAuth2TokenRequestTransientError,
)
from homeassistant.helpers import config_entry_oauth2_flow
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .conftest import SITE_ID

API_BASE_URL = "https://monitoringapi.solaredge.com/v2"
NOW = datetime.fromisoformat("2026-10-21T12:15:00+00:00")


def _metric(unit: str | None, *values: float | None) -> dict[str, Any]:
    """Return a V2 metric with quarter-hour samples ending at NOW."""
    samples = [
        {
            "timestamp": (
                NOW - timedelta(minutes=15 * (len(values) - 1 - i))
            ).isoformat(),
            "value": value,
        }
        for i, value in enumerate(values)
    ]
    return {"values": samples} if unit is None else {"unit": unit, "values": samples}


def _readings(*values: float | None) -> list[Reading]:
    """Return readings with quarter-hour timestamps ending at NOW."""
    return [
        Reading(value, NOW - timedelta(minutes=15 * (len(values) - 1 - i)))
        for i, value in enumerate(values)
    ]


def _site(**raw: Any) -> Site:
    """Return a site model."""
    return Site(int(SITE_ID), "Home", 5000.0, "UTC", "Active", None, raw)


async def test_get_overview_translates_v2_data(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test V2 responses are translated without changing entity semantics."""

    async def async_access_token() -> str:
        return "access-token"

    aioclient_mock.get(
        f"{API_BASE_URL}/sites/{SITE_ID}/overview",
        json={
            "production": {
                "total": 2.5,
                "unit": "KWH",
                "toSelfConsumption": 1.0,
                "toGrid": 1.5,
            },
            "consumption": {"total": 1.8, "unit": "KWH", "fromGrid": 0.8},
        },
    )
    aioclient_mock.get(
        f"{API_BASE_URL}/sites/{SITE_ID}/energy",
        json={
            "unit": "KWH",
            "resolution": "TOTAL",
            "values": [{"timestamp": NOW.isoformat(), "value": 12.0}],
        },
    )
    aioclient_mock.get(
        f"{API_BASE_URL}/sites/{SITE_ID}/lifetime-energy",
        json={"energy": 4.2, "unit": "MWH", "lastUpdateTime": NOW.isoformat()},
    )
    aioclient_mock.get(
        f"{API_BASE_URL}/sites/{SITE_ID}/meters/telemetry",
        json={
            "meters": {
                "meter-1": {
                    "productionPower": _metric("W", 1234),
                    "consumptionPower": _metric("W", 900),
                    "importPower": _metric("W", 0),
                    "exportPower": _metric("W", 334),
                }
            }
        },
    )

    api = SolarEdgeV2(async_get_clientsession(hass), async_access_token)
    result = await api.get_overview(SITE_ID)

    assert result["overview"]["lifeTimeData"]["energy"] == 4_200_000
    assert result["overview"]["lastDayData"]["energy"] == 2500
    assert result["overview"]["lastMonthData"]["energy"] == 12_000
    assert result["overview"]["currentPower"]["power"] == 1234


async def test_rate_limit_error_distinguishes_monthly_limit(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test monthly credit exhaustion is distinguishable from CPM limiting."""

    async def async_access_token() -> str:
        return "access-token"

    aioclient_mock.get(
        f"{API_BASE_URL}/sites/{SITE_ID}",
        status=429,
        headers={"x-ratelimit-remaining-minute": "7"},
        json={"message": "Monthly credit limit reached."},
    )
    api = SolarEdgeV2(async_get_clientsession(hass), async_access_token)

    with pytest.raises(SolarEdgeRateLimitError) as exc_info:
        await api.get_details(SITE_ID)

    assert exc_info.value.monthly_limit
    assert exc_info.value.retry_after is not None
    assert exc_info.value.retry_after > 0


async def test_rate_limit_without_headers_is_transient(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test an unspecified 429 does not disable requests for the month."""

    async def async_access_token() -> str:
        return "access-token"

    aioclient_mock.get(
        f"{API_BASE_URL}/sites/{SITE_ID}",
        status=429,
        json={"message": "Too many requests."},
    )
    api = SolarEdgeV2(async_get_clientsession(hass), async_access_token)

    with pytest.raises(SolarEdgeRateLimitError) as exc_info:
        await api.get_details(SITE_ID)

    assert not exc_info.value.monthly_limit
    assert exc_info.value.retry_after is None


async def test_get_inventory_accepts_top_level_device_list(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test the documented top-level V2 device list."""

    async def async_access_token() -> str:
        return "access-token"

    aioclient_mock.get(
        f"{API_BASE_URL}/sites/{SITE_ID}/devices",
        json=[
            {"type": "INVERTER", "serialNumber": "inverter-1"},
            {"type": "BATTERY", "serialNumber": "battery-1"},
            {"type": "METER", "serialNumber": "meter-1"},
            {"type": "METER", "serialNumber": "meter-1"},
            {"type": "METER", "serialNumber": None},
        ],
    )
    api = SolarEdgeV2(async_get_clientsession(hass), async_access_token)

    result = await api.get_inventory(SITE_ID)

    assert result["Inventory"]["inverters"][0]["SN"] == "inverter-1"
    assert result["Inventory"]["batteries"][0]["SN"] == "battery-1"
    assert result["Inventory"]["meters"] == [
        {"type": "METER", "serialNumber": "meter-1", "SN": "meter-1"}
    ]


async def test_power_flow_accepts_serial_keyed_telemetry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test the documented serial-keyed meter and storage responses."""

    async def async_access_token() -> str:
        return "access-token"

    aioclient_mock.get(
        f"{API_BASE_URL}/sites/{SITE_ID}/devices",
        json=[{"type": "BATTERY", "serialNumber": "battery-1"}],
    )
    aioclient_mock.get(
        f"{API_BASE_URL}/sites/{SITE_ID}/meters/telemetry",
        json={
            "meters": {
                "meter-1": {
                    "productionPower": {
                        "unit": "W",
                        "values": [
                            {"timestamp": "2026-10-21T12:00:00Z", "value": 2500},
                            {"timestamp": "2026-10-21T12:15:00Z", "value": None},
                        ],
                    },
                    "consumptionPower": {
                        "unit": "W",
                        "values": [
                            {"timestamp": "2026-10-21T12:00:00Z", "value": 1800}
                        ],
                    },
                    "exportPower": {
                        "unit": "W",
                        "values": [{"timestamp": "2026-10-21T12:00:00Z", "value": 700}],
                    },
                }
            }
        },
    )
    aioclient_mock.get(
        f"{API_BASE_URL}/sites/{SITE_ID}/storage/telemetry",
        json={
            "storage": {
                "battery-1": {
                    "chargePower": {
                        "unit": "W",
                        "values": [{"timestamp": "2026-10-21T12:00:00Z", "value": 300}],
                    },
                    "dischargePower": {
                        "unit": "W",
                        "values": [{"timestamp": "2026-10-21T12:00:00Z", "value": 0}],
                    },
                    "stateOfEnergy": {
                        "unit": "%",
                        "values": [{"timestamp": "2026-10-21T12:00:00Z", "value": 65}],
                    },
                }
            }
        },
    )
    api = SolarEdgeV2(async_get_clientsession(hass), async_access_token)
    await api.get_inventory(SITE_ID)

    result = await api.get_current_power_flow(SITE_ID)

    power_flow = result["siteCurrentPowerFlow"]
    assert power_flow["PV"]["currentPower"] == 2500
    assert power_flow["LOAD"]["currentPower"] == 1800
    assert power_flow["GRID"]["currentPower"] == 700
    assert power_flow["STORAGE"]["currentPower"] == 300
    assert power_flow["STORAGE"]["chargeLevel"] == 65
    assert {"from": "PV", "to": "GRID"} in power_flow["connections"]
    assert {"from": "PV", "to": "STORAGE"} in power_flow["connections"]


async def test_power_flow_falls_back_to_site_power(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test PV power comes from the site endpoint when meters omit production."""

    async def async_access_token() -> str:
        return "access-token"

    aioclient_mock.get(
        f"{API_BASE_URL}/sites/{SITE_ID}/meters/telemetry",
        json={
            "meters": {
                "meter-1": {
                    "consumptionPower": _metric(None, 500),
                    "importPower": _metric(None, 200),
                }
            }
        },
    )
    aioclient_mock.get(
        f"{API_BASE_URL}/sites/{SITE_ID}/power",
        json={"unit": "W", "resolution": "QUARTER_HOUR", **_metric(None, 700, None)},
    )
    api = SolarEdgeV2(async_get_clientsession(hass), async_access_token)

    result = await api.get_current_power_flow(SITE_ID)

    assert result["siteCurrentPowerFlow"]["PV"]["currentPower"] == 700


async def test_concurrent_cache_misses_are_coalesced(
    hass: HomeAssistant,
) -> None:
    """Test concurrent requests for one resource use a single API call."""

    async def async_access_token() -> str:
        return "access-token"

    api = SolarEdgeV2(async_get_clientsession(hass), async_access_token)
    api._client.site = AsyncMock(return_value=_site())

    await asyncio.gather(api.get_details(SITE_ID), api.get_details(SITE_ID))

    api._client.site.assert_awaited_once()


async def test_dated_cache_entries_are_retired() -> None:
    """Test dated cache entries and their locks do not accumulate."""

    async def async_access_token() -> str:
        return "access-token"

    api = SolarEdgeV2(AsyncMock(), async_access_token)
    request = AsyncMock(return_value={})

    await api._cached(f"overview:{SITE_ID}:day:2026-10-21", timedelta(hours=1), request)
    api._cache_locks[f"overview:{SITE_ID}:day:2026-10-20"] = asyncio.Lock()
    await api._cached(f"overview:{SITE_ID}:day:2026-10-22", timedelta(hours=1), request)

    assert set(api._cache) == {f"overview:{SITE_ID}:day:2026-10-22"}
    assert set(api._cache_locks) == {f"overview:{SITE_ID}:day:2026-10-22"}


async def test_request_timeout_is_mapped(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test request timeouts use the integration connection error."""

    async def async_access_token() -> str:
        return "access-token"

    aioclient_mock.get(f"{API_BASE_URL}/sites/{SITE_ID}", exc=TimeoutError())
    api = SolarEdgeV2(async_get_clientsession(hass), async_access_token)

    with pytest.raises(SolarEdgeConnectionError):
        await api.get_details(SITE_ID)


async def test_empty_meter_response_does_not_disable_future_polling(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a temporary empty meter response is retried later."""

    async def async_access_token() -> str:
        return "access-token"

    url = f"{API_BASE_URL}/sites/{SITE_ID}/meters/telemetry"
    aioclient_mock.get(url, json={"meters": {}})
    api = SolarEdgeV2(async_get_clientsession(hass), async_access_token)

    assert await api._meter_telemetry(SITE_ID, NOW) == {}
    assert api._meter_supported


async def test_lifetime_energy_is_interpolated() -> None:
    """Test lifetime energy increases between provider refreshes."""

    async def async_access_token() -> str:
        return "access-token"

    api = SolarEdgeV2(AsyncMock(), async_access_token)
    current_day = date(2026, 10, 21)

    assert api._estimated_lifetime_energy(1_000, 100, current_day, True) == 1_000
    assert api._estimated_lifetime_energy(1_000, 125, current_day, False) == 1_025
    assert api._estimated_lifetime_energy(1_000, 10, date(2026, 10, 22), False) == 1_035


async def test_missing_daily_energy_preserves_lifetime_baseline() -> None:
    """Test a missing daily sample does not reset or inflate the baseline."""

    async def async_access_token() -> str:
        return "access-token"

    api = SolarEdgeV2(AsyncMock(), async_access_token)
    current_day = date(2026, 10, 21)

    assert api._estimated_lifetime_energy(1_000, 100, current_day, True) == 1_000
    assert api._estimated_lifetime_energy(1_000, 125, current_day, False) == 1_025
    assert api._estimated_lifetime_energy(1_000, None, current_day, False) == 1_025
    assert api._estimated_lifetime_energy(1_000, 130, current_day, False) == 1_030


async def test_missing_daily_energy_after_refresh_sets_next_baseline() -> None:
    """Test the first valid daily sample after a missing refresh is a baseline."""

    async def async_access_token() -> str:
        return "access-token"

    api = SolarEdgeV2(AsyncMock(), async_access_token)
    current_day = date(2026, 10, 21)

    assert api._estimated_lifetime_energy(1_000, None, current_day, True) == 1_000
    assert api._estimated_lifetime_energy(1_000, 100, current_day, False) == 1_000
    assert api._estimated_lifetime_energy(1_000, 125, current_day, False) == 1_025


async def test_invalid_zero_lifetime_is_not_interpolated() -> None:
    """Test a zero provider lifetime does not create a false reset."""

    async def async_access_token() -> str:
        return "access-token"

    api = SolarEdgeV2(AsyncMock(), async_access_token)
    api._client.overview = AsyncMock(
        return_value=Overview(Production(100, None, None, None, {}), None, {})
    )
    api._client.energy = AsyncMock(return_value=_readings(100))
    api._client.lifetime_energy = AsyncMock(return_value=Reading(0, NOW))
    api._client.meter_telemetry = AsyncMock(return_value={})
    api._client.power = AsyncMock(return_value=[])

    result = await api.get_overview(SITE_ID)

    assert result["overview"]["lifeTimeData"]["energy"] is None


async def test_missing_power_remains_unknown(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test absent power samples remain unknown instead of becoming zero."""

    async def async_access_token() -> str:
        return "access-token"

    aioclient_mock.get(
        f"{API_BASE_URL}/sites/{SITE_ID}/meters/telemetry",
        json={"meters": {}},
    )
    aioclient_mock.get(
        f"{API_BASE_URL}/sites/{SITE_ID}/power",
        json={"unit": "W", "resolution": "QUARTER_HOUR", **_metric(None, None)},
    )
    api = SolarEdgeV2(async_get_clientsession(hass), async_access_token)

    result = await api.get_current_power_flow(SITE_ID)

    assert result["siteCurrentPowerFlow"]["PV"]["currentPower"] is None


async def test_overview_missing_power_remains_unknown() -> None:
    """Test the overview also preserves an absent power reading."""

    async def async_access_token() -> str:
        return "access-token"

    api = SolarEdgeV2(AsyncMock(), async_access_token)
    api._client.overview = AsyncMock(return_value=Overview(None, None, {}))
    api._client.energy = AsyncMock(return_value=[])
    api._client.lifetime_energy = AsyncMock(return_value=Reading(1_000, NOW))
    api._client.meter_telemetry = AsyncMock(return_value={})
    api._client.power = AsyncMock(return_value=_readings(None))

    result = await api.get_overview(SITE_ID)

    assert result["overview"]["currentPower"]["power"] is None


async def test_power_flow_uses_net_grid_and_storage_power(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test simultaneous import/export and charge/discharge are netted."""

    async def async_access_token() -> str:
        return "access-token"

    aioclient_mock.get(
        f"{API_BASE_URL}/sites/{SITE_ID}/devices",
        json=[{"type": "BATTERY", "serialNumber": "battery-1"}],
    )
    aioclient_mock.get(
        f"{API_BASE_URL}/sites/{SITE_ID}/meters/telemetry",
        json={
            "meters": {
                "meter-1": {
                    "productionPower": _metric("W", 500),
                    "importPower": _metric("W", 300),
                    "exportPower": _metric("W", 200),
                }
            }
        },
    )
    aioclient_mock.get(
        f"{API_BASE_URL}/sites/{SITE_ID}/storage/telemetry",
        json={
            "storage": {
                "battery-1": {
                    "chargePower": _metric("W", 300),
                    "dischargePower": _metric("W", 100),
                }
            }
        },
    )
    api = SolarEdgeV2(async_get_clientsession(hass), async_access_token)
    await api.get_inventory(SITE_ID)

    result = await api.get_current_power_flow(SITE_ID)

    power_flow = result["siteCurrentPowerFlow"]
    assert power_flow["GRID"]["currentPower"] == 100
    assert {"from": "GRID", "to": "Load"} in power_flow["connections"]
    assert power_flow["STORAGE"]["currentPower"] == 200
    assert power_flow["STORAGE"]["status"] == "Charging"


async def test_power_flow_exposes_storage_level_without_power() -> None:
    """Test storage charge level is available without a power sample."""

    async def async_access_token() -> str:
        return "access-token"

    api = SolarEdgeV2(AsyncMock(), async_access_token)
    api._client.inventory = AsyncMock(
        return_value=Inventory(
            [], [], [Device("BATTERY", "battery-1", *[None] * 8, {})], []
        )
    )
    await api.get_inventory(SITE_ID)
    api._client.meter_telemetry = AsyncMock(return_value={})
    api._client.power = AsyncMock(return_value=[])
    api._client.storage_telemetry = AsyncMock(
        return_value={"battery-1": BatteryTelemetry([], [], _readings(60), {})}
    )

    result = await api.get_current_power_flow(SITE_ID)

    assert result["siteCurrentPowerFlow"]["STORAGE"] == {
        "status": None,
        "currentPower": None,
        "chargeLevel": 60,
    }


async def test_storage_telemetry_is_sorted_and_preserves_unknown_counters(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test storage samples are chronological and absent counters stay unknown."""

    async def async_access_token() -> str:
        return "access-token"

    aioclient_mock.get(
        f"{API_BASE_URL}/sites/{SITE_ID}/storage/telemetry",
        json={
            "storage": {
                "battery-1": {
                    "stateOfEnergy": {
                        "unit": "%",
                        "values": [
                            {"timestamp": "2026-10-21T12:15:00Z", "value": 60},
                            {"timestamp": "2026-10-21T12:00:00Z", "value": 55},
                        ],
                    }
                }
            }
        },
    )
    aioclient_mock.get(
        f"{API_BASE_URL}/sites/{SITE_ID}/storage/lifetime-energy",
        json={"batteries": []},
    )
    api = SolarEdgeV2(async_get_clientsession(hass), async_access_token)

    result = await api.get_storage_data(
        SITE_ID,
        datetime.fromisoformat("2026-10-21T00:00:00+00:00"),
        NOW,
    )

    samples = result["storageData"]["batteries"][0]["telemetries"]
    assert [sample["timeStamp"] for sample in samples] == [
        "2026-10-21T12:00:00+00:00",
        "2026-10-21T12:15:00+00:00",
    ]
    assert [sample["batteryPercentageState"] for sample in samples] == [55, 60]
    assert samples[-1]["lifeTimeEnergyCharged"] is None
    assert samples[-1]["lifeTimeEnergyDischarged"] is None


async def test_storage_data_merges_lifetime_counters(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test battery power and lifetime counters are merged per sample."""

    async def async_access_token() -> str:
        return "access-token"

    aioclient_mock.get(
        f"{API_BASE_URL}/sites/{SITE_ID}/storage/telemetry",
        json={
            "storage": {
                "battery-1": {
                    "chargePower": _metric("W", 300, None),
                    "dischargePower": _metric("W", 0, 50),
                }
            }
        },
    )
    aioclient_mock.get(
        f"{API_BASE_URL}/sites/{SITE_ID}/storage/lifetime-energy",
        json={
            "batteries": [
                {
                    "serialNumber": "battery-1",
                    "unit": "KWH",
                    "lifetimeEnergyCharged": _metric(None, 1, 2)["values"],
                    "lifetimeEnergyDischarged": _metric(None, 3, 4)["values"],
                }
            ]
        },
    )
    api = SolarEdgeV2(async_get_clientsession(hass), async_access_token)

    result = await api.get_storage_data(
        SITE_ID, datetime.fromisoformat("2026-10-21T00:00:00+00:00"), NOW
    )

    first, last = result["storageData"]["batteries"][0]["telemetries"]
    assert (first["power"], last["power"]) == (-300, 50)
    assert (first["lifeTimeEnergyCharged"], last["lifeTimeEnergyCharged"]) == (
        1000,
        2000,
    )
    assert last["lifeTimeEnergyDischarged"] == 4000


async def test_storage_data_without_batteries(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a site without storage needs no lifetime-counter request."""

    async def async_access_token() -> str:
        return "access-token"

    aioclient_mock.get(
        f"{API_BASE_URL}/sites/{SITE_ID}/storage/telemetry",
        json={"storage": {}},
    )
    api = SolarEdgeV2(async_get_clientsession(hass), async_access_token)

    assert await api.get_storage_data(
        SITE_ID, datetime.fromisoformat("2026-10-21T00:00:00+00:00"), NOW
    ) == {"storageData": {"batteries": []}}
    assert aioclient_mock.call_count == 1


def test_multiple_battery_percentage_is_not_order_dependent() -> None:
    """Test multiple battery percentages do not create a false aggregate."""
    data = {
        "battery-1": BatteryTelemetry([], [], _readings(20), {}),
        "battery-2": BatteryTelemetry([], [], _readings(80), {}),
    }

    assert _latest_storage_values(data) == (None, None, None)


def test_multiple_battery_percentage_stays_unknown_when_one_is_missing() -> None:
    """Test one available percentage is not treated as a site aggregate."""
    data = {
        "battery-1": BatteryTelemetry([], [], _readings(20), {}),
        "battery-2": BatteryTelemetry(_readings(100), [], [], {}),
    }

    assert _latest_storage_values(data) == (100, None, None)


def test_storage_metrics_use_latest_independent_samples() -> None:
    """Test each storage metric uses its latest non-null sample."""
    data = {
        "battery-1": BatteryTelemetry(_readings(100, None), [], _readings(60), {}),
    }

    assert _latest_storage_values(data) == (100, None, 60)


async def test_rotated_refresh_token_is_persisted(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    setup_credentials: None,
) -> None:
    """Test every rotated refresh token is stored in the config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="SolarEdge",
        unique_id=SITE_ID,
        data={
            CONF_SITE_ID: SITE_ID,
            "auth_implementation": DOMAIN,
            CONF_TOKEN: {
                "access_token": "expired-access-token",
                "refresh_token": "old-refresh-token",
                "expires_at": time.time() - 60,
                "expires_in": 7200,
            },
        },
        version=2,
    )
    entry.add_to_hass(hass)
    implementation = (
        await config_entry_oauth2_flow.async_get_config_entry_implementation(
            hass, entry
        )
    )
    session = config_entry_oauth2_flow.OAuth2Session(hass, entry, implementation)

    with patch(
        "homeassistant.components.solaredge.application_credentials.async_request_token",
        return_value={
            "access_token": "new-access-token",
            "refresh_token": "rotated-refresh-token",
            "expires_in": 7200,
            "token_type": "Bearer",
        },
    ) as request_token:
        await session.async_ensure_token_valid()

    assert request_token.call_args.args[1]["grant_type"] == "refresh_token"

    assert entry.data[CONF_TOKEN]["access_token"] == "new-access-token"
    assert entry.data[CONF_TOKEN]["refresh_token"] == "rotated-refresh-token"


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (AuthenticationError(http_status=401), SolarEdgeAuthError),
        (PermissionDeniedError(http_status=403), SolarEdgeAuthError),
        (InvalidResponseError(), SolarEdgeApiError),
        (SolarEdgeV2ConnectionError(), SolarEdgeConnectionError),
        (SolarEdgeV2Error(http_status=404), SolarEdgeNotFoundError),
        (SolarEdgeV2Error(http_status=400), SolarEdgeConnectionError),
        (ValueError("Site ID must contain ASCII digits only"), SolarEdgeNotFoundError),
    ],
)
async def test_library_errors_are_mapped(
    error: Exception, expected: type[Exception]
) -> None:
    """Test library errors map to the integration's errors."""

    async def async_access_token() -> str:
        return "access-token"

    api = SolarEdgeV2(AsyncMock(), async_access_token)
    api._client.site = AsyncMock(side_effect=error)

    with pytest.raises(expected):
        await api.get_details(SITE_ID)


async def test_monthly_limit_blocks_requests_until_next_month() -> None:
    """Test no request is sent after the monthly allowance runs out."""

    async def async_access_token() -> str:
        return "access-token"

    api = SolarEdgeV2(AsyncMock(), async_access_token)
    api._client.site = AsyncMock(side_effect=RateLimitError(None, True))

    with pytest.raises(SolarEdgeRateLimitError) as first:
        await api.get_details(SITE_ID)
    assert first.value.monthly_limit
    assert first.value.retry_after

    with pytest.raises(SolarEdgeRateLimitError) as second:
        await api.get_details(SITE_ID)
    assert second.value.monthly_limit
    assert second.value.retry_after is None
    api._client.site.assert_awaited_once()


async def test_short_rate_limit_keeps_retry_after() -> None:
    """Test a per-minute limit keeps SolarEdge's delay."""

    async def async_access_token() -> str:
        return "access-token"

    api = SolarEdgeV2(AsyncMock(), async_access_token)
    api._client.site = AsyncMock(side_effect=RateLimitError(42.5, False))

    with pytest.raises(SolarEdgeRateLimitError) as err:
        await api.get_details(SITE_ID)
    assert not err.value.monthly_limit
    assert err.value.retry_after == 42


async def test_get_details_shapes_site(hass: HomeAssistant) -> None:
    """Test site details keep the V1 layout, with peak power in kW."""

    async def async_access_token() -> str:
        return "access-token"

    api = SolarEdgeV2(async_get_clientsession(hass), async_access_token)
    api._client.site = AsyncMock(
        return_value=_site(type="Optimizers & Inverters", primaryModule={"model": "x"})
    )

    details = (await api.get_details(SITE_ID))["details"]

    assert details["id"] == SITE_ID
    assert details["status"] == "Active"
    assert details["peakPower"] == 5
    assert details["type"] == "Optimizers & Inverters"
    assert details["primaryModule"] == {"model": "x"}


async def test_get_energy_details(hass: HomeAssistant) -> None:
    """Test overview totals become V1 energy-details meters, skipping unknowns."""

    async def async_access_token() -> str:
        return "access-token"

    api = SolarEdgeV2(async_get_clientsession(hass), async_access_token)
    api._client.overview = AsyncMock(
        return_value=Overview(
            Production(2000, 1500, 500, None, {}),
            Consumption(None, 800, None, None, {}),
            {},
        )
    )

    result = await api.get_energy_details(
        SITE_ID,
        datetime.fromisoformat("2026-10-21T00:00:00+00:00"),
        NOW,
        time_unit="DAY",
    )

    assert {
        meter["type"]: meter["values"][0]["value"]
        for meter in result["energyDetails"]["meters"]
    } == {"Production": 2000, "SelfConsumption": 500, "FeedIn": 1500, "Purchased": 800}


async def test_missing_endpoints_are_treated_as_absent() -> None:
    """Test sites without meters or storage do not raise."""

    async def async_access_token() -> str:
        return "access-token"

    api = SolarEdgeV2(AsyncMock(), async_access_token)
    not_found = SolarEdgeV2Error(http_status=404)
    api._client.meter_telemetry = AsyncMock(side_effect=not_found)
    api._client.storage_telemetry = AsyncMock(side_effect=not_found)
    api._client.storage_lifetime_energy = AsyncMock(side_effect=not_found)

    assert await api._meter_telemetry(SITE_ID, NOW) == {}
    assert api._meter_supported is False
    assert await api._meter_telemetry(SITE_ID, NOW) == {}
    api._client.meter_telemetry.assert_awaited_once()
    assert await api._storage_telemetry(SITE_ID, NOW, NOW) == {}
    assert await api._storage_energy(SITE_ID, NOW, NOW) == {}


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (SolarEdgeV2ConnectionError(), OAuth2TokenRequestConnectionError),
        (
            InvalidResponseError(http_status=200, request_info=Mock()),
            OAuth2TokenRequestConnectionError,
        ),
        (
            AuthenticationError(http_status=400, request_info=Mock()),
            OAuth2TokenRequestReauthError,
        ),
        (
            SolarEdgeV2ConnectionError(http_status=503, request_info=Mock()),
            OAuth2TokenRequestTransientError,
        ),
    ],
)
async def test_token_request_errors_are_mapped(
    hass: HomeAssistant,
    setup_credentials: None,
    error: Exception,
    expected: type[Exception],
) -> None:
    """Test token request failures map to Home Assistant's OAuth errors."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=SITE_ID,
        data={CONF_SITE_ID: SITE_ID, "auth_implementation": DOMAIN},
        version=2,
    )
    entry.add_to_hass(hass)
    implementation = (
        await config_entry_oauth2_flow.async_get_config_entry_implementation(
            hass, entry
        )
    )

    with (
        patch(
            "homeassistant.components.solaredge.application_credentials.async_request_token",
            side_effect=error,
        ),
        pytest.raises(expected),
    ):
        await implementation.async_refresh_token(
            {"refresh_token": "refresh-token", "expires_in": 7200}
        )
