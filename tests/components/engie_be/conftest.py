"""Common fixtures for the ENGIE Belgium tests."""

import asyncio
from collections.abc import Callable, Generator, Iterable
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
    FeatureFlagKey,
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
EPEX_CURRENT_HOUR_UNIQUE_ID = f"{BAN}_epex_current_hour"
EPEX_TOMORROW_AVAILABLE_UNIQUE_ID = f"{BAN}_epex_tomorrow_available"
OFFTAKE_TOTAL_HOURS_UNIQUE_ID = f"{BAN}_{OFFTAKE_ONLY_EAN}_offtake_TOTAL_HOURS"
EPEX_LOW_TODAY_HOUR_UNIQUE_ID = f"{BAN}_epex_low_today_hour"
OFFTAKE_INJECTION_EAN = "541448820000000002_ID1"
OFFTAKE_SLOT_UNIQUE_ID = f"{BAN}_{OFFTAKE_INJECTION_EAN}_supplier_offtake"
INJECTION_SLOT_UNIQUE_ID = f"{BAN}_{OFFTAKE_INJECTION_EAN}_supplier_injection"
SOLAR_EAN = "541448820000000003_ID1"
SOLAR_EAN_2 = "541448820000000004_ID1"
SOLAR_FORECAST_UNIQUE_ID = f"{BAN}_{SOLAR_EAN}_solar_surplus_forecast"
SOLAR_CURRENT_UNIQUE_ID = f"{BAN}_{SOLAR_EAN}_solar_surplus_current"
SOLAR_NEXT_HOUR_UNIQUE_ID = f"{BAN}_{SOLAR_EAN}_solar_surplus_next_hour"
SOLAR_TODAY_TOTAL_UNIQUE_ID = f"{BAN}_{SOLAR_EAN}_solar_surplus_today_total"
SOLAR_TODAY_PEAK_UNIQUE_ID = f"{BAN}_{SOLAR_EAN}_solar_surplus_today_peak"
GAS_CONVERSION_COEFFICIENT = 11.5
_SERVICE_POINT_ENERGY_TYPES = {
    bare_ean(OFFTAKE_ONLY_EAN): "GAS",
    bare_ean(OFFTAKE_INJECTION_EAN): "ELECTRICITY",
}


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
    *,
    valid_from: date | None = date(2000, 1, 1),
    valid_to: date | None = date(2099, 12, 31),
) -> PricesResponse:
    """Build a prices response with an offtake-only EAN and a dual-direction EAN."""
    return PricesResponse(
        items=(
            EanPrices(
                ean=OFFTAKE_ONLY_EAN,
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
                ean=OFFTAKE_INJECTION_EAN,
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


def build_tou_schedules(*, supplier: TouSchedule | None = None) -> TouSchedulesResponse:
    """Build a ToU schedules response with the given supplier schedule on the electricity EAN."""
    if supplier is None:
        supplier = TouSchedule(
            active_configuration_id="supplier-config-1",
            offtake=build_bi_horaire_tou_schedule(),
            injection=build_bi_horaire_tou_schedule(),
        )
    return TouSchedulesResponse(
        items=(
            TouScheduleItem(
                ean_with_suffix=OFFTAKE_INJECTION_EAN,
                grid_meter_schedules=(
                    TouGridMeterSchedule(
                        grid_meter_number="meter-1",
                        supplier=supplier,
                    ),
                ),
            ),
        )
    )


def build_offtake_tou_schedules(
    *eans: str, offtake: TouDirectionSchedule | None = None
) -> TouSchedulesResponse:
    """Build a ToU schedules response with the given supplier offtake schedule on each EAN, bi-horaire by default."""
    if offtake is None:
        offtake = build_bi_horaire_tou_schedule()
    return TouSchedulesResponse(
        items=tuple(
            TouScheduleItem(
                ean_with_suffix=ean,
                grid_meter_schedules=(
                    TouGridMeterSchedule(
                        grid_meter_number=f"meter-{ean}",
                        supplier=TouSchedule(
                            active_configuration_id="supplier-config-1",
                            offtake=offtake,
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


def build_solar_surplus_slot(
    start: datetime, value: float | None, level: str | None
) -> SolarSurplusSlot:
    """Build a solar surplus slot starting at the given moment."""
    return SolarSurplusSlot(start_time=start, value=value, level=level)


def build_solar_surplus_day(
    forecast_date: date | None,
    level: str | None,
    slots: tuple[SolarSurplusSlot, ...],
) -> SolarSurplusDay:
    """Build a solar surplus forecast day."""
    return SolarSurplusDay(forecast_date=forecast_date, level=level, details=slots)


def build_solar_surplus_forecasts(*days: SolarSurplusDay) -> SolarSurplusForecasts:
    """Build a solar surplus forecasts response from the given days."""
    return SolarSurplusForecasts(forecasts=tuple(days))


def build_metering_service_points(
    *eans: str, division: str = "ELECTRICITY"
) -> MeteringServicePointsResponse:
    """Build a metering service points response with the given EANs."""
    return MeteringServicePointsResponse(
        items=tuple(
            MeteringServicePoint(
                ean=bare_ean(ean), ean_with_suffix=ean, division=division
            )
            for ean in eans
        )
    )


def build_solar_forecasts_for_ean(
    mapping: dict[str, SolarSurplusForecasts | Exception],
) -> Callable[[str, str], SolarSurplusForecasts]:
    """Return an async_get_solar_surplus_forecasts side effect that resolves per EAN."""

    def _side_effect(ban: str, delivery_point_id: str) -> SolarSurplusForecasts:
        result = mapping[delivery_point_id]
        if isinstance(result, Exception):
            raise result
        return result

    return _side_effect


def build_solar_day_slots(
    day: date, *, level: str = "low_surplus", base_value: float = 0.0
) -> tuple[SolarSurplusSlot, ...]:
    """Build 24 hourly slots covering the given Brussels day."""
    return tuple(
        SolarSurplusSlot(
            start_time=datetime(
                day.year, day.month, day.day, hour, tzinfo=BRUSSELS_TIME_ZONE
            ),
            value=round(base_value + hour * 0.1, 3),
            level=level,
        )
        for hour in range(24)
    )


def setup_feature_flag_mock(
    client: MagicMock, *, solar_surplus: bool = False, happy_hours: bool = False
) -> dict[FeatureFlagKey, bool]:
    """Dispatch feature flag lookups per key and return the mutable flag values."""
    values = {
        FeatureFlagKey.SOLAR_SURPLUS_SHOWN_DASHBOARD: solar_surplus,
        FeatureFlagKey.HAPPY_HOURS_SERVICE_ENABLED: happy_hours,
    }

    def _get_feature_flag(ban: str, key: FeatureFlagKey) -> FeatureFlag:
        return FeatureFlag(value=values.get(key, False))

    client.async_get_feature_flag.side_effect = _get_feature_flag
    return values


def setup_solar_mocks(
    client: MagicMock,
    *,
    flag_on: bool = True,
    forecasts_by_ean: dict[str, SolarSurplusForecasts | Exception] | None = None,
    eans: tuple[str, ...] = (SOLAR_EAN,),
) -> dict[FeatureFlagKey, bool]:
    """Configure the client mocks for solar surplus and return the mutable flag values."""
    flags = setup_feature_flag_mock(client, solar_surplus=flag_on)
    client.async_get_service_points.return_value = build_metering_service_points(*eans)
    if forecasts_by_ean is None:
        today = date(2026, 10, 3)
        forecasts_by_ean = {
            ean: build_solar_surplus_forecasts(
                build_solar_surplus_day(
                    today, "low_surplus", build_solar_day_slots(today)
                )
            )
            for ean in eans
        }
    client.async_get_solar_surplus_forecasts.side_effect = (
        build_solar_forecasts_for_ean(forecasts_by_ean)
    )
    return flags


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
        client.async_get_energy_contracts.return_value = build_contracts()
        client.async_get_tou_schedules.return_value = build_tou_schedules()
        client.async_get_epex_prices.side_effect = build_epex_payload
        client.async_get_monthly_peaks.side_effect = build_monthly_peaks_for_request
        setup_feature_flag_mock(client)
        client.async_get_service_points.return_value = build_metering_service_points()
        client.async_get_solar_surplus_forecasts.return_value = (
            build_solar_surplus_forecasts()
        )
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
        and not entry.unique_id.endswith(("_supplier_offtake", "_supplier_injection"))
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
