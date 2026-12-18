"""Test the ENGIE Belgium sensor platform."""

from collections.abc import Callable, Mapping
import dataclasses
from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock, patch

from aioengiebelgium import (
    ConsumptionAddress,
    CustomerAccountRelations,
    EanPrices,
    EngieBeCommunicationError,
    EngieBeError,
    EpexGranularity,
    EpexPayload,
    PricePeriod,
    PriceSlot,
    PricesResponse,
    ServicePoint,
    TouDirectionSchedule,
    TouSchedule,
    TouSchedulesResponse,
    TouSlot,
    bare_ean,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.engie_be.const import (
    BRUSSELS_TIME_ZONE,
    CONTRACTS_RETRY_INTERVAL,
    DOMAIN,
    EPEX_SCAN_INTERVAL,
    PRICES_SCAN_INTERVAL,
    TOU_SCAN_INTERVAL,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import (
    BAN,
    BAN_2,
    EPEX_CURRENT_HOUR_UNIQUE_ID,
    EPEX_LOW_TODAY_HOUR_UNIQUE_ID,
    EPEX_TOMORROW_AVAILABLE_UNIQUE_ID,
    GAS_CONVERSION_COEFFICIENT,
    INJECTION_SLOT_UNIQUE_ID,
    NETWORK_INJECTION_SLOT_UNIQUE_ID,
    NETWORK_OFFTAKE_SLOT_UNIQUE_ID,
    OFFTAKE_INJECTION_EAN,
    OFFTAKE_ONLY_EAN,
    OFFTAKE_SLOT_UNIQUE_ID,
    OFFTAKE_TOTAL_HOURS_UNIQUE_ID,
    SECOND_ELECTRICITY_EAN,
    SECOND_NETWORK_OFFTAKE_SLOT_UNIQUE_ID,
    advance_time,
    build_bi_horaire_tou_schedule,
    build_contracts,
    build_epex_payload,
    build_offtake_tou_schedules,
    build_prices,
    build_relations,
    build_service_point,
    build_single_rate_tou_schedule,
    build_tou_direction_schedule,
    build_tou_schedules,
    build_two_source_tou_schedules,
    get_entity_id,
    get_state,
    price_sensors,
    setup_dynamic_entry,
    setup_entry,
    without_capacity_tariff,
)

GAS_PER_M3_UNIQUE_ID = f"{BAN}_{OFFTAKE_ONLY_EAN}_offtake_TOTAL_HOURS_per_m3"


def _prices_by_ban(
    mapping: Mapping[str, PricesResponse | EngieBeError],
) -> Callable[[str], PricesResponse]:
    """Return an async_get_prices side_effect that resolves independently per BAN."""

    def _side_effect(ban: str) -> PricesResponse:
        result = mapping[ban]
        if isinstance(result, EngieBeError):
            raise result
        return result

    return _side_effect


def build_epex_payload_with_gap(
    start: datetime,
    end: datetime,
    granularity: EpexGranularity = EpexGranularity.HOURLY,
) -> EpexPayload:
    """Build a payload and drop the hourly slot covering the frozen afternoon."""
    payload = build_epex_payload(start, end, granularity)
    if granularity is not EpexGranularity.HOURLY:
        return payload
    gap_start = datetime(2026, 10, 3, 12, 0, tzinfo=UTC)
    return EpexPayload(
        slots=tuple(slot for slot in payload.slots if slot.start != gap_start),
        slot_duration=payload.slot_duration,
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "frozen_afternoon")
async def test_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the sensors and devices of a dynamic-tariff household with an offtake-only and a dual-direction EAN."""
    with patch("homeassistant.components.engie_be._PLATFORMS", [Platform.SENSOR]):
        await setup_dynamic_entry(hass, mock_config_entry, mock_engie_client)

    device_entries = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    for device_entry in sorted(device_entries, key=lambda entry: entry.id):
        assert device_entry == snapshot(name=f"{device_entry.name}-device")

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("mock_engie_client")
async def test_excl_vat_disabled_by_default(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test excl. VAT price sensors start disabled and incl. VAT ones start enabled."""
    await setup_entry(hass, mock_config_entry)

    entity_entries = without_capacity_tariff(
        er.async_entries_for_config_entry(entity_registry, mock_config_entry.entry_id)
    )
    excl_vat_entries = [
        entry for entry in entity_entries if entry.unique_id.endswith("_excl_vat")
    ]
    incl_vat_entries = [
        entry for entry in entity_entries if not entry.unique_id.endswith("_excl_vat")
    ]

    assert excl_vat_entries
    assert incl_vat_entries
    assert all(
        entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        for entry in excl_vat_entries
    )
    assert all(entry.disabled_by is None for entry in incl_vat_entries)


def _single_period_prices(
    ean: str,
    *,
    slot_code: str = "TOTAL_HOURS",
    price_value: float | None = 0.2,
    price_value_excl_vat: float | None = 0.19,
) -> EanPrices:
    """Build a single-period, offtake-only EanPrices for the given EAN."""
    return EanPrices(
        ean=ean,
        periods=(
            PricePeriod(
                valid_from=date(2000, 1, 1),
                valid_to=date(2099, 12, 31),
                vat_tariff=6.0,
                offtake=(
                    PriceSlot(
                        time_of_use_slot_code=slot_code,
                        price_value=price_value,
                        price_value_excl_vat=price_value_excl_vat,
                    ),
                ),
            ),
        ),
    )


async def test_duplicate_type_suffix(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entities get a distinct last-4 EAN suffix for two same-type household EANs."""
    eans = (OFFTAKE_INJECTION_EAN, SECOND_ELECTRICITY_EAN)
    mock_engie_client.return_value.async_get_prices.return_value = PricesResponse(
        items=tuple(_single_period_prices(ean) for ean in eans)
    )
    mock_engie_client.return_value.async_get_service_point.side_effect = lambda ean: (
        ServicePoint(ean_energy_types={bare_ean(ean): "ELECTRICITY"})
    )
    await setup_entry(hass, mock_config_entry)

    names: dict[str, str] = {}
    for ean in eans:
        state = get_state(
            hass, entity_registry, Platform.SENSOR, f"{BAN}_{ean}_offtake_TOTAL_HOURS"
        )
        names[ean] = state.name

    for ean in eans:
        assert names[ean].endswith(f"({bare_ean(ean)[-4:]})")


async def test_type_fallback_when_service_point_lookup_fails(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a failed service-point lookup falls back to the untyped entity name."""
    mock_engie_client.return_value.async_get_service_point.side_effect = [
        EngieBeCommunicationError("boom"),
        ServicePoint(ean_energy_types={bare_ean(OFFTAKE_INJECTION_EAN): "ELECTRICITY"}),
    ]
    await setup_entry(hass, mock_config_entry)

    state = get_state(
        hass, entity_registry, Platform.SENSOR, OFFTAKE_TOTAL_HOURS_UNIQUE_ID
    )
    assert state.name.endswith("Offtake price")


@pytest.mark.parametrize(
    "relations",
    [
        pytest.param(build_relations(BAN, address=None), id="no-address"),
        pytest.param(
            build_relations(
                BAN,
                address=ConsumptionAddress(
                    street="", house_number="", postal_code="", city=""
                ),
            ),
            id="empty-address",
        ),
    ],
)
async def test_device_name_falls_back_to_masked_ban(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    relations: CustomerAccountRelations,
) -> None:
    """Test the device name falls back to the masked BAN without a usable consumption address."""
    mock_engie_client.return_value.async_get_customer_account_relations.return_value = (
        relations
    )
    await setup_entry(hass, mock_config_entry)

    household_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, BAN), mock_config_entry.entry_id
    )
    assert household_device is not None
    assert household_device.name == "Business agreement …0001"


@pytest.mark.parametrize(
    ("valid_from", "valid_to"),
    [
        pytest.param(date(2026, 8, 1), date(2026, 9, 1), id="inside-window"),
        pytest.param(date(2026, 8, 13), date(2026, 9, 1), id="first-day-inclusive"),
    ],
)
async def test_period_window_creates_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    valid_from: date | None,
    valid_to: date | None,
) -> None:
    """Test sensors are created with a numeric state for a period covering today."""
    freezer.move_to("2026-08-13T12:00:00+02:00")
    mock_engie_client.return_value.async_get_prices.return_value = build_prices(
        valid_from=valid_from, valid_to=valid_to
    )
    await setup_entry(hass, mock_config_entry)

    entity_entries = price_sensors(
        er.async_entries_for_config_entry(entity_registry, mock_config_entry.entry_id)
    )
    enabled_entries = [
        entity_entry
        for entity_entry in entity_entries
        if entity_entry.disabled_by is None
    ]
    assert enabled_entries
    for entity_entry in enabled_entries:
        state = hass.states.get(entity_entry.entity_id)
        assert state is not None
        float(state.state)


async def test_period_window_uses_brussels_date(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test period selection uses the Brussels calendar date."""
    freezer.move_to("2026-08-12T22:30:00+00:00")
    mock_engie_client.return_value.async_get_prices.return_value = build_prices(
        valid_from=date(2026, 8, 13), valid_to=date(2026, 8, 14)
    )
    await setup_entry(hass, mock_config_entry)

    assert price_sensors(
        er.async_entries_for_config_entry(entity_registry, mock_config_entry.entry_id)
    )


@pytest.mark.parametrize(
    ("valid_from", "valid_to"),
    [
        pytest.param(date(2026, 8, 1), date(2026, 8, 13), id="last-day-exclusive"),
        pytest.param(date(2026, 1, 1), date(2026, 2, 1), id="expired-window"),
        pytest.param(None, date(2026, 9, 1), id="malformed-dates"),
    ],
)
async def test_period_window_skips_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    valid_from: date | None,
    valid_to: date | None,
) -> None:
    """Test no sensors are created when no period covers today, including the day valid_to names."""
    freezer.move_to("2026-08-13T12:00:00+02:00")
    mock_engie_client.return_value.async_get_prices.return_value = build_prices(
        valid_from=valid_from, valid_to=valid_to
    )
    await setup_entry(hass, mock_config_entry)

    assert (
        price_sensors(
            er.async_entries_for_config_entry(
                entity_registry, mock_config_entry.entry_id
            )
        )
        == []
    )


async def test_period_window_refresh_makes_existing_sensors_unavailable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test existing sensors become unavailable after the period expires."""
    freezer.move_to("2026-08-12T12:00:00+02:00")
    mock_engie_client.return_value.async_get_prices.return_value = build_prices(
        valid_from=date(2026, 8, 1), valid_to=date(2026, 8, 13)
    )
    await setup_entry(hass, mock_config_entry)

    entity_entries = price_sensors(
        er.async_entries_for_config_entry(entity_registry, mock_config_entry.entry_id)
    )
    enabled_entity_entries = [
        entity_entry
        for entity_entry in entity_entries
        if entity_entry.disabled_by is None
    ]
    assert enabled_entity_entries

    await advance_time(hass, freezer, timedelta(days=1, seconds=30))

    for entity_entry in enabled_entity_entries:
        assert entity_registry.async_get(entity_entry.entity_id) is not None
        state = hass.states.get(entity_entry.entity_id)
        assert state is not None
        assert state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    "degraded_prices",
    [
        pytest.param(PricesResponse(items=()), id="slots-empty"),
        pytest.param(build_prices(valid_to=date(2001, 1, 1)), id="period-expired"),
        pytest.param(
            PricesResponse(
                items=(_single_period_prices(OFFTAKE_ONLY_EAN, slot_code="OTHER_CODE"),)
            ),
            id="slot-code-absent",
        ),
        pytest.param(
            PricesResponse(items=(_single_period_prices(OFFTAKE_INJECTION_EAN),)),
            id="ean-absent",
        ),
    ],
)
async def test_available_degrades_for_missing_slot(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    degraded_prices: PricesResponse,
) -> None:
    """Test a price sensor becomes unavailable when a refresh no longer contains its slot."""
    await setup_entry(hass, mock_config_entry)
    entity_id = get_entity_id(
        entity_registry, Platform.SENSOR, OFFTAKE_TOTAL_HOURS_UNIQUE_ID
    )

    mock_engie_client.return_value.async_get_prices.return_value = degraded_prices
    await advance_time(hass, freezer, PRICES_SCAN_INTERVAL)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def test_recovering_ban_adds_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a BAN that fails on the first refresh gets its sensors once it recovers."""
    mock_engie_client.return_value.async_get_customer_account_relations.return_value = (
        build_relations(BAN, BAN_2)
    )
    mock_engie_client.return_value.async_get_prices.side_effect = [
        build_prices(),
        EngieBeCommunicationError("boom"),
    ]
    await setup_entry(hass, mock_config_entry)

    ban_2_unique_id = f"{BAN_2}_{OFFTAKE_ONLY_EAN}_offtake_TOTAL_HOURS"
    assert (
        entity_registry.async_get_entity_id(Platform.SENSOR, DOMAIN, ban_2_unique_id)
        is None
    )

    mock_engie_client.return_value.async_get_prices.side_effect = [
        build_prices(),
        build_prices(),
    ]
    await advance_time(hass, freezer, PRICES_SCAN_INTERVAL + timedelta(seconds=30))

    ban_2_entity_id = get_entity_id(entity_registry, Platform.SENSOR, ban_2_unique_id)
    entity_entry = entity_registry.async_get(ban_2_entity_id)
    assert entity_entry is not None
    ban_2_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, BAN_2), mock_config_entry.entry_id
    )
    assert ban_2_device is not None
    assert entity_entry.device_id == ban_2_device.id


async def test_period_gap_heals(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test sensors appear once today enters a price period that was a gap at setup."""
    freezer.move_to("2026-08-13T12:00:00+02:00")
    mock_engie_client.return_value.async_get_prices.return_value = build_prices(
        valid_from=date(2026, 8, 14), valid_to=date(2026, 9, 1)
    )
    await setup_entry(hass, mock_config_entry)

    assert (
        price_sensors(
            er.async_entries_for_config_entry(
                entity_registry, mock_config_entry.entry_id
            )
        )
        == []
    )

    await advance_time(hass, freezer, timedelta(days=1, seconds=30))

    assert price_sensors(
        er.async_entries_for_config_entry(entity_registry, mock_config_entry.entry_id)
    )


def _add_offtake_slot(
    prices: PricesResponse, ean: str, slot: PriceSlot
) -> PricesResponse:
    """Return a copy of prices with an extra offtake slot added to one EAN's periods."""
    return PricesResponse(
        items=tuple(
            dataclasses.replace(
                ean_prices,
                periods=tuple(
                    dataclasses.replace(period, offtake=(*period.offtake, slot))
                    for period in ean_prices.periods
                ),
            )
            if ean_prices.ean == ean
            else ean_prices
            for ean_prices in prices.items
        )
    )


async def test_new_slot_code_appears(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a new time-of-use slot code adds exactly its incl. and excl. VAT sensors."""
    await setup_entry(hass, mock_config_entry)

    count_before = len(
        er.async_entries_for_config_entry(entity_registry, mock_config_entry.entry_id)
    )

    extra_slot = PriceSlot(
        time_of_use_slot_code="S_TOU1_OFFTAKE_NIGHT",
        price_value=0.09,
        price_value_excl_vat=0.084906,
    )
    mock_engie_client.return_value.async_get_prices.return_value = _add_offtake_slot(
        build_prices(), OFFTAKE_INJECTION_EAN, extra_slot
    )
    await advance_time(hass, freezer, PRICES_SCAN_INTERVAL + timedelta(seconds=30))

    count_after = len(
        er.async_entries_for_config_entry(entity_registry, mock_config_entry.entry_id)
    )
    assert count_after == count_before + 2

    incl_vat_id = entity_registry.async_get_entity_id(
        Platform.SENSOR,
        DOMAIN,
        f"{BAN}_{OFFTAKE_INJECTION_EAN}_offtake_S_TOU1_OFFTAKE_NIGHT",
    )
    excl_vat_id = entity_registry.async_get_entity_id(
        Platform.SENSOR,
        DOMAIN,
        f"{BAN}_{OFFTAKE_INJECTION_EAN}_offtake_S_TOU1_OFFTAKE_NIGHT_excl_vat",
    )
    assert incl_vat_id is not None
    assert excl_vat_id is not None


async def test_no_duplicate_entities_on_repeated_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test refreshing with identical data does not add duplicate entities."""
    await setup_entry(hass, mock_config_entry)

    count_before = len(
        er.async_entries_for_config_entry(entity_registry, mock_config_entry.entry_id)
    )

    await advance_time(hass, freezer, PRICES_SCAN_INTERVAL + timedelta(seconds=30))

    count_after = len(
        er.async_entries_for_config_entry(entity_registry, mock_config_entry.entry_id)
    )
    assert count_after == count_before


async def test_late_service_point_failure_falls_back(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a recovering BAN whose new EAN fails its service-point lookup falls back."""
    mock_engie_client.return_value.async_get_customer_account_relations.return_value = (
        build_relations(BAN, BAN_2)
    )
    ban_2_prices = PricesResponse(
        items=(_single_period_prices(SECOND_ELECTRICITY_EAN),)
    )
    mock_engie_client.return_value.async_get_prices.side_effect = [
        build_prices(),
        EngieBeCommunicationError("boom"),
    ]
    await setup_entry(hass, mock_config_entry)

    mock_engie_client.return_value.async_get_prices.side_effect = _prices_by_ban(
        {BAN: build_prices(), BAN_2: ban_2_prices}
    )
    mock_engie_client.return_value.async_get_service_point.side_effect = (
        EngieBeCommunicationError("boom")
    )
    await advance_time(hass, freezer, PRICES_SCAN_INTERVAL + timedelta(seconds=30))

    state = get_state(
        hass,
        entity_registry,
        Platform.SENSOR,
        f"{BAN_2}_{SECOND_ELECTRICITY_EAN}_offtake_TOTAL_HOURS",
    )
    assert state.name.endswith("Offtake price")


def _prices_entity_id(entity_registry: er.EntityRegistry, ban: str) -> str:
    """Return the entity_id for a BAN's offtake-only price sensor."""
    return get_entity_id(
        entity_registry,
        Platform.SENSOR,
        f"{ban}_{OFFTAKE_ONLY_EAN}_offtake_TOTAL_HOURS",
    )


def _single_ban_prices_response(ean: str, price_value: float) -> PricesResponse:
    """Build a prices response with one offtake slot for the given EAN and price."""
    return PricesResponse(
        items=(
            _single_period_prices(
                ean, price_value=price_value, price_value_excl_vat=price_value
            ),
        )
    )


async def _setup_two_bans(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
) -> None:
    """Set up a config entry with two business agreements and initial prices."""
    mock_engie_client.return_value.async_get_customer_account_relations.return_value = (
        build_relations(BAN, BAN_2)
    )
    mock_engie_client.return_value.async_get_prices.side_effect = _prices_by_ban(
        {
            BAN: _single_ban_prices_response(OFFTAKE_ONLY_EAN, 0.1),
            BAN_2: _single_ban_prices_response(OFFTAKE_ONLY_EAN, 0.2),
        }
    )
    await setup_entry(hass, mock_config_entry)


async def test_single_ban_transient_failure_goes_unavailable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a transient failure for one BAN makes only that BAN's sensor unavailable."""
    await _setup_two_bans(hass, mock_config_entry, mock_engie_client)

    mock_engie_client.return_value.async_get_prices.side_effect = _prices_by_ban(
        {
            BAN: _single_ban_prices_response(OFFTAKE_ONLY_EAN, 0.3),
            BAN_2: EngieBeCommunicationError("boom"),
        }
    )
    await advance_time(hass, freezer, PRICES_SCAN_INTERVAL + timedelta(seconds=30))

    state_ban = hass.states.get(_prices_entity_id(entity_registry, BAN))
    state_ban_2 = hass.states.get(_prices_entity_id(entity_registry, BAN_2))
    assert state_ban is not None
    assert state_ban_2 is not None
    assert state_ban.state == "0.3"
    assert state_ban_2.state == STATE_UNAVAILABLE


async def test_all_bans_fail(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test all BANs failing on refresh makes every sensor unavailable."""
    await _setup_two_bans(hass, mock_config_entry, mock_engie_client)

    mock_engie_client.return_value.async_get_prices.side_effect = (
        EngieBeCommunicationError("boom")
    )
    await advance_time(hass, freezer, PRICES_SCAN_INTERVAL + timedelta(seconds=30))

    state_ban = hass.states.get(_prices_entity_id(entity_registry, BAN))
    state_ban_2 = hass.states.get(_prices_entity_id(entity_registry, BAN_2))
    assert state_ban is not None
    assert state_ban_2 is not None
    assert state_ban.state == STATE_UNAVAILABLE
    assert state_ban_2.state == STATE_UNAVAILABLE
    assert not hass.config_entries.flow.async_progress()


async def test_unexpected_exception_is_not_swallowed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an unexpected non-EngieBeError exception is logged instead of being swallowed."""
    await _setup_two_bans(hass, mock_config_entry, mock_engie_client)

    mock_engie_client.return_value.async_get_prices.side_effect = ValueError("boom")
    await advance_time(hass, freezer, PRICES_SCAN_INTERVAL + timedelta(seconds=30))

    assert "Unexpected error fetching" in caplog.text


async def test_failure_and_recovery_are_logged_once(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failing BAN logs one error, stays quiet on repeat failures, then logs one recovery."""
    await _setup_two_bans(hass, mock_config_entry, mock_engie_client)
    caplog.set_level("DEBUG", logger="homeassistant.components.engie_be")

    mock_engie_client.return_value.async_get_prices.side_effect = _prices_by_ban(
        {
            BAN: EngieBeCommunicationError("boom"),
            BAN_2: _single_ban_prices_response(OFFTAKE_ONLY_EAN, 0.2),
        }
    )
    caplog.clear()
    await advance_time(hass, freezer, PRICES_SCAN_INTERVAL + timedelta(seconds=30))

    assert caplog.text.count("Error fetching") == 1
    assert "recovered" not in caplog.text
    caplog.clear()

    mock_engie_client.return_value.async_get_prices.side_effect = _prices_by_ban(
        {
            BAN: EngieBeCommunicationError("boom"),
            BAN_2: _single_ban_prices_response(OFFTAKE_ONLY_EAN, 0.3),
        }
    )
    await advance_time(hass, freezer, PRICES_SCAN_INTERVAL + timedelta(seconds=30))

    assert "Error fetching" not in caplog.text
    caplog.clear()

    mock_engie_client.return_value.async_get_prices.side_effect = _prices_by_ban(
        {
            BAN: _single_ban_prices_response(OFFTAKE_ONLY_EAN, 0.4),
            BAN_2: _single_ban_prices_response(OFFTAKE_ONLY_EAN, 0.5),
        }
    )
    await advance_time(hass, freezer, PRICES_SCAN_INTERVAL + timedelta(seconds=30))

    assert caplog.text.count("recovered") == 1

    state_ban = hass.states.get(_prices_entity_id(entity_registry, BAN))
    state_ban_2 = hass.states.get(_prices_entity_id(entity_registry, BAN_2))
    assert state_ban is not None
    assert state_ban_2 is not None
    assert state_ban.state == "0.4"
    assert state_ban_2.state == "0.5"


async def test_recovery_after_all_bans_fail(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test sensors recover with fresh values after all BANs previously failed."""
    await _setup_two_bans(hass, mock_config_entry, mock_engie_client)

    mock_engie_client.return_value.async_get_prices.side_effect = (
        EngieBeCommunicationError("boom")
    )
    await advance_time(hass, freezer, PRICES_SCAN_INTERVAL + timedelta(seconds=30))

    mock_engie_client.return_value.async_get_prices.side_effect = _prices_by_ban(
        {
            BAN: _single_ban_prices_response(OFFTAKE_ONLY_EAN, 0.4),
            BAN_2: _single_ban_prices_response(OFFTAKE_ONLY_EAN, 0.5),
        }
    )
    await advance_time(hass, freezer, PRICES_SCAN_INTERVAL + timedelta(seconds=30))

    state_ban = hass.states.get(_prices_entity_id(entity_registry, BAN))
    state_ban_2 = hass.states.get(_prices_entity_id(entity_registry, BAN_2))
    assert state_ban is not None
    assert state_ban_2 is not None
    assert state_ban.state == "0.4"
    assert state_ban_2.state == "0.5"


async def test_service_point_transient_failure_is_retried(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failed service-point fetch is retried on the next refresh cycle."""
    caplog.set_level("DEBUG", logger="homeassistant.components.engie_be")
    mock_engie_client.return_value.async_get_prices.return_value = (
        _single_ban_prices_response(OFFTAKE_ONLY_EAN, 0.1)
    )
    mock_engie_client.return_value.async_get_service_point.side_effect = [
        EngieBeCommunicationError("boom"),
        ServicePoint(ean_energy_types={bare_ean(OFFTAKE_ONLY_EAN): "GAS"}),
    ]
    await setup_entry(hass, mock_config_entry)

    assert "Fetching service point for …0001 failed" in caplog.text
    assert "…_ID1" not in caplog.text

    await advance_time(hass, freezer, PRICES_SCAN_INTERVAL + timedelta(seconds=30))

    assert mock_engie_client.return_value.async_get_service_point.call_count == 2


async def test_service_point_success_without_ean_is_cached_once(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a successful fetch omitting the EAN is cached once and not retried."""
    mock_engie_client.return_value.async_get_prices.return_value = (
        _single_ban_prices_response(OFFTAKE_ONLY_EAN, 0.1)
    )
    mock_engie_client.return_value.async_get_service_point.side_effect = lambda ean: (
        ServicePoint(ean_energy_types={})
    )
    await setup_entry(hass, mock_config_entry)

    await advance_time(hass, freezer, PRICES_SCAN_INTERVAL + timedelta(seconds=30))

    assert mock_engie_client.return_value.async_get_service_point.call_count == 1


async def test_service_point_fetched_once_per_meter(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test two suffixed EANs of one meter share a single service point fetch."""
    second_suffix_ean = f"{bare_ean(OFFTAKE_ONLY_EAN)}_ID2"
    mock_engie_client.return_value.async_get_prices.return_value = PricesResponse(
        items=(
            _single_period_prices(OFFTAKE_ONLY_EAN),
            _single_period_prices(second_suffix_ean),
        )
    )
    await setup_entry(hass, mock_config_entry)

    mock_engie_client.return_value.async_get_service_point.assert_called_once_with(
        OFFTAKE_ONLY_EAN
    )
    expected = str(round(0.2 * GAS_CONVERSION_COEFFICIENT, 6))
    first_state = hass.states.get(
        get_entity_id(entity_registry, Platform.SENSOR, GAS_PER_M3_UNIQUE_ID)
    )
    second_state = hass.states.get(
        get_entity_id(
            entity_registry,
            Platform.SENSOR,
            f"{BAN}_{second_suffix_ean}_offtake_TOTAL_HOURS_per_m3",
        )
    )
    assert first_state is not None
    assert first_state.state == expected
    assert second_state is not None
    assert second_state.state == expected


def _gas_service_point_side_effect(
    coefficient: float | None,
) -> Callable[[str], ServicePoint]:
    """Return an async_get_service_point side_effect with the given gas coefficient."""
    return lambda ean: build_service_point(ean, gas_conversion_coefficient=coefficient)


async def _setup_single_gas_ean(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    coefficient: float | None,
) -> None:
    """Set up an entry with one gas EAN and the given conversion coefficient."""
    client = mock_engie_client.return_value
    client.async_get_prices.return_value = _single_ban_prices_response(
        OFFTAKE_ONLY_EAN, 0.123456
    )
    client.async_get_service_point.side_effect = _gas_service_point_side_effect(
        coefficient
    )
    await setup_entry(hass, mock_config_entry)


def _gas_per_m3_state(hass: HomeAssistant, entity_registry: er.EntityRegistry) -> str:
    """Return the state of the gas price per m³ sensor."""
    state = get_state(hass, entity_registry, Platform.SENSOR, GAS_PER_M3_UNIQUE_ID)
    return state.state


@pytest.mark.parametrize(
    ("coefficient", "expected_state"),
    [
        pytest.param(12.0, str(0.123456 * 12.0), id="coefficient-changed"),
        pytest.param(None, STATE_UNAVAILABLE, id="coefficient-removed"),
        pytest.param(0.0, STATE_UNAVAILABLE, id="coefficient-zero"),
    ],
)
async def test_gas_conversion_coefficient_refreshes_daily(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    coefficient: float | None,
    expected_state: str,
) -> None:
    """Test the per m³ gas price follows the coefficient fetched once a day."""
    await _setup_single_gas_ean(
        hass, mock_config_entry, mock_engie_client, GAS_CONVERSION_COEFFICIENT
    )
    client = mock_engie_client.return_value
    assert _gas_per_m3_state(hass, entity_registry) == str(
        0.123456 * GAS_CONVERSION_COEFFICIENT
    )

    client.async_get_service_point.side_effect = _gas_service_point_side_effect(
        coefficient
    )
    await advance_time(hass, freezer, PRICES_SCAN_INTERVAL + timedelta(seconds=30))

    assert client.async_get_service_point.call_count == 1

    await advance_time(hass, freezer, timedelta(days=1))

    assert client.async_get_service_point.call_count == 2
    assert _gas_per_m3_state(hass, entity_registry) == expected_state


async def test_failed_daily_coefficient_refresh_is_retried(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failed daily refresh keeps the last coefficient and retries on the next poll."""
    await _setup_single_gas_ean(
        hass, mock_config_entry, mock_engie_client, GAS_CONVERSION_COEFFICIENT
    )
    client = mock_engie_client.return_value

    client.async_get_service_point.side_effect = EngieBeCommunicationError("boom")
    await advance_time(hass, freezer, timedelta(days=1))

    assert client.async_get_service_point.call_count == 2
    assert _gas_per_m3_state(hass, entity_registry) == str(
        0.123456 * GAS_CONVERSION_COEFFICIENT
    )

    client.async_get_service_point.side_effect = _gas_service_point_side_effect(12.0)
    await advance_time(hass, freezer, PRICES_SCAN_INTERVAL + timedelta(seconds=30))

    assert client.async_get_service_point.call_count == 3
    assert _gas_per_m3_state(hass, entity_registry) == str(0.123456 * 12.0)


async def test_slot_without_price_shows_unknown(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the price sensors show unknown when the slot carries no price."""
    client = mock_engie_client.return_value
    client.async_get_prices.return_value = PricesResponse(
        items=(
            _single_period_prices(
                OFFTAKE_ONLY_EAN, price_value=None, price_value_excl_vat=None
            ),
        )
    )
    client.async_get_service_point.side_effect = _gas_service_point_side_effect(
        GAS_CONVERSION_COEFFICIENT
    )
    await setup_entry(hass, mock_config_entry)

    assert (
        get_state(
            hass, entity_registry, Platform.SENSOR, OFFTAKE_TOTAL_HOURS_UNIQUE_ID
        ).state
        == STATE_UNKNOWN
    )
    assert (
        get_state(hass, entity_registry, Platform.SENSOR, GAS_PER_M3_UNIQUE_ID).state
        == STATE_UNKNOWN
    )


@pytest.mark.parametrize(
    (
        "price_value",
        "price_value_excl_vat",
        "expected_incl_state",
        "expected_excl_state",
    ),
    [
        pytest.param(0.2, None, str(0.2), STATE_UNKNOWN, id="excl-vat-missing"),
        pytest.param(None, 0.19, STATE_UNKNOWN, str(0.19), id="incl-vat-missing"),
    ],
)
async def test_sensor_reading_missing_price_shows_unknown(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    price_value: float | None,
    price_value_excl_vat: float | None,
    expected_incl_state: str,
    expected_excl_state: str,
) -> None:
    """Test a sensor shows unknown when the price it reads is missing."""
    client = mock_engie_client.return_value
    client.async_get_prices.return_value = PricesResponse(
        items=(
            _single_period_prices(
                OFFTAKE_ONLY_EAN,
                price_value=price_value,
                price_value_excl_vat=price_value_excl_vat,
            ),
        )
    )
    client.async_get_service_point.side_effect = _gas_service_point_side_effect(
        GAS_CONVERSION_COEFFICIENT
    )
    await setup_entry(hass, mock_config_entry)

    excl_vat_unique_id = f"{OFFTAKE_TOTAL_HOURS_UNIQUE_ID}_excl_vat"
    entity_registry.async_update_entity(
        get_entity_id(entity_registry, Platform.SENSOR, excl_vat_unique_id),
        disabled_by=None,
    )
    await hass.config_entries.async_reload(mock_config_entry.entry_id)

    assert (
        get_state(
            hass, entity_registry, Platform.SENSOR, OFFTAKE_TOTAL_HOURS_UNIQUE_ID
        ).state
        == expected_incl_state
    )
    assert (
        get_state(hass, entity_registry, Platform.SENSOR, excl_vat_unique_id).state
        == expected_excl_state
    )


def _service_points_failing_for(failing_ean: str) -> Callable[[str], ServicePoint]:
    """Return an async_get_service_point side_effect that fails for one EAN."""

    def _side_effect(ean: str) -> ServicePoint:
        """Raise for the failing EAN and build a service point otherwise."""
        if ean == failing_ean:
            raise EngieBeCommunicationError("boom")
        return build_service_point(ean)

    return _side_effect


async def test_failing_service_point_does_not_refetch_healthy_ones(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test only the failing service point is retried on the next poll."""
    client = mock_engie_client.return_value
    client.async_get_service_point.side_effect = _service_points_failing_for(
        OFFTAKE_INJECTION_EAN
    )
    await setup_entry(hass, mock_config_entry)

    await advance_time(hass, freezer, PRICES_SCAN_INTERVAL + timedelta(seconds=30))

    fetched = [call.args[0] for call in client.async_get_service_point.call_args_list]
    assert fetched.count(OFFTAKE_ONLY_EAN) == 1
    assert fetched.count(OFFTAKE_INJECTION_EAN) == 2


async def test_gas_coefficient_appearing_later_adds_per_m3_sensor(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a gas EAN gets its per m³ sensors once ENGIE returns a coefficient."""
    await _setup_single_gas_ean(hass, mock_config_entry, mock_engie_client, None)

    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, GAS_PER_M3_UNIQUE_ID
        )
        is None
    )

    mock_engie_client.return_value.async_get_service_point.side_effect = (
        _gas_service_point_side_effect(GAS_CONVERSION_COEFFICIENT)
    )
    await advance_time(hass, freezer, timedelta(days=1))

    assert _gas_per_m3_state(hass, entity_registry) == str(
        0.123456 * GAS_CONVERSION_COEFFICIENT
    )


@pytest.mark.usefixtures("frozen_afternoon")
async def test_epex_sensors_unknown_during_slot_gap(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the hourly current price reads unknown while its slot is missing."""
    mock_engie_client.return_value.async_get_epex_prices.side_effect = (
        build_epex_payload_with_gap
    )
    await setup_dynamic_entry(hass, mock_config_entry, mock_engie_client)

    hourly_current_state = get_state(
        hass, entity_registry, Platform.SENSOR, EPEX_CURRENT_HOUR_UNIQUE_ID
    )
    assert hourly_current_state.state == STATE_UNKNOWN

    quarter_current_state = get_state(
        hass, entity_registry, Platform.SENSOR, f"{BAN}_epex_current_quarter_hour"
    )
    assert float(quarter_current_state.state) == pytest.approx(0.15)

    next_hour_state = get_state(
        hass, entity_registry, Platform.SENSOR, f"{BAN}_epex_next_hour"
    )
    assert float(next_hour_state.state) == pytest.approx(0.16)

    hourly_low_state = get_state(
        hass, entity_registry, Platform.SENSOR, EPEX_LOW_TODAY_HOUR_UNIQUE_ID
    )
    assert hourly_low_state.state == STATE_UNKNOWN

    hourly_high_state = get_state(
        hass, entity_registry, Platform.SENSOR, f"{BAN}_epex_high_today_hour"
    )
    assert hourly_high_state.state == STATE_UNKNOWN

    quarter_low_state = get_state(
        hass, entity_registry, Platform.SENSOR, f"{BAN}_epex_low_today_quarter_hour"
    )
    assert float(quarter_low_state.state) == pytest.approx(0.01)


async def test_epex_sensors_update_on_quarter_boundaries(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test entity states refresh on quarter boundaries without an API call."""
    freezer.move_to(datetime(2026, 10, 3, 14, 7, tzinfo=BRUSSELS_TIME_ZONE))
    await setup_dynamic_entry(hass, mock_config_entry, mock_engie_client)

    quarter_entity_id = get_entity_id(
        entity_registry, Platform.SENSOR, f"{BAN}_epex_current_quarter_hour"
    )
    before_state = hass.states.get(quarter_entity_id)
    assert before_state is not None
    assert float(before_state.state) == pytest.approx(0.15)

    call_count = mock_engie_client.return_value.async_get_epex_prices.call_count
    freezer.move_to(datetime(2026, 10, 3, 14, 15, tzinfo=BRUSSELS_TIME_ZONE))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    after_state = hass.states.get(quarter_entity_id)
    assert after_state is not None
    assert float(after_state.state) == pytest.approx(0.1525)
    assert mock_engie_client.return_value.async_get_epex_prices.call_count == (
        call_count
    )


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        pytest.param(
            datetime(2026, 10, 25, 0, 30, tzinfo=UTC),
            {"epex_current_hour": 0.03, "epex_next_hour": 0.03},
            id="fall_back_repeated_hour",
        ),
        pytest.param(
            datetime(2026, 3, 29, 0, 30, tzinfo=UTC),
            {"epex_current_hour": 0.02, "epex_next_hour": 0.04},
            id="spring_forward_skipped_hour",
        ),
    ],
)
async def test_epex_sensors_on_dst_days(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    moment: datetime,
    expected: dict[str, float],
) -> None:
    """Test the EPEX sensors cover the 23 and 25 hour days."""
    freezer.move_to(moment)
    await setup_dynamic_entry(hass, mock_config_entry, mock_engie_client)

    expected |= {
        "epex_low_today_hour": 0.01,
        "epex_high_today_hour": 0.24,
        "epex_low_today_quarter_hour": 0.01,
        "epex_high_today_quarter_hour": 0.2475,
    }
    for key, value in expected.items():
        assert float(
            get_state(hass, entity_registry, Platform.SENSOR, f"{BAN}_{key}").state
        ) == pytest.approx(value)
    assert (
        get_state(
            hass,
            entity_registry,
            Platform.BINARY_SENSOR,
            EPEX_TOMORROW_AVAILABLE_UNIQUE_ID,
        ).state
        == STATE_ON
    )


@pytest.mark.usefixtures("frozen_afternoon")
async def test_epex_empty_payload_keeps_entities_unknown(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an empty payload leaves the entities unknown and is fetched again."""

    def _empty_payload(
        start: datetime,
        end: datetime,
        granularity: EpexGranularity = EpexGranularity.HOURLY,
    ) -> EpexPayload:
        """Return an EPEX payload without slots."""
        payload = build_epex_payload(start, end, granularity)
        return EpexPayload(slots=(), slot_duration=payload.slot_duration)

    client = mock_engie_client.return_value
    client.async_get_epex_prices.side_effect = _empty_payload
    await setup_dynamic_entry(hass, mock_config_entry, mock_engie_client)

    assert (
        get_state(
            hass, entity_registry, Platform.SENSOR, EPEX_CURRENT_HOUR_UNIQUE_ID
        ).state
        == STATE_UNKNOWN
    )
    assert (
        get_state(
            hass, entity_registry, Platform.SENSOR, EPEX_LOW_TODAY_HOUR_UNIQUE_ID
        ).state
        == STATE_UNKNOWN
    )
    assert (
        get_state(
            hass,
            entity_registry,
            Platform.BINARY_SENSOR,
            EPEX_TOMORROW_AVAILABLE_UNIQUE_ID,
        ).state
        == STATE_OFF
    )

    call_count = client.async_get_epex_prices.call_count
    freezer.tick(EPEX_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert client.async_get_epex_prices.call_count == call_count + 4


@pytest.mark.usefixtures("frozen_afternoon")
async def test_epex_slot_gap_heals_on_next_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a day with a missing slot is fetched again and fills the daily sensors."""
    client = mock_engie_client.return_value
    client.async_get_epex_prices.side_effect = build_epex_payload_with_gap
    await setup_dynamic_entry(hass, mock_config_entry, mock_engie_client)
    assert (
        get_state(
            hass, entity_registry, Platform.SENSOR, EPEX_LOW_TODAY_HOUR_UNIQUE_ID
        ).state
        == STATE_UNKNOWN
    )

    call_count = client.async_get_epex_prices.call_count
    client.async_get_epex_prices.side_effect = build_epex_payload
    freezer.tick(EPEX_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert client.async_get_epex_prices.call_count == call_count + 1
    assert float(
        get_state(
            hass, entity_registry, Platform.SENSOR, EPEX_CURRENT_HOUR_UNIQUE_ID
        ).state
    ) == pytest.approx(0.16)
    assert float(
        get_state(
            hass, entity_registry, Platform.SENSOR, EPEX_LOW_TODAY_HOUR_UNIQUE_ID
        ).state
    ) == pytest.approx(0.01)


@pytest.mark.usefixtures("frozen_afternoon", "mock_engie_client")
async def test_tou_slot_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test a fixed-tariff household gets offtake and injection slot sensors on the weekend."""
    await setup_entry(hass, mock_config_entry)

    for unique_id in (OFFTAKE_SLOT_UNIQUE_ID, INJECTION_SLOT_UNIQUE_ID):
        entity_id = get_entity_id(entity_registry, Platform.SENSOR, unique_id)
        assert entity_registry.async_get(entity_id) == snapshot(
            name=f"{entity_id}-entry"
        )
        assert hass.states.get(entity_id) == snapshot(name=f"{entity_id}-state")


@pytest.mark.usefixtures("frozen_afternoon")
async def test_no_tou_slot_sensors_for_dynamic_household(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a dynamic-tariff household gets no slot sensors and fetches no schedules."""
    await setup_dynamic_entry(hass, mock_config_entry, mock_engie_client)

    mock_engie_client.return_value.async_get_tou_schedules.assert_not_called()
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, OFFTAKE_SLOT_UNIQUE_ID
        )
        is None
    )


@pytest.mark.parametrize(
    "offtake_schedule",
    [
        pytest.param(build_single_rate_tou_schedule(), id="single-rate"),
        pytest.param(build_single_rate_tou_schedule("offpeak"), id="flat-offpeak"),
    ],
)
@pytest.mark.usefixtures("frozen_afternoon")
async def test_no_tou_slot_sensors_for_single_code_household(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    offtake_schedule: TouDirectionSchedule,
) -> None:
    """Test a household whose supplier schedule has one slot code gets no slot sensors."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_tou_schedules(
            supplier=TouSchedule(
                active_configuration_id="supplier-config-1",
                offtake=offtake_schedule,
            ),
        )
    )
    await setup_entry(hass, mock_config_entry)

    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, OFFTAKE_SLOT_UNIQUE_ID
        )
        is None
    )
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, INJECTION_SLOT_UNIQUE_ID
        )
        is None
    )


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        pytest.param(
            datetime(2026, 10, 5, 14, 0, tzinfo=BRUSSELS_TIME_ZONE),
            "peak",
            id="weekday-afternoon",
        ),
        pytest.param(
            datetime(2026, 10, 6, 2, 0, tzinfo=BRUSSELS_TIME_ZONE),
            "offpeak",
            id="after-midnight",
        ),
        pytest.param(
            datetime(2026, 10, 3, 14, 0, tzinfo=BRUSSELS_TIME_ZONE),
            "offpeak",
            id="weekend",
        ),
    ],
)
@pytest.mark.usefixtures("mock_engie_client")
async def test_tou_slot_state_at_frozen_time(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    moment: datetime,
    expected: str,
) -> None:
    """Test the slot state at a frozen time, including a slot that crosses midnight."""
    freezer.move_to(moment)
    await setup_entry(hass, mock_config_entry)

    offtake_id = get_entity_id(entity_registry, Platform.SENSOR, OFFTAKE_SLOT_UNIQUE_ID)
    assert hass.states.get(offtake_id).state == expected


@pytest.mark.usefixtures("frozen_afternoon")
async def test_no_tou_injection_sensor_without_injection_schedule(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a meter with only an offtake schedule gets no injection slot sensor."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_tou_schedules(
            supplier=TouSchedule(
                active_configuration_id="supplier-config-1",
                offtake=build_bi_horaire_tou_schedule(),
            ),
        )
    )
    await setup_entry(hass, mock_config_entry)

    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, OFFTAKE_SLOT_UNIQUE_ID
        )
        is not None
    )
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, INJECTION_SLOT_UNIQUE_ID
        )
        is None
    )


async def test_tou_slot_gap_reports_unknown(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the slot sensor reports unknown when no slot covers the current time."""
    freezer.move_to(datetime(2026, 10, 5, 22, 30, tzinfo=BRUSSELS_TIME_ZONE))
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_tou_schedules(
            supplier=TouSchedule(
                active_configuration_id="supplier-config-1",
                offtake=build_tou_direction_schedule(
                    weekday=(
                        TouSlot(start_time="07:00", end_time="22:00", slot_code="peak"),
                        TouSlot(
                            start_time="23:00", end_time="07:00", slot_code="offpeak"
                        ),
                    ),
                ),
            ),
        )
    )
    await setup_entry(hass, mock_config_entry)

    state = get_state(hass, entity_registry, Platform.SENSOR, OFFTAKE_SLOT_UNIQUE_ID)
    assert state.state == STATE_UNKNOWN


@pytest.mark.usefixtures("frozen_afternoon")
async def test_tou_meter_dropped_from_schedules_reports_unknown(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the slot sensor reports unknown once its meter leaves the schedules."""
    await setup_entry(hass, mock_config_entry)
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        TouSchedulesResponse(items=())
    )

    await advance_time(hass, freezer, TOU_SCAN_INTERVAL + timedelta(seconds=30))

    state = get_state(hass, entity_registry, Platform.SENSOR, OFFTAKE_SLOT_UNIQUE_ID)
    assert state.state == STATE_UNKNOWN


async def test_tou_unknown_slot_code_reports_unknown(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an unrecognized slot code reports unknown and logs one warning."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_tou_schedules(
            supplier=TouSchedule(
                active_configuration_id="supplier-config-1",
                offtake=build_bi_horaire_tou_schedule(peak_code="weekend"),
            ),
        )
    )
    freezer.move_to(datetime(2026, 10, 5, 14, 0, tzinfo=BRUSSELS_TIME_ZONE))
    await setup_entry(hass, mock_config_entry)

    state = get_state(hass, entity_registry, Platform.SENSOR, OFFTAKE_SLOT_UNIQUE_ID)
    assert state.state == STATE_UNKNOWN
    assert caplog.text.count("Unknown time-of-use slot code: weekend") == 1

    await advance_time(hass, freezer, TOU_SCAN_INTERVAL + timedelta(seconds=30))

    assert caplog.text.count("Unknown time-of-use slot code: weekend") == 1


async def test_tou_slot_boundary_wakes_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the slot state changes at the slot boundaries, without a refetch."""
    freezer.move_to(datetime(2026, 10, 5, 21, 30, tzinfo=BRUSSELS_TIME_ZONE))
    await setup_entry(hass, mock_config_entry)
    client = mock_engie_client.return_value
    offtake_id = get_entity_id(entity_registry, Platform.SENSOR, OFFTAKE_SLOT_UNIQUE_ID)
    assert hass.states.get(offtake_id).state == "peak"
    fetch_count = client.async_get_tou_schedules.call_count

    freezer.move_to(datetime(2026, 10, 5, 22, 0, tzinfo=BRUSSELS_TIME_ZONE))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(offtake_id).state == "offpeak"
    assert client.async_get_tou_schedules.call_count == fetch_count

    freezer.move_to(datetime(2026, 10, 5, 23, 30, tzinfo=BRUSSELS_TIME_ZONE))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(offtake_id).state == "offpeak"

    freezer.move_to(datetime(2026, 10, 6, 7, 0, tzinfo=BRUSSELS_TIME_ZONE))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(offtake_id).state == "peak"


def assert_suffixed_slot_sensor_names(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    *eans: str,
) -> None:
    """Assert the slot sensors of the given EANs carry their last 4 EAN digits."""
    for ean in eans:
        state = get_state(
            hass,
            entity_registry,
            Platform.SENSOR,
            f"{BAN}_{ean}_supplier_offtake",
        )
        assert state.name.endswith(f"({bare_ean(ean)[-4:]})")


async def test_tou_duplicate_ean_suffix(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test slot sensors get a distinct last-4 EAN suffix when two meters have a slot schedule."""
    eans = (OFFTAKE_INJECTION_EAN, SECOND_ELECTRICITY_EAN)
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_offtake_tou_schedules(*eans)
    )
    await setup_entry(hass, mock_config_entry)

    assert_suffixed_slot_sensor_names(hass, entity_registry, *eans)


@pytest.mark.usefixtures("frozen_afternoon")
async def test_no_tou_ean_suffix_next_to_single_rate_meter(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a lone slot sensor gets no EAN suffix when the other meter is single-rate."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        TouSchedulesResponse(
            items=(
                *build_offtake_tou_schedules(OFFTAKE_INJECTION_EAN).items,
                *build_offtake_tou_schedules(
                    SECOND_ELECTRICITY_EAN, offtake=build_single_rate_tou_schedule()
                ).items,
            )
        )
    )
    await setup_entry(hass, mock_config_entry)

    state = get_state(hass, entity_registry, Platform.SENSOR, OFFTAKE_SLOT_UNIQUE_ID)
    assert state.name.endswith("Supplier offtake slot")


@pytest.mark.usefixtures("frozen_afternoon")
async def test_second_slot_meter_reloads_with_ean_suffix(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a second slot meter appearing later renames the first slot sensor with its EAN suffix."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_offtake_tou_schedules(OFFTAKE_INJECTION_EAN)
    )
    await setup_entry(hass, mock_config_entry)
    state = get_state(hass, entity_registry, Platform.SENSOR, OFFTAKE_SLOT_UNIQUE_ID)
    assert state.name.endswith("Supplier offtake slot")

    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_offtake_tou_schedules(OFFTAKE_INJECTION_EAN, SECOND_ELECTRICITY_EAN)
    )
    await advance_time(hass, freezer, TOU_SCAN_INTERVAL + timedelta(seconds=30))

    assert mock_config_entry.state is ConfigEntryState.LOADED
    first_state = get_state(
        hass, entity_registry, Platform.SENSOR, OFFTAKE_SLOT_UNIQUE_ID
    )
    second_state = get_state(
        hass,
        entity_registry,
        Platform.SENSOR,
        f"{BAN}_{SECOND_ELECTRICITY_EAN}_supplier_offtake",
    )
    assert first_state.name.endswith(f"({bare_ean(OFFTAKE_INJECTION_EAN)[-4:]})")
    assert second_state.name.endswith(f"({bare_ean(SECOND_ELECTRICITY_EAN)[-4:]})")


@pytest.mark.usefixtures("frozen_afternoon")
async def test_second_slot_meter_reloads_once(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a second slot meter schedules one reload, even across later updates."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_offtake_tou_schedules(OFFTAKE_INJECTION_EAN)
    )
    await setup_entry(hass, mock_config_entry)
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_offtake_tou_schedules(OFFTAKE_INJECTION_EAN, SECOND_ELECTRICITY_EAN)
    )

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        await advance_time(hass, freezer, TOU_SCAN_INTERVAL + timedelta(seconds=30))
        await advance_time(hass, freezer, TOU_SCAN_INTERVAL)

    mock_reload.assert_called_once_with(mock_config_entry.entry_id)


@pytest.mark.usefixtures("frozen_afternoon")
async def test_slot_meter_seen_alone_then_together_renames_with_ean_suffix(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test meters seen alone in turn and then together still get suffixed slot sensor names."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_offtake_tou_schedules(OFFTAKE_INJECTION_EAN)
    )
    await setup_entry(hass, mock_config_entry)

    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_offtake_tou_schedules(SECOND_ELECTRICITY_EAN)
    )
    await advance_time(hass, freezer, TOU_SCAN_INTERVAL + timedelta(seconds=30))
    for ean in (OFFTAKE_INJECTION_EAN, SECOND_ELECTRICITY_EAN):
        state = get_state(
            hass,
            entity_registry,
            Platform.SENSOR,
            f"{BAN}_{ean}_supplier_offtake",
        )
        assert state.name.endswith("Supplier offtake slot")

    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_offtake_tou_schedules(OFFTAKE_INJECTION_EAN, SECOND_ELECTRICITY_EAN)
    )
    with patch.object(
        hass.config_entries,
        "async_schedule_reload",
        wraps=hass.config_entries.async_schedule_reload,
    ) as mock_reload:
        await advance_time(hass, freezer, TOU_SCAN_INTERVAL)

    mock_reload.assert_called_once_with(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert_suffixed_slot_sensor_names(
        hass, entity_registry, OFFTAKE_INJECTION_EAN, SECOND_ELECTRICITY_EAN
    )


async def test_tou_fetch_failure_makes_slot_sensors_unavailable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failing ToU fetch only takes the slot sensors unavailable."""
    await setup_entry(hass, mock_config_entry)
    entity_id = get_entity_id(entity_registry, Platform.SENSOR, OFFTAKE_SLOT_UNIQUE_ID)

    mock_engie_client.return_value.async_get_tou_schedules.side_effect = (
        EngieBeCommunicationError("boom")
    )
    await advance_time(hass, freezer, TOU_SCAN_INTERVAL + timedelta(seconds=30))

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert (
        hass.states.get(
            get_entity_id(
                entity_registry, Platform.SENSOR, OFFTAKE_TOTAL_HOURS_UNIQUE_ID
            )
        ).state
        != STATE_UNAVAILABLE
    )


@pytest.mark.usefixtures("frozen_afternoon")
async def test_tou_slot_sensors_after_tariff_retry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a pending household that resolves to fixed gets its slot sensors."""
    client = mock_engie_client.return_value
    client.async_get_energy_contracts.side_effect = EngieBeCommunicationError("boom")
    await setup_entry(hass, mock_config_entry)
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, OFFTAKE_SLOT_UNIQUE_ID
        )
        is None
    )

    client.async_get_energy_contracts.side_effect = None
    client.async_get_energy_contracts.return_value = build_contracts()
    await advance_time(hass, freezer, CONTRACTS_RETRY_INTERVAL + timedelta(seconds=30))

    state = get_state(hass, entity_registry, Platform.SENSOR, OFFTAKE_SLOT_UNIQUE_ID)
    assert state.state == "offpeak"


@pytest.mark.usefixtures("frozen_afternoon")
async def test_network_slot_sensor_without_supplier_schedule(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a meter with only a network schedule gets a network slot sensor and no supplier one."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_two_source_tou_schedules(
            network=TouSchedule(
                active_configuration_id="dgo-config-1",
                offtake=build_bi_horaire_tou_schedule(),
            ),
        )
    )
    await setup_entry(hass, mock_config_entry)

    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, OFFTAKE_SLOT_UNIQUE_ID
        )
        is None
    )
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, NETWORK_OFFTAKE_SLOT_UNIQUE_ID
        )
        is not None
    )


@pytest.mark.parametrize(
    "prices_side_effect",
    [
        pytest.param(lambda *_: PricesResponse(items=()), id="empty"),
        pytest.param(EngieBeCommunicationError("boom"), id="fetch-fails"),
    ],
)
@pytest.mark.usefixtures("frozen_afternoon")
async def test_tou_slot_sensors_independent_of_prices(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    prices_side_effect: Callable[..., PricesResponse] | Exception,
) -> None:
    """Test slot sensors appear when the price list is empty or its fetch fails."""
    mock_engie_client.return_value.async_get_prices.side_effect = prices_side_effect
    await setup_entry(hass, mock_config_entry)

    state = get_state(hass, entity_registry, Platform.SENSOR, OFFTAKE_SLOT_UNIQUE_ID)
    assert state.state == "offpeak"


@pytest.mark.usefixtures("frozen_afternoon")
async def test_network_tou_slot_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test a fixed-tariff household gets network offtake and injection slot sensors."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_two_source_tou_schedules(
            network=TouSchedule(
                active_configuration_id="dgo-config-1",
                offtake=build_bi_horaire_tou_schedule(),
                injection=build_bi_horaire_tou_schedule(),
            ),
        )
    )
    await setup_entry(hass, mock_config_entry)

    for unique_id in (
        NETWORK_OFFTAKE_SLOT_UNIQUE_ID,
        NETWORK_INJECTION_SLOT_UNIQUE_ID,
    ):
        entity_id = get_entity_id(entity_registry, Platform.SENSOR, unique_id)
        assert entity_registry.async_get(entity_id) == snapshot(
            name=f"{entity_id}-entry"
        )
        assert hass.states.get(entity_id) == snapshot(name=f"{entity_id}-state")


@pytest.mark.usefixtures("frozen_afternoon")
async def test_network_flat_schedule_creates_slot_sensor(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a flat network schedule (single code) still creates a network slot sensor."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_two_source_tou_schedules(
            network=TouSchedule(
                active_configuration_id="dgo-config-1",
                offtake=build_single_rate_tou_schedule(),
            ),
        )
    )
    await setup_entry(hass, mock_config_entry)

    state = get_state(
        hass, entity_registry, Platform.SENSOR, NETWORK_OFFTAKE_SLOT_UNIQUE_ID
    )
    assert state.state == "total_hours"
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, NETWORK_INJECTION_SLOT_UNIQUE_ID
        )
        is None
    )


@pytest.mark.usefixtures("frozen_afternoon")
async def test_supplier_and_network_slot_sensors_independent(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a flat supplier direction gets no supplier entity while a flat network direction gets a network entity."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_two_source_tou_schedules(
            supplier=TouSchedule(
                active_configuration_id="supplier-config-1",
                offtake=build_single_rate_tou_schedule(),
            ),
            network=TouSchedule(
                active_configuration_id="dgo-config-1",
                offtake=build_single_rate_tou_schedule(),
            ),
        )
    )
    await setup_entry(hass, mock_config_entry)

    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, OFFTAKE_SLOT_UNIQUE_ID
        )
        is None
    )
    state = get_state(
        hass, entity_registry, Platform.SENSOR, NETWORK_OFFTAKE_SLOT_UNIQUE_ID
    )
    assert state.state == "total_hours"


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        pytest.param(
            datetime(2026, 10, 5, 14, 0, tzinfo=BRUSSELS_TIME_ZONE),
            "peak",
            id="weekday-afternoon",
        ),
        pytest.param(
            datetime(2026, 10, 6, 2, 0, tzinfo=BRUSSELS_TIME_ZONE),
            "offpeak",
            id="after-midnight",
        ),
        pytest.param(
            datetime(2026, 10, 3, 14, 0, tzinfo=BRUSSELS_TIME_ZONE),
            "offpeak",
            id="weekend",
        ),
    ],
)
async def test_network_tou_slot_state_at_frozen_time(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    moment: datetime,
    expected: str,
) -> None:
    """Test the network slot state at a frozen time, including a slot that crosses midnight."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_two_source_tou_schedules(
            network=TouSchedule(
                active_configuration_id="dgo-config-1",
                offtake=build_bi_horaire_tou_schedule(),
            ),
        )
    )
    freezer.move_to(moment)
    await setup_entry(hass, mock_config_entry)

    entity_id = get_entity_id(
        entity_registry, Platform.SENSOR, NETWORK_OFFTAKE_SLOT_UNIQUE_ID
    )
    assert hass.states.get(entity_id).state == expected


async def test_network_tou_slot_boundary_wakes_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the network slot state changes at the slot boundaries, without a refetch."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_two_source_tou_schedules(
            network=TouSchedule(
                active_configuration_id="dgo-config-1",
                offtake=build_bi_horaire_tou_schedule(),
            ),
        )
    )
    freezer.move_to(datetime(2026, 10, 5, 21, 30, tzinfo=BRUSSELS_TIME_ZONE))
    await setup_entry(hass, mock_config_entry)
    client = mock_engie_client.return_value
    entity_id = get_entity_id(
        entity_registry, Platform.SENSOR, NETWORK_OFFTAKE_SLOT_UNIQUE_ID
    )
    assert hass.states.get(entity_id).state == "peak"
    fetch_count = client.async_get_tou_schedules.call_count

    freezer.move_to(datetime(2026, 10, 5, 22, 0, tzinfo=BRUSSELS_TIME_ZONE))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == "offpeak"
    assert client.async_get_tou_schedules.call_count == fetch_count


async def test_network_tou_unknown_slot_code_reports_unknown(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an unrecognized network slot code reports unknown and logs one warning."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_two_source_tou_schedules(
            network=TouSchedule(
                active_configuration_id="dgo-config-1",
                offtake=build_bi_horaire_tou_schedule(peak_code="weekend"),
            ),
        )
    )
    freezer.move_to(datetime(2026, 10, 5, 14, 0, tzinfo=BRUSSELS_TIME_ZONE))
    await setup_entry(hass, mock_config_entry)

    state = get_state(
        hass, entity_registry, Platform.SENSOR, NETWORK_OFFTAKE_SLOT_UNIQUE_ID
    )
    assert state.state == STATE_UNKNOWN
    assert caplog.text.count("Unknown time-of-use slot code: weekend") == 1

    await advance_time(hass, freezer, TOU_SCAN_INTERVAL + timedelta(seconds=30))

    assert caplog.text.count("Unknown time-of-use slot code: weekend") == 1


async def test_network_tou_fetch_failure_makes_slot_sensors_unavailable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failing ToU fetch takes the network slot sensors unavailable."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_two_source_tou_schedules(
            network=TouSchedule(
                active_configuration_id="dgo-config-1",
                offtake=build_bi_horaire_tou_schedule(),
            ),
        )
    )
    await setup_entry(hass, mock_config_entry)
    entity_id = get_entity_id(
        entity_registry, Platform.SENSOR, NETWORK_OFFTAKE_SLOT_UNIQUE_ID
    )

    mock_engie_client.return_value.async_get_tou_schedules.side_effect = (
        EngieBeCommunicationError("boom")
    )
    await advance_time(hass, freezer, TOU_SCAN_INTERVAL + timedelta(seconds=30))

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("frozen_afternoon")
async def test_network_tou_meter_dropped_from_schedules_reports_unknown(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the network slot sensor reports unknown once its meter leaves the schedules, then recovers when it returns."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_two_source_tou_schedules(
            network=TouSchedule(
                active_configuration_id="dgo-config-1",
                offtake=build_bi_horaire_tou_schedule(),
            ),
        )
    )
    await setup_entry(hass, mock_config_entry)
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        TouSchedulesResponse(items=())
    )

    await advance_time(hass, freezer, TOU_SCAN_INTERVAL + timedelta(seconds=30))

    state = get_state(
        hass, entity_registry, Platform.SENSOR, NETWORK_OFFTAKE_SLOT_UNIQUE_ID
    )
    assert state.state == STATE_UNKNOWN

    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_two_source_tou_schedules(
            network=TouSchedule(
                active_configuration_id="dgo-config-1",
                offtake=build_bi_horaire_tou_schedule(),
            ),
        )
    )
    await advance_time(hass, freezer, TOU_SCAN_INTERVAL + timedelta(seconds=30))

    state = get_state(
        hass, entity_registry, Platform.SENSOR, NETWORK_OFFTAKE_SLOT_UNIQUE_ID
    )
    assert state.state == "offpeak"


@pytest.mark.usefixtures("frozen_afternoon")
async def test_network_tou_duplicate_ean_suffix(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test network slot sensors get a distinct last-4 EAN suffix when two meters have a network schedule."""
    eans = (OFFTAKE_INJECTION_EAN, SECOND_ELECTRICITY_EAN)
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_two_source_tou_schedules(
            *eans, network_offtake=build_bi_horaire_tou_schedule()
        )
    )
    await setup_entry(hass, mock_config_entry)

    for ean in eans:
        state = get_state(
            hass,
            entity_registry,
            Platform.SENSOR,
            f"{BAN}_{ean}_network_offtake",
        )
        assert state.name.endswith(f"({bare_ean(ean)[-4:]})")


@pytest.mark.usefixtures("frozen_afternoon")
async def test_supplier_and_network_suffixes_tracked_independently(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test one supplier EAN plus one network EAN on different meters gains no suffixes."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        TouSchedulesResponse(
            items=(
                *build_offtake_tou_schedules(OFFTAKE_INJECTION_EAN).items,
                *build_two_source_tou_schedules(
                    SECOND_ELECTRICITY_EAN,
                    network_offtake=build_bi_horaire_tou_schedule(),
                ).items,
            )
        )
    )
    await setup_entry(hass, mock_config_entry)

    supplier_state = get_state(
        hass, entity_registry, Platform.SENSOR, OFFTAKE_SLOT_UNIQUE_ID
    )
    assert supplier_state.name.endswith("Supplier offtake slot")

    network_state = get_state(
        hass,
        entity_registry,
        Platform.SENSOR,
        SECOND_NETWORK_OFFTAKE_SLOT_UNIQUE_ID,
    )
    assert network_state.name.endswith("Network offtake slot")


@pytest.mark.usefixtures("frozen_afternoon")
async def test_second_network_meter_reloads_with_ean_suffix(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a second network meter appearing later renames the first network sensor with its EAN suffix."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_two_source_tou_schedules(
            OFFTAKE_INJECTION_EAN,
            network_offtake=build_bi_horaire_tou_schedule(),
        )
    )
    await setup_entry(hass, mock_config_entry)

    network_state = get_state(
        hass, entity_registry, Platform.SENSOR, NETWORK_OFFTAKE_SLOT_UNIQUE_ID
    )
    assert network_state.name.endswith("Network offtake slot")

    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_two_source_tou_schedules(
            OFFTAKE_INJECTION_EAN,
            SECOND_ELECTRICITY_EAN,
            network_offtake=build_bi_horaire_tou_schedule(),
        )
    )
    await advance_time(hass, freezer, TOU_SCAN_INTERVAL + timedelta(seconds=30))

    assert mock_config_entry.state is ConfigEntryState.LOADED
    first_state = get_state(
        hass, entity_registry, Platform.SENSOR, NETWORK_OFFTAKE_SLOT_UNIQUE_ID
    )
    second_state = get_state(
        hass,
        entity_registry,
        Platform.SENSOR,
        SECOND_NETWORK_OFFTAKE_SLOT_UNIQUE_ID,
    )
    assert first_state.name.endswith(f"({bare_ean(OFFTAKE_INJECTION_EAN)[-4:]})")
    assert second_state.name.endswith(f"({bare_ean(SECOND_ELECTRICITY_EAN)[-4:]})")


@pytest.mark.usefixtures("frozen_afternoon")
async def test_network_slot_meter_seen_alone_then_together_renames_with_ean_suffix(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test network meters seen alone in turn then together get suffixed names."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_two_source_tou_schedules(
            OFFTAKE_INJECTION_EAN,
            network_offtake=build_bi_horaire_tou_schedule(),
        )
    )
    await setup_entry(hass, mock_config_entry)

    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_two_source_tou_schedules(
            SECOND_ELECTRICITY_EAN,
            network_offtake=build_bi_horaire_tou_schedule(),
        )
    )
    await advance_time(hass, freezer, TOU_SCAN_INTERVAL + timedelta(seconds=30))
    for unique_id in (
        NETWORK_OFFTAKE_SLOT_UNIQUE_ID,
        SECOND_NETWORK_OFFTAKE_SLOT_UNIQUE_ID,
    ):
        state = get_state(hass, entity_registry, Platform.SENSOR, unique_id)
        assert state.name.endswith("Network offtake slot")

    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_two_source_tou_schedules(
            OFFTAKE_INJECTION_EAN,
            SECOND_ELECTRICITY_EAN,
            network_offtake=build_bi_horaire_tou_schedule(),
        )
    )
    with patch.object(
        hass.config_entries,
        "async_schedule_reload",
        wraps=hass.config_entries.async_schedule_reload,
    ) as mock_reload:
        await advance_time(hass, freezer, TOU_SCAN_INTERVAL)

    mock_reload.assert_called_once_with(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    for unique_id, ean in (
        (NETWORK_OFFTAKE_SLOT_UNIQUE_ID, OFFTAKE_INJECTION_EAN),
        (SECOND_NETWORK_OFFTAKE_SLOT_UNIQUE_ID, SECOND_ELECTRICITY_EAN),
    ):
        state = get_state(hass, entity_registry, Platform.SENSOR, unique_id)
        assert state.name.endswith(f"({bare_ean(ean)[-4:]})")


@pytest.mark.usefixtures("frozen_afternoon")
async def test_network_two_to_one_meter_suffix_retained_until_restart(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test going from two network meters to one keeps the EAN suffix until restart."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_two_source_tou_schedules(
            OFFTAKE_INJECTION_EAN,
            SECOND_ELECTRICITY_EAN,
            network_offtake=build_bi_horaire_tou_schedule(),
        )
    )
    await setup_entry(hass, mock_config_entry)

    first_state = get_state(
        hass, entity_registry, Platform.SENSOR, NETWORK_OFFTAKE_SLOT_UNIQUE_ID
    )
    assert first_state.name.endswith(f"({bare_ean(OFFTAKE_INJECTION_EAN)[-4:]})")

    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_two_source_tou_schedules(
            OFFTAKE_INJECTION_EAN,
            network_offtake=build_bi_horaire_tou_schedule(),
        )
    )
    await advance_time(hass, freezer, TOU_SCAN_INTERVAL + timedelta(seconds=30))

    state = get_state(
        hass, entity_registry, Platform.SENSOR, NETWORK_OFFTAKE_SLOT_UNIQUE_ID
    )
    assert state.name.endswith(f"({bare_ean(OFFTAKE_INJECTION_EAN)[-4:]})")


@pytest.mark.usefixtures("frozen_afternoon")
async def test_network_flat_injection_schedule_creates_slot_sensor(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a flat network injection schedule creates a network injection slot sensor."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_two_source_tou_schedules(
            network=TouSchedule(
                active_configuration_id="dgo-config-1",
                injection=build_single_rate_tou_schedule(),
            ),
        )
    )
    await setup_entry(hass, mock_config_entry)

    state = get_state(
        hass, entity_registry, Platform.SENSOR, NETWORK_INJECTION_SLOT_UNIQUE_ID
    )
    assert state.state == "total_hours"
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, NETWORK_OFFTAKE_SLOT_UNIQUE_ID
        )
        is None
    )


async def test_network_tou_slot_gap_reports_unknown(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the network slot sensor reports unknown when no slot covers the current time."""
    freezer.move_to(datetime(2026, 10, 5, 22, 30, tzinfo=BRUSSELS_TIME_ZONE))
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_two_source_tou_schedules(
            network=TouSchedule(
                active_configuration_id="dgo-config-1",
                offtake=build_tou_direction_schedule(
                    weekday=(
                        TouSlot(start_time="07:00", end_time="22:00", slot_code="peak"),
                        TouSlot(
                            start_time="23:00", end_time="07:00", slot_code="offpeak"
                        ),
                    ),
                ),
            ),
        )
    )
    await setup_entry(hass, mock_config_entry)

    state = get_state(
        hass, entity_registry, Platform.SENSOR, NETWORK_OFFTAKE_SLOT_UNIQUE_ID
    )
    assert state.state == STATE_UNKNOWN


@pytest.mark.usefixtures("frozen_afternoon")
async def test_network_tou_direction_removed_and_recovered(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the network slot sensor reports unknown when its direction is removed, then recovers."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_two_source_tou_schedules(
            network=TouSchedule(
                active_configuration_id="dgo-config-1",
                offtake=build_bi_horaire_tou_schedule(),
                injection=build_bi_horaire_tou_schedule(),
            ),
        )
    )
    await setup_entry(hass, mock_config_entry)

    state = get_state(
        hass, entity_registry, Platform.SENSOR, NETWORK_OFFTAKE_SLOT_UNIQUE_ID
    )
    assert state.state == "offpeak"

    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_two_source_tou_schedules(
            network=TouSchedule(
                active_configuration_id="dgo-config-1",
                injection=build_bi_horaire_tou_schedule(),
            ),
        )
    )
    await advance_time(hass, freezer, TOU_SCAN_INTERVAL + timedelta(seconds=30))

    state = get_state(
        hass, entity_registry, Platform.SENSOR, NETWORK_OFFTAKE_SLOT_UNIQUE_ID
    )
    assert state.state == STATE_UNKNOWN

    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_two_source_tou_schedules(
            network=TouSchedule(
                active_configuration_id="dgo-config-1",
                offtake=build_bi_horaire_tou_schedule(),
                injection=build_bi_horaire_tou_schedule(),
            ),
        )
    )
    await advance_time(hass, freezer, TOU_SCAN_INTERVAL + timedelta(seconds=30))

    state = get_state(
        hass, entity_registry, Platform.SENSOR, NETWORK_OFFTAKE_SLOT_UNIQUE_ID
    )
    assert state.state == "offpeak"


@pytest.mark.usefixtures("frozen_afternoon")
async def test_network_tou_repeated_refreshes_add_no_duplicates(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test repeated ToU refreshes do not create duplicate network slot sensors."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        build_two_source_tou_schedules(
            network=TouSchedule(
                active_configuration_id="dgo-config-1",
                offtake=build_bi_horaire_tou_schedule(),
                injection=build_bi_horaire_tou_schedule(),
            ),
        )
    )
    await setup_entry(hass, mock_config_entry)

    entries_before = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    network_entries_before = [e for e in entries_before if "_network_" in e.unique_id]
    assert len(network_entries_before) == 2

    await advance_time(hass, freezer, TOU_SCAN_INTERVAL + timedelta(seconds=30))
    await advance_time(hass, freezer, TOU_SCAN_INTERVAL + timedelta(seconds=30))

    entries_after = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    network_entries_after = [e for e in entries_after if "_network_" in e.unique_id]
    assert len(network_entries_after) == 2


@pytest.mark.usefixtures("frozen_afternoon")
async def test_network_reload_does_not_rename_supplier_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a network-triggered reload does not rename existing supplier slot sensors."""
    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        TouSchedulesResponse(
            items=(
                *build_offtake_tou_schedules(OFFTAKE_INJECTION_EAN).items,
                *build_two_source_tou_schedules(
                    SECOND_ELECTRICITY_EAN,
                    network_offtake=build_bi_horaire_tou_schedule(),
                ).items,
            )
        )
    )
    await setup_entry(hass, mock_config_entry)

    supplier_state = get_state(
        hass, entity_registry, Platform.SENSOR, OFFTAKE_SLOT_UNIQUE_ID
    )
    assert supplier_state.name.endswith("Supplier offtake slot")

    mock_engie_client.return_value.async_get_tou_schedules.return_value = (
        TouSchedulesResponse(
            items=(
                *build_two_source_tou_schedules(
                    OFFTAKE_INJECTION_EAN,
                    supplier_offtake=build_bi_horaire_tou_schedule(),
                    network_offtake=build_bi_horaire_tou_schedule(),
                ).items,
                *build_two_source_tou_schedules(
                    SECOND_ELECTRICITY_EAN,
                    network_offtake=build_bi_horaire_tou_schedule(),
                ).items,
            )
        )
    )
    await advance_time(hass, freezer, TOU_SCAN_INTERVAL + timedelta(seconds=30))

    assert mock_config_entry.state is ConfigEntryState.LOADED
    supplier_state = get_state(
        hass, entity_registry, Platform.SENSOR, OFFTAKE_SLOT_UNIQUE_ID
    )
    assert supplier_state.name.endswith("Supplier offtake slot")
    assert supplier_state.state == "offpeak"
