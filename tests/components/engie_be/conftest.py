"""Common fixtures for the ENGIE Belgium tests."""

import asyncio
from collections.abc import Callable, Generator, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from aioengiebelgium import (
    AccountRelation,
    AuthFlow,
    BusinessAgreement,
    ConsumptionAddress,
    CustomerAccount,
    CustomerAccountRelations,
    EanPrices,
    EnergyContract,
    EnergyContractsResponse,
    EngieBeCommunicationError,
    EpexGranularity,
    EpexPayload,
    EpexSlot,
    FeatureFlag,
    HappyHourEvent,
    HappyHourWindow,
    MeteringServicePoint,
    MeteringServicePointsResponse,
    MonthlyPeaks,
    Peak,
    PricePeriod,
    PriceSlot,
    PricesResponse,
    ProductConfiguration,
    ServicePoint,
    ServicePointInstallation,
    ServicePointMarketDetails,
    SolarSurplusDay,
    SolarSurplusForecasts,
    SolarSurplusSlot,
    TouDirectionSchedule,
    TouGridMeterSchedule,
    TouSchedule,
    TouScheduleItem,
    TouSchedulesResponse,
    TouSlot,
    bare_ean,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.engie_be.const import (
    BRUSSELS_TIME_ZONE,
    CONF_MFA_METHOD,
    CONF_REFRESH_TOKEN,
    DOMAIN,
    EngieBeTouSource,
)
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_EMAIL, Platform
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er

EMAIL = "user@example.com"
PASSWORD = "hunter2"
SUBJECT = "auth0|69f5b418f3be21cc2ede9c98"
BAN = "000000000001"
BAN_2 = "000000000002"
OFFTAKE_ONLY_EAN = "541448820000000001_ID1"
OFFTAKE_INJECTION_EAN = "541448820000000002_ID1"
BAN_2_OFFTAKE_ONLY_EAN = "541448820000000003_ID1"
BAN_2_OFFTAKE_INJECTION_EAN = "541448820000000004_ID1"
EPEX_CURRENT_HOUR_UNIQUE_ID = f"{BAN}_epex_current_hour"
EPEX_TOMORROW_AVAILABLE_UNIQUE_ID = f"{BAN}_epex_tomorrow_available"
OFFTAKE_TOTAL_HOURS_UNIQUE_ID = f"{BAN}_{OFFTAKE_ONLY_EAN}_offtake_TOTAL_HOURS"
EPEX_LOW_TODAY_HOUR_UNIQUE_ID = f"{BAN}_epex_low_today_hour"
OFFTAKE_SLOT_UNIQUE_ID = f"{BAN}_{OFFTAKE_INJECTION_EAN}_supplier_offtake"
INJECTION_SLOT_UNIQUE_ID = f"{BAN}_{OFFTAKE_INJECTION_EAN}_supplier_injection"
NETWORK_OFFTAKE_SLOT_UNIQUE_ID = f"{BAN}_{OFFTAKE_INJECTION_EAN}_network_offtake"
NETWORK_INJECTION_SLOT_UNIQUE_ID = f"{BAN}_{OFFTAKE_INJECTION_EAN}_network_injection"
GAS_CONVERSION_COEFFICIENT = 11.5
_SERVICE_POINT_ENERGY_TYPES = {
    bare_ean(OFFTAKE_ONLY_EAN): "GAS",
    bare_ean(OFFTAKE_INJECTION_EAN): "ELECTRICITY",
    bare_ean(BAN_2_OFFTAKE_ONLY_EAN): "GAS",
    bare_ean(BAN_2_OFFTAKE_INJECTION_EAN): "ELECTRICITY",
}


def eans_for_ban(ban: str) -> tuple[str, str]:
    """Return the offtake-only and offtake-injection EANs for a BAN."""
    if ban == BAN_2:
        return (BAN_2_OFFTAKE_ONLY_EAN, BAN_2_OFFTAKE_INJECTION_EAN)
    return (OFFTAKE_ONLY_EAN, OFFTAKE_INJECTION_EAN)


MAIN_STREET_ADDRESS = ConsumptionAddress(
    street="Main street", house_number="1", postal_code="1000", city="Brussels"
)


def build_relations(
    *bans: str,
    inactive_bans: tuple[str, ...] = (),
    address: ConsumptionAddress | None = MAIN_STREET_ADDRESS,
) -> CustomerAccountRelations:
    """Build a customer-account-relations response with the given active and inactive BANs."""
    return CustomerAccountRelations(
        accounts=(
            AccountRelation(
                id="account-1",
                admin=True,
                customer_account=CustomerAccount(
                    customer_account_number="can-1",
                    business_agreements=tuple(
                        BusinessAgreement(
                            business_agreement_number=ban,
                            active=active,
                            consumption_address=address,
                        )
                        for ban, active in (
                            *((ban, True) for ban in bans),
                            *((ban, False) for ban in inactive_bans),
                        )
                    ),
                ),
            ),
        )
    )


def build_prices(
    ban: str = BAN,
    *,
    valid_from: date | None = date(2000, 1, 1),
    valid_to: date | None = date(2099, 12, 31),
) -> PricesResponse:
    """Build a prices response with an offtake-only EAN and a dual-direction EAN."""
    offtake_only_ean, offtake_injection_ean = eans_for_ban(ban)
    return PricesResponse(
        items=(
            EanPrices(
                ean=offtake_only_ean,
                periods=(
                    PricePeriod(
                        valid_from=valid_from,
                        valid_to=valid_to,
                        vat_tariff=6.0,
                        offtake=(
                            PriceSlot(
                                time_of_use_slot_code="TOTAL_HOURS",
                                price_value=0.123456,
                                price_value_excl_vat=0.116468,
                            ),
                        ),
                    ),
                ),
            ),
            EanPrices(
                ean=offtake_injection_ean,
                periods=(
                    PricePeriod(
                        valid_from=valid_from,
                        valid_to=valid_to,
                        vat_tariff=6.0,
                        offtake=(
                            PriceSlot(
                                time_of_use_slot_code="S_TOU1_OFFTAKE_PEAK",
                                price_value=0.18,
                                price_value_excl_vat=0.169811,
                            ),
                            PriceSlot(
                                time_of_use_slot_code="EN",
                                price_value=0.12,
                                price_value_excl_vat=0.113208,
                            ),
                            PriceSlot(
                                time_of_use_slot_code="S_TOU1_OFFTAKE_WEEKEND",
                                price_value=0.15,
                                price_value_excl_vat=0.141509,
                            ),
                        ),
                        injection=(
                            PriceSlot(
                                time_of_use_slot_code="S_TOU1_INJECTION_PEAK",
                                price_value=0.05,
                                price_value_excl_vat=0.047170,
                            ),
                        ),
                    ),
                ),
            ),
        )
    )


def build_bare_prices(
    ban: str = BAN,
    *,
    valid_from: date | None = date(2000, 1, 1),
    valid_to: date | None = date(2099, 12, 31),
) -> PricesResponse:
    """Build a prices response with bare EANs to exercise EAN format normalization."""
    response = build_prices(ban, valid_from=valid_from, valid_to=valid_to)
    return PricesResponse(
        items=tuple(
            EanPrices(ean=bare_ean(item.ean), periods=item.periods)
            for item in response.items
        ),
        skipped_entries=response.skipped_entries,
    )


def build_service_point(
    ean: str, *, gas_conversion_coefficient: float | None = GAS_CONVERSION_COEFFICIENT
) -> ServicePoint:
    """Build a service point response for a queried (possibly suffixed) EAN."""
    bare = bare_ean(ean)
    energy_type = _SERVICE_POINT_ENERGY_TYPES[bare]
    return ServicePoint(
        ean_energy_types={bare: energy_type},
        market_details=ServicePointMarketDetails(
            installation=ServicePointInstallation(
                gas_conversion_coefficient=gas_conversion_coefficient
                if energy_type == "GAS"
                else None
            )
        ),
    )


def build_service_points(
    ban: str = BAN,
    *eans: str,
    divisions: Mapping[str, str | None] | None = None,
) -> MeteringServicePointsResponse:
    """Build a service points response with the given EANs.

    Divisions default to _SERVICE_POINT_ENERGY_TYPES. Pass divisions to
    override the division of a bare EAN, or None to leave it unknown.
    """
    if not eans:
        eans = eans_for_ban(ban)
    known_divisions = {**_SERVICE_POINT_ENERGY_TYPES, **(divisions or {})}
    return MeteringServicePointsResponse(
        items=tuple(
            MeteringServicePoint(
                ean=bare_ean(ean),
                ean_with_suffix=ean,
                division=known_divisions.get(bare_ean(ean)),
            )
            for ean in eans
        )
    )


def build_contracts(*, dynamic: bool = False) -> EnergyContractsResponse:
    """Build an energy-contracts response with one active electricity contract."""
    return EnergyContractsResponse(
        items=(
            EnergyContract(
                business_agreement_number=BAN,
                service_point_number=bare_ean(OFFTAKE_INJECTION_EAN),
                division="ELECTRICITY",
                status="ACTIVE",
                product_configuration=ProductConfiguration(
                    energy_product="DYNAMIC" if dynamic else "FIXED"
                ),
            ),
        )
    )


def build_tou_direction_schedule(
    weekday: tuple[TouSlot, ...],
    weekend: tuple[TouSlot, ...] | None = None,
) -> TouDirectionSchedule:
    """Build a direction schedule with one slot list for weekdays and one for weekends."""
    if weekend is None:
        weekend = weekday
    return TouDirectionSchedule(
        monday=weekday,
        tuesday=weekday,
        wednesday=weekday,
        thursday=weekday,
        friday=weekday,
        saturday=weekend,
        sunday=weekend,
    )


def build_bi_horaire_tou_schedule(
    *, peak_code: str = "peak", offpeak_code: str = "offpeak"
) -> TouDirectionSchedule:
    """Build a bi-horaire schedule: peak 07:00-22:00 on weekdays, off-peak otherwise."""
    return build_tou_direction_schedule(
        weekday=(
            TouSlot(start_time="07:00", end_time="22:00", slot_code=peak_code),
            TouSlot(start_time="22:00", end_time="07:00", slot_code=offpeak_code),
        ),
        weekend=(
            TouSlot(start_time="00:00", end_time="00:00", slot_code=offpeak_code),
        ),
    )


def build_single_rate_tou_schedule(
    slot_code: str = "total_hours",
) -> TouDirectionSchedule:
    """Build a single-rate schedule covering every day with one slot code."""
    return build_tou_direction_schedule(
        weekday=(TouSlot(start_time="00:00", end_time="00:00", slot_code=slot_code),),
    )


def build_tou_schedules(
    ban: str = BAN,
    *,
    supplier: TouSchedule | None = None,
    network: TouSchedule | None = None,
) -> TouSchedulesResponse:
    """Build a ToU schedules response with the given schedules on the electricity EAN."""
    if supplier is None and network is None:
        supplier = TouSchedule(
            active_configuration_id="supplier-config-1",
            offtake=build_bi_horaire_tou_schedule(),
            injection=build_bi_horaire_tou_schedule(),
        )
    _, offtake_injection_ean = eans_for_ban(ban)
    return TouSchedulesResponse(
        items=(
            TouScheduleItem(
                ean_with_suffix=offtake_injection_ean,
                grid_meter_schedules=(
                    TouGridMeterSchedule(
                        grid_meter_number="meter-1",
                        supplier=supplier,
                        dgo_tgo=network,
                    ),
                ),
            ),
        )
    )


def build_source_tou_schedules(
    source: EngieBeTouSource,
    *eans: str,
    offtake: TouDirectionSchedule | None = None,
    injection: TouDirectionSchedule | None = None,
) -> TouSchedulesResponse:
    """Build a ToU schedules response for one source on the given EANs.

    When neither offtake nor injection is given, both default to bi-horaire.
    Pass only offtake for an offtake-only schedule.
    """
    if not eans:
        eans = (OFFTAKE_INJECTION_EAN,)
    if offtake is None and injection is None:
        offtake = build_bi_horaire_tou_schedule()
        injection = build_bi_horaire_tou_schedule()
    schedule = TouSchedule(
        active_configuration_id=(
            "supplier-config-1"
            if source is EngieBeTouSource.SUPPLIER
            else "dgo-config-1"
        ),
        offtake=offtake,
        injection=injection,
    )
    return TouSchedulesResponse(
        items=tuple(
            TouScheduleItem(
                ean_with_suffix=ean,
                grid_meter_schedules=(
                    TouGridMeterSchedule(
                        grid_meter_number=f"meter-{ean}",
                        supplier=(
                            schedule if source is EngieBeTouSource.SUPPLIER else None
                        ),
                        dgo_tgo=(
                            schedule if source is EngieBeTouSource.NETWORK else None
                        ),
                    ),
                ),
            )
            for ean in eans
        )
    )


def _api_timestamp(moment: datetime) -> datetime:
    """Return a timestamp carrying the fixed Brussels offset the API would send."""
    wall = BRUSSELS_TIME_ZONE.fromutc(moment.replace(tzinfo=BRUSSELS_TIME_ZONE))
    return wall.replace(tzinfo=timezone(wall.utcoffset()))


def build_epex_payload(
    start: datetime,
    end: datetime,
    granularity: EpexGranularity = EpexGranularity.HOURLY,
) -> EpexPayload:
    """Build an EPEX payload of Brussels-offset slots covering the window with rising values."""
    step = timedelta(minutes=granularity.minutes)
    slots: list[EpexSlot] = []
    moment = start.astimezone(UTC)
    end_utc = end.astimezone(UTC)
    while moment < end_utc:
        local = moment.astimezone(BRUSSELS_TIME_ZONE)
        slots.append(
            EpexSlot(
                start=_api_timestamp(moment),
                end=_api_timestamp(moment + step),
                value_eur_per_kwh=round((local.hour + 1 + local.minute / 60) / 100, 6),
            )
        )
        moment = moment + step
    return EpexPayload(slots=tuple(slots), slot_duration=step)


def build_happy_hours_flag(*, enrolled: bool = False) -> FeatureFlag:
    """Build a Happy Hours feature flag response."""
    return FeatureFlag(
        value=enrolled,
        reason="HAPPY_HOUR_ACTIVE" if enrolled else "HAPPY_HOUR_NOT_ACTIVE",
    )


def build_happy_hour_event(*windows: tuple[datetime, datetime]) -> HappyHourEvent:
    """Build a Happy Hours event response with the given start and end pairs."""
    return HappyHourEvent(
        windows=tuple(HappyHourWindow(start=start, end=end) for start, end in windows)
    )


def build_solar_forecasts(
    *,
    level: str = "low_surplus",
    values: tuple[float | None, ...] = (0.2, 0.5, 1.25, 0.75),
    start: datetime = datetime(2026, 10, 3, 13, 0, tzinfo=BRUSSELS_TIME_ZONE),
) -> SolarSurplusForecasts:
    """Build a forecast of one day with an hourly slot for each value."""
    return SolarSurplusForecasts(
        forecasts=(
            SolarSurplusDay(
                forecast_date=start.date(),
                level=level,
                details=tuple(
                    SolarSurplusSlot(
                        start_time=start + timedelta(hours=hour),
                        value=value,
                        level=level,
                    )
                    for hour, value in enumerate(values)
                ),
            ),
        )
    )


def build_peak(start: datetime, *, power_kw: float = 4.2) -> Peak:
    """Build a 15-minute capacity tariff peak starting at the given moment."""
    return Peak(
        peak_kw=power_kw,
        peak_kwh=1.05,
        start=start,
        end=start + timedelta(minutes=15),
    )


def build_monthly_peaks(
    year: int,
    month: int,
    *,
    peak: Peak | None = None,
    daily_peaks: tuple[Peak, ...] = (),
) -> MonthlyPeaks:
    """Build a monthly peaks response for the given month."""
    return MonthlyPeaks(
        year=year,
        month=month,
        peak_of_the_month=peak,
        daily_peaks=daily_peaks,
    )


def build_monthly_peaks_for_request(ban: str, year: int, month: int) -> MonthlyPeaks:
    """Build a peaks response with one peak on the 15th of the requested month."""
    start = datetime(year, month, 15, 18, 0, tzinfo=BRUSSELS_TIME_ZONE)
    peak = build_peak(start)
    return build_monthly_peaks(year, month, peak=peak, daily_peaks=(peak,))


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a mock config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=EMAIL,
        unique_id=SUBJECT,
        data={
            CONF_EMAIL: EMAIL,
            CONF_MFA_METHOD: "sms",
            CONF_ACCESS_TOKEN: "access-token",
            CONF_REFRESH_TOKEN: "refresh-token",
        },
    )


@pytest.fixture
def mock_engie_client(mock_auth_flow: MagicMock) -> Generator[MagicMock]:
    """Mock the EngieBeClient class constructed by the integration and config flow."""
    with (
        patch(
            "homeassistant.components.engie_be.EngieBeClient", autospec=True
        ) as mock_client_class,
        patch(
            "homeassistant.components.engie_be.config_flow.EngieBeClient",
            new=mock_client_class,
        ),
    ):
        client = mock_client_class.return_value
        client.async_get_customer_account_relations.return_value = build_relations(BAN)
        client.async_get_prices.return_value = build_prices()
        client.async_get_service_point.side_effect = build_service_point
        client.async_get_service_points.side_effect = build_service_points
        client.async_get_energy_contracts.return_value = build_contracts()
        client.async_get_tou_schedules.return_value = build_tou_schedules()
        client.async_get_epex_prices.side_effect = build_epex_payload
        client.async_get_monthly_peaks.side_effect = build_monthly_peaks_for_request
        client.async_get_feature_flag.return_value = build_happy_hours_flag()
        client.async_get_happy_hour_event.return_value = build_happy_hour_event()
        client.async_get_solar_surplus_forecasts.return_value = SolarSurplusForecasts()
        client.async_start_authentication.return_value = mock_auth_flow
        yield mock_client_class


@pytest.fixture
def mock_auth_flow() -> MagicMock:
    """Return a mock in-progress authentication flow."""
    auth_flow = MagicMock(spec=AuthFlow)
    auth_flow.async_submit_mfa = AsyncMock(
        return_value=("new-access-token", "new-refresh-token")
    )
    return auth_flow


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.engie_be.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def frozen_afternoon(freezer: FrozenDateTimeFactory) -> None:
    """Freeze time on a Brussels Saturday afternoon."""
    freezer.move_to(datetime(2026, 10, 3, 14, 0, tzinfo=BRUSSELS_TIME_ZONE))


def without_capacity_tariff(
    entries: Iterable[er.RegistryEntry],
) -> list[er.RegistryEntry]:
    """Return the given registry entries excluding the capacity tariff peak sensors."""
    return [entry for entry in entries if "_capacity_tariff_" not in entry.unique_id]


def price_sensors(
    entries: Iterable[er.RegistryEntry],
) -> list[er.RegistryEntry]:
    """Return the given registry entries excluding the capacity tariff and slot sensors."""
    return [
        entry
        for entry in entries
        if "_capacity_tariff_" not in entry.unique_id
        and not entry.unique_id.endswith(
            (
                "_supplier_offtake",
                "_supplier_injection",
                "_network_offtake",
                "_network_injection",
            )
        )
    ]


async def setup_entry(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> None:
    """Set up a loaded ENGIE Belgium entry."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()


async def advance_time(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, delta: timedelta
) -> None:
    """Move the clock forward and let the scheduled refreshes finish."""
    freezer.tick(delta)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


@dataclass
class BlockedContracts:
    """Energy contracts side effect that waits until it is released."""

    dynamic: bool = False
    started: asyncio.Event = field(default_factory=asyncio.Event)
    release: asyncio.Event = field(default_factory=asyncio.Event)

    async def lookup(self, _ban: str) -> EnergyContractsResponse:
        """Report the lookup started and answer once released."""
        self.started.set()
        await self.release.wait()
        return build_contracts(dynamic=self.dynamic)


def contracts_failing_for(
    failing_ban: str, *, dynamic: bool = False
) -> Callable[[str], EnergyContractsResponse]:
    """Return a contracts side effect that fails for one household only."""

    def _contracts(ban: str) -> EnergyContractsResponse:
        if ban == failing_ban:
            raise EngieBeCommunicationError("boom")
        return build_contracts(dynamic=dynamic)

    return _contracts


def make_mocks_ban_aware(client: MagicMock) -> None:
    """Make price, service point and ToU mocks return BAN-specific data.

    Call this in tests that set up multiple BANs. Child device identifiers are
    globally unique by EAN, so each BAN needs its own EANs. Tests can still
    override individual mocks afterwards by setting side_effect again.
    """
    client.async_get_prices.side_effect = build_prices
    client.async_get_service_points.side_effect = build_service_points
    client.async_get_tou_schedules.side_effect = build_tou_schedules


def get_state(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    platform: Platform,
    unique_id: str,
) -> State:
    """Return the state of an ENGIE Belgium entity and assert it exists."""
    state = hass.states.get(get_entity_id(entity_registry, platform, unique_id))
    assert state is not None
    return state


def get_entity_id(
    entity_registry: er.EntityRegistry, platform: Platform, unique_id: str
) -> str:
    """Return the entity ID of an ENGIE Belgium entity and assert it exists."""
    entity_id = entity_registry.async_get_entity_id(platform, DOMAIN, unique_id)
    assert entity_id is not None
    return entity_id


async def setup_dynamic_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
) -> None:
    """Set up an entry whose household has a dynamic electricity tariff."""
    mock_engie_client.return_value.async_get_energy_contracts.return_value = (
        build_contracts(dynamic=True)
    )
    await setup_entry(hass, mock_config_entry)
