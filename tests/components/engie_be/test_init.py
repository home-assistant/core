"""Test the ENGIE Belgium integration setup."""

import asyncio
from collections.abc import Callable
from datetime import date, datetime, timedelta
import logging
from unittest.mock import AsyncMock, MagicMock, patch

from aioengiebelgium import (
    CustomerAccountRelations,
    EanPrices,
    EnergyContractsResponse,
    EngieBeAuthenticationError,
    EngieBeCommunicationError,
    EpexGranularity,
    EpexPayload,
    MeteringServicePoint,
    MeteringServicePointsResponse,
    PricePeriod,
    PriceSlot,
    PricesResponse,
    TouSchedulesResponse,
    bare_ean,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.engie_be import (
    _async_remove_ean_device,
    _async_sync_households,
)
from homeassistant.components.engie_be.const import (
    BRUSSELS_TIME_ZONE,
    CONTRACTS_RETRY_INTERVAL,
    DOMAIN,
    EPEX_SCAN_INTERVAL,
    PRICES_SCAN_INTERVAL,
    RELATIONS_SCAN_INTERVAL,
    TOU_SCAN_INTERVAL,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.event import async_track_point_in_time
from homeassistant.setup import async_setup_component

from .conftest import (
    _SERVICE_POINT_ENERGY_TYPES,
    BAN,
    BAN_2,
    BAN_2_OFFTAKE_INJECTION_EAN,
    BAN_2_OFFTAKE_ONLY_EAN,
    EPEX_CURRENT_HOUR_UNIQUE_ID,
    EPEX_LOW_TODAY_HOUR_UNIQUE_ID,
    EPEX_TOMORROW_AVAILABLE_UNIQUE_ID,
    OFFTAKE_INJECTION_EAN,
    OFFTAKE_ONLY_EAN,
    OFFTAKE_SLOT_UNIQUE_ID,
    OFFTAKE_TOTAL_HOURS_UNIQUE_ID,
    BlockedContracts,
    advance_time,
    build_bare_prices,
    build_contracts,
    build_epex_payload,
    build_prices,
    build_relations,
    build_service_points,
    build_tou_schedules,
    contracts_failing_for,
    eans_for_ban,
    get_state,
    make_mocks_ban_aware,
    price_sensors,
    setup_dynamic_entry,
    setup_entry,
    without_capacity_tariff,
)

BAN_2_EPEX_CURRENT_HOUR_UNIQUE_ID = f"{BAN_2}_epex_current_hour"
BAN_2_EPEX_TOMORROW_AVAILABLE_UNIQUE_ID = f"{BAN_2}_epex_tomorrow_available"
BAN_2_PRICE_UNIQUE_ID = f"{BAN_2}_{BAN_2_OFFTAKE_ONLY_EAN}_offtake_TOTAL_HOURS"
BAN_2_PEAK_UNIQUE_ID = f"{BAN_2}_capacity_tariff_daily_power_peak"
NOT_LOADED_MESSAGE = (
    "ENGIE Belgium is not loaded. Try again once the integration is running"
)


def _current_hour_price(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, ban: str
) -> float:
    """Return the EPEX current hour price of one household."""
    state = get_state(
        hass, entity_registry, Platform.SENSOR, f"{ban}_epex_current_hour"
    )
    return float(state.state)


def _fetched_epex_days(client: MagicMock) -> list[date]:
    """Return the Brussels day of every EPEX window the client fetched."""
    return [
        call.args[0].astimezone(BRUSSELS_TIME_ZONE).date()
        for call in client.async_get_epex_prices.call_args_list
    ]


@pytest.mark.usefixtures("mock_engie_client")
async def test_setup_and_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test successful setup and unload of a config entry."""
    await setup_entry(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


async def test_setup_relations_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
) -> None:
    """Test setup handles a failure of the customer-account-relations fetch."""
    mock_engie_client.return_value.async_get_customer_account_relations.side_effect = (
        EngieBeCommunicationError("boom")
    )
    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.config_entries.flow.async_progress()


async def test_setup_relations_auth_error_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
) -> None:
    """Test an auth error on the relations fetch during setup starts reauth."""
    mock_engie_client.return_value.async_get_customer_account_relations.side_effect = (
        EngieBeAuthenticationError("boom")
    )
    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id


@pytest.mark.parametrize("method", ["async_get_prices", "async_get_service_point"])
async def test_setup_prices_auth_error_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    method: str,
) -> None:
    """Test an auth error on the initial prices refresh starts reauth."""
    getattr(
        mock_engie_client.return_value, method
    ).side_effect = EngieBeAuthenticationError("boom")
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id


async def test_prices_refresh_auth_error_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an auth error during a scheduled prices refresh starts reauth."""
    await setup_entry(hass, mock_config_entry)
    assert not hass.config_entries.flow.async_progress()

    mock_engie_client.return_value.async_get_prices.side_effect = (
        EngieBeAuthenticationError("boom")
    )
    await advance_time(hass, freezer, PRICES_SCAN_INTERVAL)

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id


async def test_setup_prices_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test setup succeeds with a device but no price sensors when the initial prices fetch fails."""
    mock_engie_client.return_value.async_get_prices.side_effect = (
        EngieBeCommunicationError("boom")
    )
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, BAN), mock_config_entry.entry_id
        )
        is not None
    )
    assert not price_sensors(
        er.async_entries_for_config_entry(entity_registry, mock_config_entry.entry_id)
    )


async def test_partial_first_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test setup comes up when only one of two BANs succeeds on the first refresh."""
    mock_engie_client.return_value.async_get_customer_account_relations.return_value = (
        build_relations(BAN, BAN_2)
    )
    mock_engie_client.return_value.async_get_prices.side_effect = [
        build_prices(),
        EngieBeCommunicationError("boom"),
    ]
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, OFFTAKE_TOTAL_HOURS_UNIQUE_ID
        )
        is not None
    )
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, f"{BAN_2}_{OFFTAKE_ONLY_EAN}_offtake_TOTAL_HOURS"
        )
        is None
    )
    assert "Error fetching" in caplog.text
    assert BAN_2 not in caplog.text
    assert BAN_2[-4:] in caplog.text


async def test_all_households_loaded_despite_prices_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test setup succeeds with devices but no price sensors when every household's prices fetch fails."""
    mock_engie_client.return_value.async_get_customer_account_relations.return_value = (
        build_relations(BAN, BAN_2)
    )
    mock_engie_client.return_value.async_get_prices.side_effect = (
        EngieBeCommunicationError("boom")
    )
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    device_entries = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert len(device_entries) == 2
    assert not price_sensors(
        er.async_entries_for_config_entry(entity_registry, mock_config_entry.entry_id)
    )


async def test_setup_without_active_agreements(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test setup succeeds without devices or entities when there are no active business agreements."""
    mock_engie_client.return_value.async_get_customer_account_relations.return_value = (
        build_relations()
    )
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert not dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert not without_capacity_tariff(
        er.async_entries_for_config_entry(entity_registry, mock_config_entry.entry_id)
    )


async def test_device_created_for_household_without_prices(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a household device is registered even when its prices are empty."""
    mock_engie_client.return_value.async_get_customer_account_relations.return_value = (
        build_relations(BAN, BAN_2)
    )
    mock_engie_client.return_value.async_get_prices.side_effect = [
        build_prices(),
        PricesResponse(items=()),
    ]
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device_entries = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert len(device_entries) == 2
    assert all(
        device.entry_type is dr.DeviceEntryType.SERVICE for device in device_entries
    )

    ban_2_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, BAN_2), mock_config_entry.entry_id
    )
    assert ban_2_device is not None
    assert not price_sensors(
        er.async_entries_for_device(entity_registry, ban_2_device.id)
    )

    ban_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, BAN), mock_config_entry.entry_id
    )
    assert ban_device is not None
    assert er.async_entries_for_device(entity_registry, ban_device.id)


@pytest.mark.parametrize(
    ("relations", "stale_identifier", "expected_identifiers"),
    [
        pytest.param(
            build_relations(BAN),
            (DOMAIN, BAN_2),
            {(DOMAIN, BAN)},
            id="agreement_ended",
        ),
        pytest.param(
            build_relations(BAN, inactive_bans=(BAN_2,)),
            (DOMAIN, BAN_2),
            {(DOMAIN, BAN)},
            id="agreement_inactive",
        ),
        pytest.param(
            build_relations(BAN),
            ("other", BAN),
            {(DOMAIN, BAN)},
            id="foreign_identifier",
        ),
        pytest.param(
            build_relations(inactive_bans=(BAN_2,)),
            (DOMAIN, BAN_2),
            set(),
            id="only_inactive_agreements",
        ),
        pytest.param(
            build_relations(),
            (DOMAIN, BAN_2),
            {(DOMAIN, BAN_2)},
            id="no_agreements",
        ),
    ],
)
async def test_stale_devices_removed_at_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    relations: CustomerAccountRelations,
    stale_identifier: tuple[str, str],
    expected_identifiers: set[tuple[str, str]],
) -> None:
    """Test setup removes the devices of ended agreements, unless the account lists none."""
    mock_config_entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={stale_identifier}
    )
    mock_engie_client.return_value.async_get_customer_account_relations.return_value = (
        relations
    )

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert {
        identifier
        for device_entry in dr.async_entries_for_config_entry(
            device_registry, mock_config_entry.entry_id
        )
        for identifier in device_entry.identifiers
    } == expected_identifiers


async def test_sync_auth_error_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an auth error on the service points fetch during a sync starts reauth."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)

    client.async_get_service_points.side_effect = EngieBeAuthenticationError("boom")
    await advance_time(hass, freezer, RELATIONS_SCAN_INTERVAL)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id


async def test_sync_partial_auth_error_still_recreates_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a partial auth failure still notifies the successful households."""
    client = mock_engie_client.return_value
    client.async_get_customer_account_relations.return_value = build_relations(
        BAN, BAN_2
    )
    make_mocks_ban_aware(client)
    await setup_entry(hass, mock_config_entry)

    def _without_ban_2_offtake_only(ban: str) -> MeteringServicePointsResponse:
        if ban == BAN_2:
            return build_service_points(ban, BAN_2_OFFTAKE_INJECTION_EAN)
        return build_service_points(ban)

    client.async_get_service_points.side_effect = _without_ban_2_offtake_only
    await advance_time(hass, freezer, RELATIONS_SCAN_INTERVAL)
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, BAN_2_PRICE_UNIQUE_ID
        )
        is None
    )

    def _auth_error_for_ban(ban: str) -> MeteringServicePointsResponse:
        if ban == BAN:
            raise EngieBeAuthenticationError("boom")
        return build_service_points(ban)

    client.async_get_service_points.side_effect = _auth_error_for_ban
    await advance_time(hass, freezer, RELATIONS_SCAN_INTERVAL)

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    ean_device = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, BAN_2_OFFTAKE_ONLY_EAN), mock_config_entry.entry_id
    )
    assert ean_device is not None
    entity_id = entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, BAN_2_PRICE_UNIQUE_ID
    )
    assert entity_id is not None
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id == ean_device.id


async def test_ean_moving_between_households_moves_child_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an EAN moving to another household moves its child device."""
    client = mock_engie_client.return_value
    client.async_get_customer_account_relations.return_value = build_relations(
        BAN, BAN_2
    )
    make_mocks_ban_aware(client)
    await setup_entry(hass, mock_config_entry)
    ban_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, BAN), mock_config_entry.entry_id
    )
    ban_2_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, BAN_2), mock_config_entry.entry_id
    )
    assert ban_device is not None
    assert ban_2_device is not None
    moved = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, BAN_2_OFFTAKE_ONLY_EAN), mock_config_entry.entry_id
    )
    assert moved is not None
    assert moved.parent_device_id == ban_2_device.id

    def _moved_service_points(ban: str) -> MeteringServicePointsResponse:
        if ban == BAN:
            return build_service_points(
                ban, OFFTAKE_ONLY_EAN, OFFTAKE_INJECTION_EAN, BAN_2_OFFTAKE_ONLY_EAN
            )
        return build_service_points(ban, BAN_2_OFFTAKE_INJECTION_EAN)

    def _prices_after_move(ban: str) -> PricesResponse:
        if ban == BAN_2:
            return PricesResponse(
                items=tuple(
                    item
                    for item in build_prices(BAN_2).items
                    if item.ean != BAN_2_OFFTAKE_ONLY_EAN
                )
            )
        return build_prices(ban)

    client.async_get_service_points.side_effect = _moved_service_points
    client.async_get_prices.side_effect = _prices_after_move
    await advance_time(hass, freezer, RELATIONS_SCAN_INTERVAL)

    moved = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, BAN_2_OFFTAKE_ONLY_EAN), mock_config_entry.entry_id
    )
    assert moved is not None
    assert moved.parent_device_id == ban_device.id


async def test_ean_move_between_households_no_duplicate_entities_on_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an EAN move does not cause duplicate entities on the next refresh."""
    client = mock_engie_client.return_value
    client.async_get_customer_account_relations.return_value = build_relations(
        BAN, BAN_2
    )
    make_mocks_ban_aware(client)
    await setup_entry(hass, mock_config_entry)

    def _moved_service_points(ban: str) -> MeteringServicePointsResponse:
        if ban == BAN:
            return build_service_points(
                ban, OFFTAKE_ONLY_EAN, OFFTAKE_INJECTION_EAN, BAN_2_OFFTAKE_ONLY_EAN
            )
        return build_service_points(ban, BAN_2_OFFTAKE_INJECTION_EAN)

    def _prices_after_move(ban: str) -> PricesResponse:
        if ban == BAN_2:
            return PricesResponse(
                items=tuple(
                    item
                    for item in build_prices(BAN_2).items
                    if item.ean != BAN_2_OFFTAKE_ONLY_EAN
                )
            )
        prices = build_prices(ban)
        moved_item = next(
            item
            for item in build_prices(BAN_2).items
            if item.ean == BAN_2_OFFTAKE_ONLY_EAN
        )
        return PricesResponse(items=(*prices.items, moved_item))

    client.async_get_service_points.side_effect = _moved_service_points
    client.async_get_prices.side_effect = _prices_after_move
    await advance_time(hass, freezer, RELATIONS_SCAN_INTERVAL)

    moved_unique_id = f"{BAN}_{BAN_2_OFFTAKE_ONLY_EAN}_offtake_TOTAL_HOURS"
    entity_id = entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, moved_unique_id
    )
    assert entity_id is not None

    await advance_time(hass, freezer, PRICES_SCAN_INTERVAL)

    entries = [
        entry
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
        if entry.unique_id == moved_unique_id
    ]
    assert len(entries) == 1


async def test_orphaned_ean_child_device_removed_at_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test setup removes a child device whose EAN is no longer in the service points."""
    mock_config_entry.add_to_hass(hass)
    ban_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, BAN)}
    )
    orphan = device_registry.async_get_or_create_child_from_info(
        config_entry_id=mock_config_entry.entry_id,
        device_info=dr.ChildDeviceInfo(
            identifiers={(DOMAIN, "541448820000009999_ID1")},
            name="541448820000009999_ID1",
            parent_device_id=ban_device.id,
        ),
    )

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert device_registry.async_get(orphan.id) is None
    assert device_registry.async_get_child_device_by_identifier(
        (DOMAIN, OFFTAKE_ONLY_EAN), mock_config_entry.entry_id
    )


async def test_ean_child_device_removed_when_service_point_disappears(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a child device and its entities are removed when its service point disappears."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)
    assert device_registry.async_get_child_device_by_identifier(
        (DOMAIN, OFFTAKE_ONLY_EAN), mock_config_entry.entry_id
    )
    assert entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, OFFTAKE_TOTAL_HOURS_UNIQUE_ID
    )

    client.async_get_service_points.side_effect = lambda ban: build_service_points(
        ban, OFFTAKE_INJECTION_EAN
    )
    await advance_time(hass, freezer, RELATIONS_SCAN_INTERVAL)

    assert (
        device_registry.async_get_child_device_by_identifier(
            (DOMAIN, OFFTAKE_ONLY_EAN), mock_config_entry.entry_id
        )
        is None
    )
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, OFFTAKE_TOTAL_HOURS_UNIQUE_ID
        )
        is None
    )
    assert device_registry.async_get_child_device_by_identifier(
        (DOMAIN, OFFTAKE_INJECTION_EAN), mock_config_entry.entry_id
    )


@pytest.mark.parametrize(
    ("scan_interval", "unique_id", "removed_ean", "remaining_ean"),
    [
        pytest.param(
            PRICES_SCAN_INTERVAL,
            OFFTAKE_TOTAL_HOURS_UNIQUE_ID,
            OFFTAKE_ONLY_EAN,
            OFFTAKE_INJECTION_EAN,
            id="prices",
        ),
        pytest.param(
            TOU_SCAN_INTERVAL,
            OFFTAKE_SLOT_UNIQUE_ID,
            OFFTAKE_INJECTION_EAN,
            OFFTAKE_ONLY_EAN,
            id="tou",
        ),
    ],
)
async def test_removed_ean_device_not_recreated_by_stale_data(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    scan_interval: timedelta,
    unique_id: str,
    removed_ean: str,
    remaining_ean: str,
) -> None:
    """Test stale coordinator data does not recreate a removed EAN child device."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)
    assert entity_registry.async_get_entity_id(Platform.SENSOR, DOMAIN, unique_id)

    client.async_get_service_points.side_effect = lambda ban: build_service_points(
        ban, remaining_ean
    )
    await advance_time(hass, freezer, RELATIONS_SCAN_INTERVAL)
    assert (
        device_registry.async_get_child_device_by_identifier(
            (DOMAIN, removed_ean), mock_config_entry.entry_id
        )
        is None
    )

    await mock_config_entry.runtime_data.relations.async_shutdown()
    await advance_time(hass, freezer, scan_interval)

    assert (
        device_registry.async_get_child_device_by_identifier(
            (DOMAIN, removed_ean), mock_config_entry.entry_id
        )
        is None
    )
    assert (
        entity_registry.async_get_entity_id(Platform.SENSOR, DOMAIN, unique_id) is None
    )


async def test_service_points_fetch_failure_still_creates_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a failing service-points fetch does not suppress sensor creation."""
    client = mock_engie_client.return_value
    client.async_get_service_points.side_effect = EngieBeCommunicationError("boom")
    await setup_entry(hass, mock_config_entry)

    assert entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, OFFTAKE_TOTAL_HOURS_UNIQUE_ID
    )


async def test_service_points_fetch_failure_with_bare_prices_creates_one_device_per_meter(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a failed fetch with bare prices still yields one tagged device per meter."""
    client = mock_engie_client.return_value
    client.async_get_service_points.side_effect = EngieBeCommunicationError("boom")
    client.async_get_prices.side_effect = build_bare_prices
    await setup_entry(hass, mock_config_entry)

    children = dr.async_child_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert {
        identifier
        for child in children
        for domain, identifier in child.identifiers
        if domain == DOMAIN
    } == set(eans_for_ban(BAN))
    for ean, unique_id in (
        (OFFTAKE_ONLY_EAN, f"{BAN}_{bare_ean(OFFTAKE_ONLY_EAN)}_offtake_TOTAL_HOURS"),
        (OFFTAKE_INJECTION_EAN, OFFTAKE_SLOT_UNIQUE_ID),
    ):
        entity_id = entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, unique_id
        )
        assert entity_id is not None
        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry is not None
        ean_device = device_registry.async_get_child_device_by_identifier(
            (DOMAIN, ean), mock_config_entry.entry_id
        )
        assert ean_device is not None
        assert entity_entry.device_id == ean_device.id


async def test_empty_service_point_list_creates_no_ean_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a successfully empty service-point list suppresses EAN sensors."""
    client = mock_engie_client.return_value
    client.async_get_service_points.side_effect = lambda ban: (
        MeteringServicePointsResponse(items=())
    )
    await setup_entry(hass, mock_config_entry)

    assert not dr.async_child_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, OFFTAKE_TOTAL_HOURS_UNIQUE_ID
        )
        is None
    )


@pytest.mark.parametrize(
    "prices_side_effect",
    [
        pytest.param(build_prices, id="suffixed_prices"),
        pytest.param(build_bare_prices, id="bare_prices"),
    ],
)
async def test_ean_child_devices_match_service_points(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    prices_side_effect: Callable[[str], PricesResponse],
) -> None:
    """Test one canonical child device per service point with its sensors attached."""
    client = mock_engie_client.return_value
    client.async_get_prices.side_effect = prices_side_effect
    await setup_entry(hass, mock_config_entry)

    children = dr.async_child_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert {
        identifier
        for child in children
        for domain, identifier in child.identifiers
        if domain == DOMAIN
    } == set(eans_for_ban(BAN))

    mapped_sensors = 0
    for entity in er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    ):
        if entity.domain != Platform.SENSOR or entity.unique_id is None:
            continue
        if entity.device_id is None:
            continue
        device = device_registry.async_get(entity.device_id)
        assert device is not None
        if not isinstance(device, dr.ChildDeviceEntry):
            continue
        device_eans = {
            identifier for domain, identifier in device.identifiers if domain == DOMAIN
        }
        assert len(device_eans) == 1
        assert bare_ean(next(iter(device_eans))) in entity.unique_id
        mapped_sensors += 1
    assert mapped_sensors > 0


async def test_ean_child_device_names_include_energy_type(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test EAN child devices are named with their energy type and short EAN."""
    await setup_entry(hass, mock_config_entry)

    gas_device = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, OFFTAKE_ONLY_EAN), mock_config_entry.entry_id
    )
    assert gas_device is not None
    assert gas_device.name == "GAS (EAN …0001)"
    electricity_device = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, OFFTAKE_INJECTION_EAN), mock_config_entry.entry_id
    )
    assert electricity_device is not None
    assert electricity_device.name == "ELECTRICITY (EAN …0002)"


async def test_ean_child_device_name_without_division(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a service point without a division gets a plain short EAN name."""
    client = mock_engie_client.return_value
    client.async_get_service_points.side_effect = lambda ban: (
        MeteringServicePointsResponse(
            items=tuple(
                MeteringServicePoint(ean=bare_ean(ean), ean_with_suffix=ean)
                for ean in eans_for_ban(ban)
            )
        )
    )
    await setup_entry(hass, mock_config_entry)

    device = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, OFFTAKE_ONLY_EAN), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.name == "EAN …0001"


async def test_ean_child_devices_renamed_once_divisions_are_known(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test fallback device names are replaced once the service points fetch succeeds."""
    client = mock_engie_client.return_value
    client.async_get_service_points.side_effect = EngieBeCommunicationError("boom")
    await setup_entry(hass, mock_config_entry)

    device = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, OFFTAKE_ONLY_EAN), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.name == "EAN …0001"

    client.async_get_service_points.side_effect = build_service_points
    await advance_time(hass, freezer, RELATIONS_SCAN_INTERVAL)

    device = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, OFFTAKE_ONLY_EAN), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.name == "GAS (EAN …0001)"


async def test_service_point_without_suffix_gets_default_suffix(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a service point without a suffixed EAN gets the default delivery-point suffix."""
    client = mock_engie_client.return_value
    client.async_get_service_points.side_effect = lambda ban: (
        MeteringServicePointsResponse(
            items=tuple(
                MeteringServicePoint(
                    ean=bare_ean(ean),
                    division=_SERVICE_POINT_ENERGY_TYPES[bare_ean(ean)],
                )
                for ean in eans_for_ban(ban)
            )
        )
    )
    await setup_entry(hass, mock_config_entry)

    for ean in eans_for_ban(BAN):
        assert device_registry.async_get_child_device_by_identifier(
            (DOMAIN, ean), mock_config_entry.entry_id
        )
    assert entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, OFFTAKE_TOTAL_HOURS_UNIQUE_ID
    )


async def test_service_point_suffix_collision_logs_warning(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test service points sharing a bare EAN with different suffixes are logged."""
    client = mock_engie_client.return_value
    bare = bare_ean(OFFTAKE_ONLY_EAN)
    client.async_get_service_points.side_effect = lambda ban: (
        MeteringServicePointsResponse(
            items=(
                MeteringServicePoint(
                    ean=bare,
                    ean_with_suffix=f"{bare}_ID1",
                    division=_SERVICE_POINT_ENERGY_TYPES[bare],
                ),
                MeteringServicePoint(
                    ean=bare,
                    ean_with_suffix=f"{bare}_ID2",
                    division=_SERVICE_POINT_ENERGY_TYPES[bare],
                ),
            )
        )
    )
    with caplog.at_level(logging.WARNING, logger="homeassistant.components.engie_be"):
        await setup_entry(hass, mock_config_entry)

    assert "share bare EAN" in caplog.text


async def test_service_point_suffix_collision_keeps_both_devices(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test two service points sharing a bare EAN keep their own devices and sensors."""
    client = mock_engie_client.return_value
    bare = bare_ean(OFFTAKE_ONLY_EAN)
    ean_id1 = f"{bare}_ID1"
    ean_id2 = f"{bare}_ID2"
    slot = PriceSlot(
        time_of_use_slot_code="TOTAL_HOURS",
        price_value=0.12,
        price_value_excl_vat=0.11,
    )
    period = PricePeriod(
        valid_from=date(2000, 1, 1),
        valid_to=date(2099, 12, 31),
        vat_tariff=6.0,
        offtake=(slot,),
    )
    client.async_get_prices.return_value = PricesResponse(
        items=(
            EanPrices(ean=ean_id1, periods=(period,)),
            EanPrices(ean=ean_id2, periods=(period,)),
        )
    )
    client.async_get_service_points.side_effect = lambda ban: build_service_points(
        ban, ean_id1, ean_id2
    )
    await setup_entry(hass, mock_config_entry)

    children = dr.async_child_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert {
        identifier
        for child in children
        for domain, identifier in child.identifiers
        if domain == DOMAIN
    } == {ean_id1, ean_id2}
    device_ids = {child.id for child in children}
    for ean in (ean_id1, ean_id2):
        entity_id = entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, f"{BAN}_{ean}_offtake_TOTAL_HOURS"
        )
        assert entity_id is not None
        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry is not None
        ean_device = device_registry.async_get_child_device_by_identifier(
            (DOMAIN, ean), mock_config_entry.entry_id
        )
        assert ean_device is not None
        assert entity_entry.device_id == ean_device.id

    client.async_get_service_points.side_effect = lambda ban: build_service_points(
        ban, ean_id2, ean_id1
    )
    await advance_time(hass, freezer, RELATIONS_SCAN_INTERVAL)

    children = dr.async_child_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert {child.id for child in children} == device_ids


async def test_stale_suffixed_ean_data_not_mapped_to_surviving_suffix(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test stale data for a removed suffix is not mapped to the surviving suffix."""
    client = mock_engie_client.return_value
    bare = bare_ean(OFFTAKE_ONLY_EAN)
    ean_id1 = f"{bare}_ID1"
    ean_id2 = f"{bare}_ID2"
    slot = PriceSlot(
        time_of_use_slot_code="TOTAL_HOURS",
        price_value=0.12,
        price_value_excl_vat=0.11,
    )
    period = PricePeriod(
        valid_from=date(2000, 1, 1),
        valid_to=date(2099, 12, 31),
        vat_tariff=6.0,
        offtake=(slot,),
    )
    client.async_get_prices.return_value = PricesResponse(
        items=(
            EanPrices(ean=ean_id1, periods=(period,)),
            EanPrices(ean=ean_id2, periods=(period,)),
        )
    )
    client.async_get_service_points.side_effect = lambda ban: build_service_points(
        ban, ean_id1, ean_id2
    )
    await setup_entry(hass, mock_config_entry)

    assert entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, f"{BAN}_{ean_id1}_offtake_TOTAL_HOURS"
    )
    assert entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, f"{BAN}_{ean_id2}_offtake_TOTAL_HOURS"
    )

    client.async_get_service_points.side_effect = lambda ban: build_service_points(
        ban, ean_id2
    )
    await advance_time(hass, freezer, RELATIONS_SCAN_INTERVAL)

    assert (
        device_registry.async_get_child_device_by_identifier(
            (DOMAIN, ean_id1), mock_config_entry.entry_id
        )
        is None
    )
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, f"{BAN}_{ean_id1}_offtake_TOTAL_HOURS"
        )
        is None
    )

    await advance_time(hass, freezer, PRICES_SCAN_INTERVAL)

    assert (
        device_registry.async_get_child_device_by_identifier(
            (DOMAIN, ean_id1), mock_config_entry.entry_id
        )
        is None
    )
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, f"{BAN}_{ean_id1}_offtake_TOTAL_HOURS"
        )
        is None
    )
    ean_id2_entity_id = entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, f"{BAN}_{ean_id2}_offtake_TOTAL_HOURS"
    )
    assert ean_id2_entity_id is not None
    entity_entry = entity_registry.async_get(ean_id2_entity_id)
    assert entity_entry is not None
    ean_id2_device = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, ean_id2), mock_config_entry.entry_id
    )
    assert ean_id2_device is not None
    assert entity_entry.device_id == ean_id2_device.id


async def test_ambiguous_bare_ean_data_is_skipped(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test bare data matching multiple service points is skipped with a warning."""
    client = mock_engie_client.return_value
    bare = bare_ean(OFFTAKE_ONLY_EAN)
    slot = PriceSlot(
        time_of_use_slot_code="TOTAL_HOURS",
        price_value=0.12,
        price_value_excl_vat=0.11,
    )
    period = PricePeriod(
        valid_from=date(2000, 1, 1),
        valid_to=date(2099, 12, 31),
        vat_tariff=6.0,
        offtake=(slot,),
    )
    client.async_get_prices.return_value = PricesResponse(
        items=(EanPrices(ean=bare, periods=(period,)),)
    )
    client.async_get_service_points.side_effect = lambda ban: build_service_points(
        ban, f"{bare}_ID1", f"{bare}_ID2"
    )
    with caplog.at_level(logging.WARNING, logger="homeassistant.components.engie_be"):
        await setup_entry(hass, mock_config_entry)

    assert "matches multiple service points" in caplog.text
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, f"{BAN}_{bare}_offtake_TOTAL_HOURS"
        )
        is None
    )


async def test_existing_entities_move_to_ean_child_devices(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entities registered on the BAN device move to the EAN child devices."""
    mock_config_entry.add_to_hass(hass)
    ban_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, BAN)}
    )
    for unique_id in (OFFTAKE_TOTAL_HOURS_UNIQUE_ID, OFFTAKE_SLOT_UNIQUE_ID):
        entity_registry.async_get_or_create(
            Platform.SENSOR,
            DOMAIN,
            unique_id,
            config_entry=mock_config_entry,
            device_id=ban_device.id,
            suggested_object_id=unique_id,
        )

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    for unique_id, ean in (
        (OFFTAKE_TOTAL_HOURS_UNIQUE_ID, OFFTAKE_ONLY_EAN),
        (OFFTAKE_SLOT_UNIQUE_ID, OFFTAKE_INJECTION_EAN),
    ):
        entity_id = entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, unique_id
        )
        assert entity_id is not None
        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry is not None
        ean_device = device_registry.async_get_child_device_by_identifier(
            (DOMAIN, ean), mock_config_entry.entry_id
        )
        assert ean_device is not None
        assert entity_entry.device_id == ean_device.id


@pytest.mark.usefixtures("mock_engie_client")
async def test_remove_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test only the device of an agreement the account no longer lists can be removed."""
    assert await async_setup_component(hass, "config", {})
    await setup_entry(hass, mock_config_entry)
    active_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, BAN), mock_config_entry.entry_id
    )
    assert active_device is not None
    stale_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, BAN_2)}
    )
    client = await hass_ws_client(hass)

    response = await client.remove_device(active_device.id)
    assert not response["success"]
    assert response["error"]["message"] == (
        "This household still has an active agreement at ENGIE. To remove it,"
        " delete the ENGIE Belgium integration"
    )

    response = await client.remove_device(stale_device.id)
    assert response["success"]
    assert device_registry.async_get(stale_device.id) is None


async def test_remove_ean_child_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a child device can only be removed once its EAN leaves the account."""
    assert await async_setup_component(hass, "config", {})
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)
    ws_client = await hass_ws_client(hass)
    ean_device = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, OFFTAKE_ONLY_EAN), mock_config_entry.entry_id
    )
    assert ean_device is not None

    response = await ws_client.remove_device(ean_device.id)
    assert not response["success"]
    assert response["error"]["message"] == (
        "This metering point is still part of your ENGIE account"
        " and is added back automatically"
    )

    client.async_get_service_points.side_effect = lambda ban: build_service_points(
        ban, OFFTAKE_INJECTION_EAN
    )
    response = await ws_client.remove_device(ean_device.id)

    assert response["success"]
    assert device_registry.async_get(ean_device.id) is None
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, OFFTAKE_TOTAL_HOURS_UNIQUE_ID
        )
        is None
    )
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, BAN), mock_config_entry.entry_id
    )
    assert device_registry.async_get_child_device_by_identifier(
        (DOMAIN, OFFTAKE_INJECTION_EAN), mock_config_entry.entry_id
    )


@pytest.mark.parametrize(
    "identifier",
    [
        pytest.param(bare_ean(OFFTAKE_ONLY_EAN), id="bare"),
        pytest.param(f"{bare_ean(OFFTAKE_ONLY_EAN)}_ID2", id="other-suffix"),
    ],
)
async def test_remove_ean_child_device_with_mismatched_identifier_refused(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    identifier: str,
) -> None:
    """Test the removal guard compares bare EANs across identifier formats."""
    assert await async_setup_component(hass, "config", {})
    await setup_entry(hass, mock_config_entry)
    ws_client = await hass_ws_client(hass)
    ban_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, BAN), mock_config_entry.entry_id
    )
    assert ban_device is not None
    legacy_device = device_registry.async_get_or_create_child_from_info(
        config_entry_id=mock_config_entry.entry_id,
        device_info=dr.ChildDeviceInfo(
            identifiers={(DOMAIN, identifier)},
            name="Legacy",
            parent_device_id=ban_device.id,
        ),
    )

    response = await ws_client.remove_device(legacy_device.id)

    assert not response["success"]
    assert response["error"]["message"] == (
        "This metering point is still part of your ENGIE account"
        " and is added back automatically"
    )


async def test_removed_ean_child_device_not_recreated_by_new_data(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test new data for a removed EAN does not recreate its child device."""
    assert await async_setup_component(hass, "config", {})
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)
    ws_client = await hass_ws_client(hass)
    household = mock_config_entry.runtime_data.households[BAN]
    client.async_get_service_points.side_effect = lambda ban: build_service_points(
        ban, OFFTAKE_INJECTION_EAN
    )
    ean_device = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, OFFTAKE_ONLY_EAN), mock_config_entry.entry_id
    )
    assert ean_device is not None

    response = await ws_client.remove_device(ean_device.id)

    assert response["success"]
    assert device_registry.async_get(ean_device.id) is None
    assert household.canonical_eans is not None
    assert set(household.canonical_eans.keys()) == {bare_ean(OFFTAKE_INJECTION_EAN)}

    extra_slot = PriceSlot(
        time_of_use_slot_code="S_TOU1_OFFTAKE_NIGHT",
        price_value=0.09,
        price_value_excl_vat=0.084906,
    )
    client.async_get_prices.return_value = PricesResponse(
        items=tuple(
            EanPrices(
                ean=item.ean,
                periods=tuple(
                    PricePeriod(
                        valid_from=period.valid_from,
                        valid_to=period.valid_to,
                        vat_tariff=period.vat_tariff,
                        offtake=(*period.offtake, extra_slot)
                        if item.ean == OFFTAKE_ONLY_EAN
                        else period.offtake,
                        injection=period.injection,
                    )
                    for period in item.periods
                ),
            )
            for item in build_prices().items
        )
    )
    await advance_time(hass, freezer, PRICES_SCAN_INTERVAL + timedelta(seconds=30))

    assert (
        device_registry.async_get_child_device_by_identifier(
            (DOMAIN, OFFTAKE_ONLY_EAN), mock_config_entry.entry_id
        )
        is None
    )
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR,
            DOMAIN,
            f"{BAN}_{OFFTAKE_ONLY_EAN}_offtake_S_TOU1_OFFTAKE_NIGHT",
        )
        is None
    )


async def test_remove_device_while_not_loaded(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a device cannot be removed while the entry is not loaded."""
    assert await async_setup_component(hass, "config", {})
    mock_engie_client.return_value.async_get_customer_account_relations.side_effect = (
        EngieBeCommunicationError("boom")
    )
    mock_config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, BAN)}
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    client = await hass_ws_client(hass)

    response = await client.remove_device(device.id)

    assert not response["success"]
    assert response["error"]["message"] == NOT_LOADED_MESSAGE
    assert device_registry.async_get(device.id) is not None


async def test_token_refresh_skips_unchanged_tokens(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
) -> None:
    """Test the on_token_refresh callback is a no-op when tokens are unchanged."""
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    listener = AsyncMock()
    mock_config_entry.add_update_listener(listener)

    on_token_refresh = mock_engie_client.call_args.kwargs["on_token_refresh"]

    await on_token_refresh("access-token", "refresh-token")
    await hass.async_block_till_done()

    listener.assert_not_called()
    assert mock_config_entry.data["access_token"] == "access-token"
    assert mock_config_entry.data["refresh_token"] == "refresh-token"


async def test_token_refresh_persists_tokens(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
) -> None:
    """Test the on_token_refresh callback persists rotated tokens to entry.data."""
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    listener = AsyncMock()
    mock_config_entry.add_update_listener(listener)

    on_token_refresh = mock_engie_client.call_args.kwargs["on_token_refresh"]

    await on_token_refresh("rotated-access", "rotated-refresh")
    await hass.async_block_till_done()

    listener.assert_called_once()
    assert mock_config_entry.data["access_token"] == "rotated-access"
    assert mock_config_entry.data["refresh_token"] == "rotated-refresh"
    assert mock_config_entry.data["email"] == "user@example.com"
    assert mock_config_entry.data["mfa_method"] == "sms"


async def test_unexpected_service_point_error_does_not_prevent_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an unexpected non-EngieBeError from a service-point lookup leaves the household without price sensors but still loads the entry."""
    mock_engie_client.return_value.async_get_service_point.side_effect = ValueError(
        "boom"
    )
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert "Unexpected error fetching" in caplog.text
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, BAN), mock_config_entry.entry_id
        )
        is not None
    )
    assert not price_sensors(
        er.async_entries_for_config_entry(entity_registry, mock_config_entry.entry_id)
    )


@pytest.mark.parametrize(
    ("ban", "expected"),
    [
        pytest.param(BAN, True, id="dynamic"),
        pytest.param(BAN_2, False, id="fixed"),
    ],
)
async def test_epex_entities_only_for_dynamic_households(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    ban: str,
    expected: bool,
) -> None:
    """Test EPEX entities appear only on households with a dynamic tariff."""
    mock_engie_client.return_value.async_get_customer_account_relations.return_value = (
        build_relations(BAN, BAN_2)
    )

    def _contracts(queried_ban: str) -> EnergyContractsResponse:
        return build_contracts(dynamic=queried_ban == BAN)

    mock_engie_client.return_value.async_get_energy_contracts.side_effect = _contracts
    await setup_entry(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    sensor_entity_id = entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, f"{ban}_epex_current_hour"
    )
    assert (sensor_entity_id is not None) is expected
    binary_entity_id = entity_registry.async_get_entity_id(
        Platform.BINARY_SENSOR, DOMAIN, f"{ban}_epex_tomorrow_available"
    )
    assert (binary_entity_id is not None) is expected


async def test_contracts_communication_error_loads_without_epex(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a contracts fetch failure loads the entry with price sensors but no EPEX entities."""
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.engie_be")
    mock_engie_client.return_value.async_get_energy_contracts.side_effect = (
        EngieBeCommunicationError("boom")
    )
    await setup_entry(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert "Tariff lookup failed" in caplog.text
    assert "Fetching energy contracts for" in caplog.text
    assert BAN not in caplog.text
    assert BAN[-4:] in caplog.text
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, OFFTAKE_TOTAL_HOURS_UNIQUE_ID
        )
        is not None
    )
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, EPEX_CURRENT_HOUR_UNIQUE_ID
        )
        is None
    )


async def test_contracts_auth_error_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
) -> None:
    """Test an auth error on the contracts fetch during setup starts reauth."""
    mock_engie_client.return_value.async_get_energy_contracts.side_effect = (
        EngieBeAuthenticationError("boom")
    )
    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id


@pytest.mark.usefixtures("frozen_afternoon")
async def test_contracts_retry_auth_error_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an auth error during a tariff retry starts reauth and cancels the timer."""
    client = mock_engie_client.return_value
    client.async_get_energy_contracts.side_effect = EngieBeCommunicationError("boom")
    await setup_entry(hass, mock_config_entry)
    assert client.async_get_energy_contracts.call_count == 1

    client.async_get_energy_contracts.side_effect = EngieBeAuthenticationError("boom")
    await advance_time(hass, freezer, CONTRACTS_RETRY_INTERVAL + timedelta(seconds=30))

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id

    call_count = client.async_get_energy_contracts.call_count
    for _ in range(3):
        await advance_time(hass, freezer, CONTRACTS_RETRY_INTERVAL)
    assert client.async_get_energy_contracts.call_count == call_count


@pytest.mark.usefixtures("frozen_afternoon")
async def test_contracts_retry_adds_epex_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a successful classification retry adds the EPEX entities."""
    client = mock_engie_client.return_value
    client.async_get_energy_contracts.side_effect = EngieBeCommunicationError("boom")
    await setup_entry(hass, mock_config_entry)

    client.async_get_energy_contracts.side_effect = None
    client.async_get_energy_contracts.return_value = build_contracts(dynamic=True)
    await advance_time(hass, freezer, CONTRACTS_RETRY_INTERVAL + timedelta(seconds=30))

    assert client.async_get_energy_contracts.call_count == 2
    state = get_state(
        hass, entity_registry, Platform.SENSOR, EPEX_CURRENT_HOUR_UNIQUE_ID
    )
    assert float(state.state) == pytest.approx(0.15)
    assert (
        entity_registry.async_get_entity_id(
            Platform.BINARY_SENSOR, DOMAIN, EPEX_TOMORROW_AVAILABLE_UNIQUE_ID
        )
        is not None
    )


@pytest.mark.usefixtures("frozen_afternoon")
async def test_newly_dynamic_household_gets_entities_while_another_retries(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a household classified while another still retries gets its EPEX entities."""
    client = mock_engie_client.return_value
    client.async_get_customer_account_relations.return_value = build_relations(
        BAN, BAN_2
    )
    client.async_get_energy_contracts.side_effect = EngieBeCommunicationError("boom")
    await setup_entry(hass, mock_config_entry)
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, EPEX_CURRENT_HOUR_UNIQUE_ID
        )
        is None
    )

    client.async_get_energy_contracts.side_effect = contracts_failing_for(
        BAN_2, dynamic=True
    )
    await advance_time(hass, freezer, CONTRACTS_RETRY_INTERVAL + timedelta(seconds=30))

    state = get_state(
        hass, entity_registry, Platform.SENSOR, EPEX_CURRENT_HOUR_UNIQUE_ID
    )
    assert float(state.state) == pytest.approx(0.15)
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, BAN_2_EPEX_CURRENT_HOUR_UNIQUE_ID
        )
        is None
    )

    client.async_get_energy_contracts.side_effect = lambda _ban: build_contracts()
    await advance_time(hass, freezer, CONTRACTS_RETRY_INTERVAL + timedelta(seconds=30))

    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, BAN_2_EPEX_CURRENT_HOUR_UNIQUE_ID
        )
        is None
    )
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert _current_hour_price(hass, entity_registry, BAN) == pytest.approx(0.16)


async def test_contracts_failure_keeps_retrying(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a classification retry that fails again schedules the next one."""
    client = mock_engie_client.return_value
    client.async_get_energy_contracts.side_effect = EngieBeCommunicationError("boom")
    await setup_entry(hass, mock_config_entry)
    assert client.async_get_energy_contracts.call_count == 1

    for _ in range(2):
        await advance_time(
            hass, freezer, CONTRACTS_RETRY_INTERVAL + timedelta(seconds=30)
        )

    assert client.async_get_energy_contracts.call_count == 3
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, EPEX_CURRENT_HOUR_UNIQUE_ID
        )
        is None
    )


async def test_contracts_retry_only_queries_pending_households(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test each retry queries only the households whose tariff is still unknown."""
    client = mock_engie_client.return_value
    client.async_get_customer_account_relations.return_value = build_relations(
        BAN, BAN_2
    )

    client.async_get_energy_contracts.side_effect = contracts_failing_for(BAN_2)
    await setup_entry(hass, mock_config_entry)
    client.async_get_energy_contracts.reset_mock()

    for _ in range(3):
        await advance_time(hass, freezer, CONTRACTS_RETRY_INTERVAL)

    assert [
        call.args[0] for call in client.async_get_energy_contracts.call_args_list
    ] == [BAN_2, BAN_2, BAN_2]


async def test_contracts_retry_stops_once_classified(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the retries stop once every household has a known tariff."""
    client = mock_engie_client.return_value
    client.async_get_energy_contracts.side_effect = EngieBeCommunicationError("boom")
    await setup_entry(hass, mock_config_entry)

    client.async_get_energy_contracts.side_effect = lambda _ban: build_contracts()
    for _ in range(3):
        await advance_time(hass, freezer, CONTRACTS_RETRY_INTERVAL)

    assert client.async_get_energy_contracts.call_count == 2


async def test_contracts_retry_in_flight_is_cancelled_on_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test unloading cancels a running tariff retry and stops the next ones."""
    client = mock_engie_client.return_value
    client.async_get_energy_contracts.side_effect = EngieBeCommunicationError("boom")
    await setup_entry(hass, mock_config_entry)

    contracts = BlockedContracts(dynamic=True)
    client.async_get_energy_contracts.side_effect = contracts.lookup
    freezer.tick(CONTRACTS_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert client.async_get_energy_contracts.call_count == 2

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    contracts.release.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    for _ in range(3):
        await advance_time(hass, freezer, CONTRACTS_RETRY_INTERVAL)

    assert client.async_get_energy_contracts.call_count == 2
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, EPEX_CURRENT_HOUR_UNIQUE_ID
        )
        is None
    )


async def test_contracts_retry_finishing_while_unloading_adds_no_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a retry that returns while the entry unloads adds no entities."""
    client = mock_engie_client.return_value
    client.async_get_energy_contracts.side_effect = EngieBeCommunicationError("boom")
    await setup_entry(hass, mock_config_entry)

    contracts = BlockedContracts(dynamic=True)
    client.async_get_energy_contracts.side_effect = contracts.lookup
    freezer.tick(CONTRACTS_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_config_entry.mock_state(hass, ConfigEntryState.UNLOAD_IN_PROGRESS)
    contracts.release.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_config_entry.mock_state(hass, ConfigEntryState.LOADED)

    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, EPEX_CURRENT_HOUR_UNIQUE_ID
        )
        is None
    )


@pytest.mark.usefixtures("frozen_afternoon")
async def test_contracts_retry_epex_refresh_during_unload_adds_no_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an EPEX refresh finishing during unload adds no entities."""
    client = mock_engie_client.return_value
    client.async_get_energy_contracts.side_effect = EngieBeCommunicationError("boom")
    client.async_get_epex_prices.side_effect = EngieBeCommunicationError("boom")
    await setup_entry(hass, mock_config_entry)

    release_epex = asyncio.Event()
    epex_refresh_started = asyncio.Event()

    async def _slow_epex(
        start: datetime, end: datetime, *, granularity: EpexGranularity
    ) -> EpexPayload:
        epex_refresh_started.set()
        await release_epex.wait()
        return build_epex_payload(start, end, granularity)

    client.async_get_energy_contracts.side_effect = None
    client.async_get_energy_contracts.return_value = build_contracts(dynamic=True)
    client.async_get_epex_prices.side_effect = _slow_epex

    freezer.tick(CONTRACTS_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await epex_refresh_started.wait()

    mock_config_entry.mock_state(hass, ConfigEntryState.UNLOAD_IN_PROGRESS)
    release_epex.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_config_entry.mock_state(hass, ConfigEntryState.LOADED)

    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, EPEX_CURRENT_HOUR_UNIQUE_ID
        )
        is None
    )


async def test_contracts_retry_resolving_fixed_shuts_down_epex(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a pending household that resolves to fixed stops the EPEX fetches."""
    client = mock_engie_client.return_value
    client.async_get_energy_contracts.side_effect = EngieBeCommunicationError("boom")
    await setup_entry(hass, mock_config_entry)
    assert client.async_get_epex_prices.call_count == 4

    client.async_get_energy_contracts.side_effect = lambda _ban: build_contracts()
    await advance_time(hass, freezer, CONTRACTS_RETRY_INTERVAL + timedelta(seconds=30))
    for _ in range(48):
        freezer.tick(timedelta(hours=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert client.async_get_epex_prices.call_count == 4
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, EPEX_CURRENT_HOUR_UNIQUE_ID
        )
        is None
    )
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, OFFTAKE_TOTAL_HOURS_UNIQUE_ID
        )
        is not None
    )


async def test_queued_contracts_retry_after_stop_does_nothing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a retry queued behind a retry that stops the retries does nothing."""
    client = mock_engie_client.return_value
    client.async_get_energy_contracts.side_effect = EngieBeCommunicationError("boom")
    await setup_entry(hass, mock_config_entry)

    contracts = BlockedContracts()
    client.async_get_energy_contracts.side_effect = contracts.lookup
    for _ in range(2):
        freezer.tick(CONTRACTS_RETRY_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    contracts.release.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert client.async_get_energy_contracts.call_count == 2
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


@pytest.mark.usefixtures("frozen_afternoon")
async def test_pending_household_does_not_release_epex_of_dynamic_household(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a retry that resolves the last pending household to fixed keeps EPEX updating."""
    client = mock_engie_client.return_value
    client.async_get_customer_account_relations.return_value = build_relations(
        BAN, BAN_2
    )

    client.async_get_energy_contracts.side_effect = contracts_failing_for(
        BAN_2, dynamic=True
    )
    await setup_entry(hass, mock_config_entry)
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, EPEX_CURRENT_HOUR_UNIQUE_ID
        )
        is not None
    )
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, BAN_2_EPEX_CURRENT_HOUR_UNIQUE_ID
        )
        is None
    )

    client.async_get_energy_contracts.side_effect = None
    client.async_get_energy_contracts.return_value = build_contracts()
    await advance_time(hass, freezer, CONTRACTS_RETRY_INTERVAL + timedelta(seconds=30))
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert _current_hour_price(hass, entity_registry, BAN) == pytest.approx(0.16)
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, BAN_2_EPEX_CURRENT_HOUR_UNIQUE_ID
        )
        is None
    )


@pytest.mark.usefixtures("frozen_afternoon")
async def test_epex_first_refresh_fetches_both_granularities_for_both_days(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
) -> None:
    """Test setup fetches today and tomorrow for both granularities."""
    await setup_dynamic_entry(hass, mock_config_entry, mock_engie_client)

    client = mock_engie_client.return_value
    assert _fetched_epex_days(client) == [
        date(2026, 10, 3),
        date(2026, 10, 3),
        date(2026, 10, 4),
        date(2026, 10, 4),
    ]
    assert [
        call.kwargs["granularity"]
        for call in client.async_get_epex_prices.call_args_list
    ] == [
        EpexGranularity.HOURLY,
        EpexGranularity.QUARTER_HOURLY,
        EpexGranularity.HOURLY,
        EpexGranularity.QUARTER_HOURLY,
    ]


@pytest.mark.usefixtures("frozen_afternoon")
async def test_epex_refresh_skips_covered_days(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a scheduled refresh fetches nothing while today and tomorrow are covered."""
    await setup_dynamic_entry(hass, mock_config_entry, mock_engie_client)
    client = mock_engie_client.return_value
    call_count = client.async_get_epex_prices.call_count

    freezer.tick(EPEX_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert client.async_get_epex_prices.call_count == call_count


@pytest.mark.usefixtures("frozen_afternoon")
async def test_epex_setup_failure_recovers_on_next_poll(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failing EPEX fetch at setup leaves the sensors unavailable until the next poll."""
    client = mock_engie_client.return_value
    client.async_get_epex_prices.side_effect = EngieBeCommunicationError("boom")
    await setup_dynamic_entry(hass, mock_config_entry, mock_engie_client)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert "EPEX prices unavailable at setup" in caplog.text
    assert "connection error" in caplog.text
    state = get_state(
        hass, entity_registry, Platform.SENSOR, EPEX_CURRENT_HOUR_UNIQUE_ID
    )
    assert state.state == STATE_UNAVAILABLE

    client.async_get_epex_prices.side_effect = build_epex_payload
    freezer.tick(EPEX_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert _current_hour_price(hass, entity_registry, BAN) == pytest.approx(0.16)


@pytest.mark.usefixtures("frozen_afternoon")
async def test_epex_setup_auth_error_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
) -> None:
    """Test an auth error on the EPEX fetch during setup starts reauth."""
    client = mock_engie_client.return_value
    client.async_get_energy_contracts.return_value = build_contracts(dynamic=True)
    client.async_get_epex_prices.side_effect = EngieBeAuthenticationError("boom")
    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id


@pytest.mark.usefixtures("frozen_afternoon")
async def test_epex_refresh_auth_error_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an auth error during a scheduled EPEX refresh starts reauth."""
    await setup_dynamic_entry(hass, mock_config_entry, mock_engie_client)
    assert not hass.config_entries.flow.async_progress()

    mock_engie_client.return_value.async_get_epex_prices.side_effect = (
        EngieBeAuthenticationError("boom")
    )
    await advance_time(hass, freezer, timedelta(days=1))

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id


async def test_epex_midnight_rollover_fetches_only_the_new_tomorrow(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that after midnight only the new tomorrow is fetched for both granularities."""
    freezer.move_to(datetime(2026, 10, 3, 21, 0, tzinfo=BRUSSELS_TIME_ZONE))
    await setup_dynamic_entry(hass, mock_config_entry, mock_engie_client)

    freezer.move_to(datetime(2026, 10, 4, 0, 30, tzinfo=BRUSSELS_TIME_ZONE))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    days = _fetched_epex_days(mock_engie_client.return_value)
    assert days.count(date(2026, 10, 4)) == 2
    assert days.count(date(2026, 10, 5)) == 2
    assert len(days) == 6
    get_state(hass, entity_registry, Platform.SENSOR, EPEX_LOW_TODAY_HOUR_UNIQUE_ID)
    binary_state = get_state(
        hass, entity_registry, Platform.BINARY_SENSOR, EPEX_TOMORROW_AVAILABLE_UNIQUE_ID
    )
    assert binary_state.state == STATE_ON


@pytest.mark.usefixtures("frozen_afternoon")
async def test_epex_fetches_stop_on_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test no EPEX prices are fetched after the entry unloads."""
    await setup_dynamic_entry(hass, mock_config_entry, mock_engie_client)
    client = mock_engie_client.return_value
    call_count = client.async_get_epex_prices.call_count
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    for _ in range(48):
        freezer.tick(timedelta(hours=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert client.async_get_epex_prices.call_count == call_count


@pytest.mark.usefixtures("frozen_afternoon")
async def test_no_epex_without_dynamic_household(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a fixed-tariff entry fetches no EPEX prices and has no EPEX entities."""
    await setup_entry(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_engie_client.return_value.async_get_epex_prices.assert_not_called()
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, EPEX_CURRENT_HOUR_UNIQUE_ID
        )
        is None
    )


def _unique_ids(
    entity_registry: er.EntityRegistry, mock_config_entry: MockConfigEntry, ban: str
) -> set[str]:
    """Return the unique IDs of the entities of one household."""
    return {
        entity_entry.unique_id
        for entity_entry in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
        if entity_entry.unique_id.startswith(f"{ban}_")
    }


async def _change_agreements(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
    relations: CustomerAccountRelations,
) -> None:
    """Let the next relations poll return the given agreements."""
    client.async_get_customer_account_relations.return_value = relations
    await advance_time(hass, freezer, RELATIONS_SCAN_INTERVAL)


async def test_new_agreement_adds_household(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an agreement that joins the account gets its device and entities without a reload."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)

    make_mocks_ban_aware(client)
    await _change_agreements(hass, freezer, client, build_relations(BAN, BAN_2))

    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, BAN_2), mock_config_entry.entry_id
    )
    assert {BAN_2_PRICE_UNIQUE_ID, BAN_2_PEAK_UNIQUE_ID} <= _unique_ids(
        entity_registry, mock_config_entry, BAN_2
    )
    assert float(
        get_state(hass, entity_registry, Platform.SENSOR, BAN_2_PRICE_UNIQUE_ID).state
    ) == pytest.approx(0.123456)


async def test_ended_agreement_removes_household(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an agreement that leaves the account loses its device, entities and polling."""
    client = mock_engie_client.return_value
    client.async_get_customer_account_relations.return_value = build_relations(
        BAN, BAN_2
    )
    await setup_entry(hass, mock_config_entry)

    await _change_agreements(hass, freezer, client, build_relations(BAN))
    client.async_get_prices.reset_mock()
    await advance_time(hass, freezer, PRICES_SCAN_INTERVAL)

    assert not device_registry.async_get_device_by_identifier(
        (DOMAIN, BAN_2), mock_config_entry.entry_id
    )
    assert not _unique_ids(entity_registry, mock_config_entry, BAN_2)
    assert _unique_ids(entity_registry, mock_config_entry, BAN)
    assert [call.args[0] for call in client.async_get_prices.call_args_list] == [BAN]


async def test_returning_agreement_gets_entities_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an agreement that leaves and comes back gets its entities again."""
    client = mock_engie_client.return_value
    client.async_get_customer_account_relations.return_value = build_relations(
        BAN, BAN_2
    )
    make_mocks_ban_aware(client)
    await setup_entry(hass, mock_config_entry)
    await _change_agreements(hass, freezer, client, build_relations(BAN))
    assert not _unique_ids(entity_registry, mock_config_entry, BAN_2)

    await _change_agreements(hass, freezer, client, build_relations(BAN, BAN_2))

    assert {BAN_2_PRICE_UNIQUE_ID, BAN_2_PEAK_UNIQUE_ID} <= _unique_ids(
        entity_registry, mock_config_entry, BAN_2
    )


@pytest.mark.parametrize(
    "relations_side_effect",
    [
        pytest.param(build_relations, id="no_agreements"),
        pytest.param(EngieBeCommunicationError("boom"), id="poll_failed"),
    ],
)
async def test_empty_or_failed_poll_keeps_households(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    relations_side_effect: Callable[[], CustomerAccountRelations] | Exception,
) -> None:
    """Test a poll that lists no agreements or fails keeps the households."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)
    unique_ids = _unique_ids(entity_registry, mock_config_entry, BAN)

    client.async_get_customer_account_relations.side_effect = relations_side_effect
    await advance_time(hass, freezer, RELATIONS_SCAN_INTERVAL)

    assert client.async_get_customer_account_relations.call_count == 2
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, BAN), mock_config_entry.entry_id
    )
    assert _unique_ids(entity_registry, mock_config_entry, BAN) == unique_ids


async def test_inactive_agreement_after_empty_poll_removes_household(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a household is removed once the account lists its agreement as inactive."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)
    await _change_agreements(hass, freezer, client, build_relations())

    await _change_agreements(
        hass, freezer, client, build_relations(inactive_bans=(BAN,))
    )

    assert not device_registry.async_get_device_by_identifier(
        (DOMAIN, BAN), mock_config_entry.entry_id
    )
    assert not _unique_ids(entity_registry, mock_config_entry, BAN)


async def test_poll_after_empty_setup_removes_stale_devices(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a poll that lists agreements removes the devices kept by a setup without any."""
    client = mock_engie_client.return_value
    mock_config_entry.add_to_hass(hass)
    for ban in (BAN, BAN_2):
        device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, ban)}
        )
    client.async_get_customer_account_relations.return_value = build_relations()
    await setup_entry(hass, mock_config_entry)

    await _change_agreements(hass, freezer, client, build_relations(BAN))

    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, BAN), mock_config_entry.entry_id
    )
    assert not device_registry.async_get_device_by_identifier(
        (DOMAIN, BAN_2), mock_config_entry.entry_id
    )


async def test_remove_device_of_tracked_household(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test removing a kept household by hand stops it, and it comes back when listed again."""
    assert await async_setup_component(hass, "config", {})
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)
    ws_client = await hass_ws_client(hass)
    await _change_agreements(hass, freezer, client, build_relations())
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, BAN), mock_config_entry.entry_id
    )
    assert device is not None

    response = await ws_client.remove_device(device.id)

    assert response["success"]
    assert not _unique_ids(entity_registry, mock_config_entry, BAN)

    await _change_agreements(hass, freezer, client, build_relations(BAN))

    assert OFFTAKE_TOTAL_HOURS_UNIQUE_ID in _unique_ids(
        entity_registry, mock_config_entry, BAN
    )


async def test_remove_device_waiting_for_lock_during_unload(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_access_token: str,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a removal that waits for the household lock through an unload is refused."""
    assert await async_setup_component(hass, "config", {})
    refresh_token = hass.auth.async_validate_access_token(hass_access_token)
    assert refresh_token is not None
    client = mock_engie_client.return_value
    client.async_get_energy_contracts.side_effect = EngieBeCommunicationError("boom")
    await setup_entry(hass, mock_config_entry)
    await _change_agreements(hass, freezer, client, build_relations())
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, BAN), mock_config_entry.entry_id
    )
    assert device is not None

    contracts = BlockedContracts()
    client.async_get_energy_contracts.side_effect = contracts.lookup
    freezer.tick(CONTRACTS_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await contracts.started.wait()
    ws_client = await hass_ws_client(
        hass, hass.auth.async_create_access_token(refresh_token)
    )

    await ws_client.send_json_auto_id(
        {
            "type": "config/device_registry/remove_config_entry",
            "config_entry_id": mock_config_entry.entry_id,
            "device_id": device.id,
        }
    )
    await ws_client.send_json_auto_id({"type": "ping"})
    assert (await ws_client.receive_json())["type"] == "pong"
    mock_config_entry.mock_state(hass, ConfigEntryState.UNLOAD_IN_PROGRESS)
    contracts.release.set()
    response = await ws_client.receive_json()
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_config_entry.mock_state(hass, ConfigEntryState.LOADED)

    assert not response["success"]
    assert response["error"]["message"] == NOT_LOADED_MESSAGE
    assert OFFTAKE_TOTAL_HOURS_UNIQUE_ID in _unique_ids(
        entity_registry, mock_config_entry, BAN
    )


@pytest.mark.usefixtures("frozen_afternoon")
async def test_new_dynamic_agreement_adds_epex_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a dynamic agreement that joins a fixed-tariff account starts the EPEX prices."""
    client = mock_engie_client.return_value
    client.async_get_energy_contracts.side_effect = lambda ban: build_contracts(
        dynamic=ban == BAN_2
    )
    await setup_entry(hass, mock_config_entry)
    client.async_get_epex_prices.assert_not_called()

    await _change_agreements(hass, freezer, client, build_relations(BAN, BAN_2))

    assert {
        BAN_2_EPEX_CURRENT_HOUR_UNIQUE_ID,
        BAN_2_EPEX_TOMORROW_AVAILABLE_UNIQUE_ID,
    } <= _unique_ids(entity_registry, mock_config_entry, BAN_2)
    assert EPEX_CURRENT_HOUR_UNIQUE_ID not in _unique_ids(
        entity_registry, mock_config_entry, BAN
    )
    assert _current_hour_price(hass, entity_registry, BAN_2) == pytest.approx(0.16)


@pytest.mark.usefixtures("frozen_afternoon")
async def test_dynamic_agreement_joining_later_refreshes_kept_epex(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a dynamic agreement that joins after the last one left gets fresh EPEX prices."""
    client = mock_engie_client.return_value
    await setup_dynamic_entry(hass, mock_config_entry, mock_engie_client)
    await _change_agreements(
        hass, freezer, client, build_relations(inactive_bans=(BAN,))
    )
    await advance_time(hass, freezer, timedelta(days=2))

    await _change_agreements(hass, freezer, client, build_relations(BAN_2))

    assert _current_hour_price(hass, entity_registry, BAN_2) == pytest.approx(0.17)


@pytest.mark.usefixtures("frozen_afternoon")
async def test_new_agreement_tariff_lookup_is_retried(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a new agreement whose tariff lookup fails gets its EPEX entities on a retry."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)
    make_mocks_ban_aware(client)
    client.async_get_energy_contracts.side_effect = contracts_failing_for(BAN_2)

    await _change_agreements(hass, freezer, client, build_relations(BAN, BAN_2))

    assert BAN_2_PRICE_UNIQUE_ID in _unique_ids(
        entity_registry, mock_config_entry, BAN_2
    )
    assert BAN_2_EPEX_CURRENT_HOUR_UNIQUE_ID not in _unique_ids(
        entity_registry, mock_config_entry, BAN_2
    )

    client.async_get_energy_contracts.side_effect = lambda _ban: build_contracts(
        dynamic=True
    )
    await advance_time(hass, freezer, CONTRACTS_RETRY_INTERVAL)

    assert BAN_2_EPEX_CURRENT_HOUR_UNIQUE_ID in _unique_ids(
        entity_registry, mock_config_entry, BAN_2
    )


async def test_new_agreement_auth_error_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an auth error during the tariff lookup of a new agreement starts reauth."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)
    client.async_get_energy_contracts.side_effect = EngieBeAuthenticationError("boom")

    await _change_agreements(hass, freezer, client, build_relations(BAN, BAN_2))

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert not device_registry.async_get_device_by_identifier(
        (DOMAIN, BAN_2), mock_config_entry.entry_id
    )


async def test_new_agreement_while_unloading_adds_no_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a new agreement whose lookup returns while the entry unloads adds no entities."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)
    contracts = BlockedContracts()
    client.async_get_energy_contracts.side_effect = contracts.lookup
    client.async_get_customer_account_relations.return_value = build_relations(
        BAN, BAN_2
    )
    freezer.tick(RELATIONS_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_config_entry.mock_state(hass, ConfigEntryState.UNLOAD_IN_PROGRESS)
    contracts.release.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_config_entry.mock_state(hass, ConfigEntryState.LOADED)

    assert not _unique_ids(entity_registry, mock_config_entry, BAN_2)


@pytest.mark.usefixtures("frozen_afternoon")
async def test_new_dynamic_agreement_epex_refresh_during_unload_adds_no_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a new dynamic agreement whose EPEX refresh returns during unload adds no entities."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)
    release_epex = asyncio.Event()
    epex_refresh_started = asyncio.Event()

    async def _slow_epex(
        start: datetime, end: datetime, *, granularity: EpexGranularity
    ) -> EpexPayload:
        epex_refresh_started.set()
        await release_epex.wait()
        return build_epex_payload(start, end, granularity)

    client.async_get_energy_contracts.return_value = build_contracts(dynamic=True)
    client.async_get_epex_prices.side_effect = _slow_epex
    client.async_get_customer_account_relations.return_value = build_relations(
        BAN, BAN_2
    )
    freezer.tick(RELATIONS_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await epex_refresh_started.wait()

    mock_config_entry.mock_state(hass, ConfigEntryState.UNLOAD_IN_PROGRESS)
    release_epex.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_config_entry.mock_state(hass, ConfigEntryState.LOADED)

    assert not _unique_ids(entity_registry, mock_config_entry, BAN_2)


@pytest.mark.usefixtures("frozen_afternoon")
async def test_new_agreement_joins_running_tariff_retry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a new agreement whose tariff lookup fails joins the retry that already runs."""
    client = mock_engie_client.return_value
    client.async_get_energy_contracts.side_effect = EngieBeCommunicationError("boom")
    await setup_entry(hass, mock_config_entry)
    await _change_agreements(hass, freezer, client, build_relations(BAN, BAN_2))
    client.async_get_energy_contracts.reset_mock()

    client.async_get_energy_contracts.side_effect = lambda _ban: build_contracts(
        dynamic=True
    )
    await advance_time(hass, freezer, CONTRACTS_RETRY_INTERVAL)

    assert sorted(
        call.args[0] for call in client.async_get_energy_contracts.call_args_list
    ) == [BAN, BAN_2]
    assert EPEX_CURRENT_HOUR_UNIQUE_ID in _unique_ids(
        entity_registry, mock_config_entry, BAN
    )
    assert BAN_2_EPEX_CURRENT_HOUR_UNIQUE_ID in _unique_ids(
        entity_registry, mock_config_entry, BAN_2
    )


@pytest.mark.usefixtures("frozen_afternoon")
async def test_tou_schedules_fetched_for_fixed_household(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
) -> None:
    """Test the ToU schedules are fetched once for a household classified as fixed."""
    await setup_entry(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_engie_client.return_value.async_get_tou_schedules.assert_called_once_with(BAN)


@pytest.mark.usefixtures("frozen_afternoon")
async def test_tou_schedules_not_fetched_while_tariff_pending(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
) -> None:
    """Test a household whose tariff is still unknown fetches no ToU schedules."""
    mock_engie_client.return_value.async_get_energy_contracts.side_effect = (
        EngieBeCommunicationError("boom")
    )
    await setup_entry(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_engie_client.return_value.async_get_tou_schedules.assert_not_called()


async def test_ended_agreement_stops_tou_fetches(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a removed household's ToU coordinator no longer fetches schedules."""
    client = mock_engie_client.return_value
    client.async_get_customer_account_relations.return_value = build_relations(
        BAN, BAN_2
    )
    await setup_entry(hass, mock_config_entry)

    await _change_agreements(hass, freezer, client, build_relations(BAN))
    client.async_get_tou_schedules.reset_mock()
    await advance_time(hass, freezer, TOU_SCAN_INTERVAL)

    assert [call.args[0] for call in client.async_get_tou_schedules.call_args_list] == [
        BAN
    ]


async def test_tou_fetch_failure_leaves_setup_healthy(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a ToU fetch failure at setup leaves the entry and the prices healthy."""
    mock_engie_client.return_value.async_get_tou_schedules.side_effect = (
        EngieBeCommunicationError("boom")
    )
    await setup_entry(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert "Error fetching" in caplog.text
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, OFFTAKE_TOTAL_HOURS_UNIQUE_ID
        )
        is not None
    )
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, OFFTAKE_SLOT_UNIQUE_ID
        )
        is None
    )


async def test_removal_during_tou_refresh_arms_no_boundary(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a ToU refresh that finishes after its household's removal arms no boundary."""
    freezer.move_to(datetime(2026, 10, 5, 14, 0, tzinfo=BRUSSELS_TIME_ZONE))
    client = mock_engie_client.return_value
    client.async_get_customer_account_relations.return_value = build_relations(
        BAN, BAN_2
    )
    await setup_entry(hass, mock_config_entry)
    client.async_get_customer_account_relations.return_value = build_relations(BAN)

    release_tou = asyncio.Event()
    tou_refreshes_started = asyncio.Barrier(3)
    household_removed = asyncio.Event()

    @callback
    def _device_removed(_event: Event[dr.EventDeviceRegistryUpdatedData]) -> None:
        household_removed.set()

    hass.bus.async_listen(
        dr.EVENT_DEVICE_REGISTRY_UPDATED,
        _device_removed,
        event_filter=callback(lambda data: data["action"] == "remove"),
    )

    async def _slow_tou(_ban: str) -> TouSchedulesResponse:
        await tou_refreshes_started.wait()
        await release_tou.wait()
        return build_tou_schedules()

    client.async_get_tou_schedules.side_effect = _slow_tou
    with patch(
        "homeassistant.components.engie_be.coordinator.async_track_point_in_time",
        wraps=async_track_point_in_time,
    ) as mock_track:
        freezer.tick(TOU_SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await tou_refreshes_started.wait()
        await household_removed.wait()
        armed_before_release = mock_track.call_count

        release_tou.set()
        await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_track.call_count == armed_before_release + 1


@pytest.mark.usefixtures("frozen_afternoon")
async def test_contracts_retry_resolving_fixed_and_dynamic(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test one retry that resolves a household to fixed and another to dynamic."""
    client = mock_engie_client.return_value
    client.async_get_customer_account_relations.return_value = build_relations(
        BAN, BAN_2
    )
    client.async_get_energy_contracts.side_effect = EngieBeCommunicationError("boom")
    await setup_entry(hass, mock_config_entry)

    client.async_get_energy_contracts.side_effect = lambda ban: build_contracts(
        dynamic=ban == BAN_2
    )
    await advance_time(hass, freezer, CONTRACTS_RETRY_INTERVAL + timedelta(seconds=30))

    ban_unique_ids = _unique_ids(entity_registry, mock_config_entry, BAN)
    ban_2_unique_ids = _unique_ids(entity_registry, mock_config_entry, BAN_2)
    assert OFFTAKE_SLOT_UNIQUE_ID in ban_unique_ids
    assert EPEX_CURRENT_HOUR_UNIQUE_ID not in ban_unique_ids
    assert BAN_2_EPEX_CURRENT_HOUR_UNIQUE_ID in ban_2_unique_ids
    assert not any(
        unique_id.endswith("_supplier_offtake") for unique_id in ban_2_unique_ids
    )
    client.async_get_tou_schedules.assert_called_once_with(BAN)


async def test_remove_ean_device_refused_when_parent_changed_during_fetch(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test removal is refused when a sync moves the EAN during the service points fetch."""
    assert await async_setup_component(hass, "config", {})
    client = mock_engie_client.return_value
    client.async_get_customer_account_relations.return_value = build_relations(
        BAN, BAN_2
    )
    make_mocks_ban_aware(client)
    await setup_entry(hass, mock_config_entry)

    ean_device = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, BAN_2_OFFTAKE_ONLY_EAN), mock_config_entry.entry_id
    )
    assert ean_device is not None
    original_parent_id = ean_device.parent_device_id

    fetch_started = asyncio.Event()
    fetch_release = asyncio.Event()
    call_count = 0

    async def _fetch(ban: str) -> MeteringServicePointsResponse:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            fetch_started.set()
            await fetch_release.wait()
            return build_service_points(ban, BAN_2_OFFTAKE_INJECTION_EAN)
        if ban == BAN:
            return build_service_points(
                ban, OFFTAKE_ONLY_EAN, OFFTAKE_INJECTION_EAN, BAN_2_OFFTAKE_ONLY_EAN
            )
        return build_service_points(ban, BAN_2_OFFTAKE_INJECTION_EAN)

    client.async_get_service_points.side_effect = _fetch

    removal_task = asyncio.create_task(
        _async_remove_ean_device(hass, mock_config_entry, ean_device)
    )
    await fetch_started.wait()

    await _async_sync_households(hass, mock_config_entry)

    moved = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, BAN_2_OFFTAKE_ONLY_EAN), mock_config_entry.entry_id
    )
    assert moved is not None
    assert moved.parent_device_id != original_parent_id

    fetch_release.set()
    with pytest.raises(HomeAssistantError):
        await removal_task

    still_there = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, BAN_2_OFFTAKE_ONLY_EAN), mock_config_entry.entry_id
    )
    assert still_there is not None


async def test_ean_device_changed_does_not_clear_live_sensor_tracking(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test firing ean_device_changed for an EAN with live sensors adds no duplicates."""
    await setup_entry(hass, mock_config_entry)

    entries_before = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    count_before = len(entries_before)
    assert count_before > 0

    runtime_data = mock_config_entry.runtime_data
    runtime_data.async_notify_ean_device_changed(OFFTAKE_ONLY_EAN)
    await hass.async_block_till_done()

    entries_after = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert len(entries_after) == count_before
    unique_ids = [entry.unique_id for entry in entries_after]
    assert len(unique_ids) == len(set(unique_ids))


async def test_ean_move_between_households_recreates_sensors_under_new_ban(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test sensors follow an EAN moving between households and back."""
    client = mock_engie_client.return_value
    client.async_get_customer_account_relations.return_value = build_relations(
        BAN, BAN_2
    )
    make_mocks_ban_aware(client)
    await setup_entry(hass, mock_config_entry)

    moved_unique_id = f"{BAN_2}_{BAN_2_OFFTAKE_ONLY_EAN}_offtake_TOTAL_HOURS"
    entity_id = entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, moved_unique_id
    )
    assert entity_id is not None

    def _moved_to_ban(ban: str) -> MeteringServicePointsResponse:
        if ban == BAN:
            return build_service_points(
                ban, OFFTAKE_ONLY_EAN, OFFTAKE_INJECTION_EAN, BAN_2_OFFTAKE_ONLY_EAN
            )
        return build_service_points(ban, BAN_2_OFFTAKE_INJECTION_EAN)

    def _prices_moved_to_ban(ban: str) -> PricesResponse:
        if ban == BAN_2:
            return PricesResponse(
                items=tuple(
                    item
                    for item in build_prices(BAN_2).items
                    if item.ean != BAN_2_OFFTAKE_ONLY_EAN
                )
            )
        prices = build_prices(ban)
        moved_item = next(
            item
            for item in build_prices(BAN_2).items
            if item.ean == BAN_2_OFFTAKE_ONLY_EAN
        )
        return PricesResponse(items=(*prices.items, moved_item))

    client.async_get_service_points.side_effect = _moved_to_ban
    client.async_get_prices.side_effect = _prices_moved_to_ban
    await advance_time(hass, freezer, RELATIONS_SCAN_INTERVAL)

    new_unique_id = f"{BAN}_{BAN_2_OFFTAKE_ONLY_EAN}_offtake_TOTAL_HOURS"
    entity_id = entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, new_unique_id
    )
    assert entity_id is not None
    assert (
        entity_registry.async_get_entity_id(Platform.SENSOR, DOMAIN, moved_unique_id)
        is None
    )

    client.async_get_service_points.side_effect = build_service_points
    client.async_get_prices.side_effect = build_prices
    await advance_time(hass, freezer, RELATIONS_SCAN_INTERVAL)

    entity_id = entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, moved_unique_id
    )
    assert entity_id is not None
    assert (
        entity_registry.async_get_entity_id(Platform.SENSOR, DOMAIN, new_unique_id)
        is None
    )
