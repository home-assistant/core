"""Common fixtures for the SolarEdge tests."""

from collections.abc import Generator
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, Mock, patch

from aiosolaredge.v2 import (
    BatteryEnergy,
    BatteryTelemetry,
    Inventory,
    MeterTelemetry,
    Overview,
    Reading,
    Resolution,
    Site,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry
from solaredge_web import EnergyData

from homeassistant.components.application_credentials import (
    DOMAIN as APPLICATION_CREDENTIALS_DOMAIN,
    ClientCredential,
    async_import_client_credential,
)
from homeassistant.components.solaredge.const import CONF_SITE_ID, DOMAIN
from homeassistant.const import CONF_PASSWORD, CONF_TOKEN, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

SITE_ID = "1234567"
TOKEN = {
    "access_token": "access-token",
    "refresh_token": "refresh-token",
    "expires_at": 4102444800,
    "expires_in": 7200,
}
USERNAME = "test-username"
PASSWORD = "test-password"
CLIENT_ID = "client-id"
CLIENT_SECRET = "client-secret"


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.solaredge.async_setup_entry",
        return_value=None,
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
async def setup_credentials(hass: HomeAssistant) -> None:
    """Set up SolarEdge application credentials."""
    assert await async_setup_component(hass, APPLICATION_CREDENTIALS_DOMAIN, {})
    await async_import_client_credential(
        hass,
        DOMAIN,
        ClientCredential(CLIENT_ID, CLIENT_SECRET),
    )


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a MockConfigEntry with OAuth."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="SolarEdge",
        unique_id=SITE_ID,
        data={
            CONF_SITE_ID: SITE_ID,
            "auth_implementation": DOMAIN,
            CONF_TOKEN: TOKEN,
        },
        version=2,
    )


@pytest.fixture
def mock_config_entry_web_login() -> MockConfigEntry:
    """Return a MockConfigEntry with web login auth."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="SolarEdge",
        unique_id=SITE_ID,
        data={
            CONF_SITE_ID: SITE_ID,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
        },
    )


def readings(*values: float | None) -> list[Reading]:
    """Return quarter-hour readings ending now, oldest first."""
    now = dt_util.utcnow()
    return [
        Reading(value, now - timedelta(minutes=15 * (len(values) - 1 - i)))
        for i, value in enumerate(values)
    ]


def meter(
    *,
    production: float | None = None,
    consumption: float | None = None,
    imported: float | None = None,
    exported: float | None = None,
) -> MeterTelemetry:
    """Return meter telemetry with one sample per given value."""
    return MeterTelemetry(
        production_power=[] if production is None else readings(production),
        consumption_power=[] if consumption is None else readings(consumption),
        import_power=[] if imported is None else readings(imported),
        export_power=[] if exported is None else readings(exported),
        raw={},
    )


def battery(
    *,
    charge: float | None = None,
    discharge: float | None = None,
    level: float | None = None,
) -> BatteryTelemetry:
    """Return battery telemetry with one sample per given value."""
    return BatteryTelemetry(
        charge_power=[] if charge is None else readings(charge),
        discharge_power=[] if discharge is None else readings(discharge),
        state_of_energy=[] if level is None else readings(level),
        raw={},
    )


def counters(charged: list[float], discharged: list[float]) -> BatteryEnergy:
    """Return battery lifetime counters."""
    return BatteryEnergy(readings(*charged), readings(*discharged), raw={})


SITE = {
    "siteId": int(SITE_ID),
    "name": "Test Site",
    "activationStatus": "Active",
    "peakPower": 5.5,
    "installationDate": "2024-01-01T00:00:00Z",
    # Same zone as Home Assistant's tests, so calendar days line up.
    "location": {"timezone": "US/Pacific"},
}
DEVICES = [
    {
        "type": "METER",
        "serialNumber": "M-001",
        "name": "Production meter",
        "manufacturer": "Acme",
    },
    {
        "type": "METER",
        "serialNumber": "M-002",
        "name": "Consumption meter",
        "manufacturer": "Acme",
    },
    {"type": "GATEWAY", "serialNumber": "G-001", "name": "Gateway1"},
    {
        "type": "BATTERY",
        "serialNumber": "BAT001",
        "name": "Battery1",
        "manufacturer": "Acme",
    },
    {
        "type": "INVERTER",
        "serialNumber": "INV-001",
        "name": "Inverter1",
        "manufacturer": "Acme",
    },
    {
        "type": "INVERTER",
        "serialNumber": "INV-002",
        "name": "Inverter2",
        "manufacturer": "Acme",
    },
    {
        "type": "INVERTER",
        "serialNumber": "INV-003",
        "name": "Inverter3",
        "manufacturer": "Acme",
    },
]
OVERVIEW = {
    "production": {
        "unit": "WH",
        "total": 12345.0,
        "toSelfConsumption": 5432.0,
        "toGrid": 6913.0,
    },
    "consumption": {"unit": "WH", "total": 9876.0, "fromGrid": 4444.0},
}


@pytest.fixture(name="solaredge_client")
def mock_solaredge_client_fixture() -> Generator[Mock]:
    """Mock the aiosolaredge V2 client for a site with a meter and a battery."""

    async def energy(
        site_id: str, start: datetime, end: datetime, resolution: Resolution
    ) -> list[Reading]:
        # The year starts in January; outside January, so does no month.
        is_year = start.month == 1 and dt_util.now().month != 1
        return readings(50000.0 if is_year else 10000.0)

    client = Mock()
    client.site = AsyncMock(return_value=Site.from_api(SITE))
    client.inventory = AsyncMock(return_value=Inventory.from_api(DEVICES))
    client.overview = AsyncMock(return_value=Overview.from_api(OVERVIEW))
    client.energy = AsyncMock(side_effect=energy)
    client.lifetime_energy = AsyncMock(return_value=Reading(100000.0, dt_util.utcnow()))
    client.power = AsyncMock(return_value=readings(1234.5))
    client.meter_telemetry = AsyncMock(
        return_value={
            "M-001": meter(
                production=1500.0, consumption=1500.0, imported=250.0, exported=0.0
            )
        }
    )
    client.storage_telemetry = AsyncMock(
        return_value={"BAT001": battery(charge=250.0, discharge=0.0, level=75.0)}
    )
    client.storage_lifetime_energy = AsyncMock(
        return_value={"BAT001": counters([1000.0, 1500.0], [500.0, 800.0])}
    )
    with (
        patch(
            "homeassistant.components.solaredge.config_flow.SolarEdgeV2",
            return_value=client,
        ),
        patch(
            "homeassistant.components.solaredge.SolarEdgeV2",
            return_value=client,
        ),
        patch(
            "homeassistant.components.solaredge.config_entry_oauth2_flow."
            "async_get_config_entry_implementation",
            new=AsyncMock(return_value=Mock()),
        ),
        patch(
            "homeassistant.components.solaredge.config_entry_oauth2_flow.OAuth2Session"
        ) as oauth_session,
    ):
        oauth_session.return_value.token = TOKEN
        oauth_session.return_value.async_ensure_token_valid = AsyncMock()
        yield client


@pytest.fixture(name="solaredge_web_api")
def mock_solaredge_web_api_fixture() -> Generator[AsyncMock]:
    """Mock a successful SolarEdge Web API."""
    with (
        patch(
            "homeassistant.components.solaredge.config_flow.SolarEdgeWeb", autospec=True
        ) as mock_web_api_flow,
        patch(
            "homeassistant.components.solaredge.coordinator.SolarEdgeWeb", autospec=True
        ) as mock_web_api_coord,
    ):
        # Ensure both patches use the same mock instance
        api = mock_web_api_flow.return_value
        mock_web_api_coord.return_value = api
        api.async_get_equipment.return_value = {
            "7A012345-CA": {"name": "Optimizer 1.1", "type": "OPTIMIZER"},
            "7A012346-CA": {"name": "Optimizer 1.2", "type": "OPTIMIZER"},
        }
        api.async_get_energy_data.return_value = [
            EnergyData(
                start_time=dt_util.as_utc(datetime(2025, 1, 1, 10, 0)),
                values={"7A012345-CA": 10.0, "7A012346-CA": 20.0},
            ),
        ]
        yield api
