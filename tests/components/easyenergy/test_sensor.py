"""Tests for the sensors provided by the easyEnergy integration."""

from datetime import date, timedelta
from unittest.mock import MagicMock

from easyenergy import EasyEnergyNoDataError, Electricity, Gas
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_load_json_object_fixture,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.easyenergy.const import DOMAIN
from homeassistant.components.homeassistant import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    HomeAssistantService,
)
from homeassistant.components.sensor import SensorEntityCapabilityAttribute
from homeassistant.const import (
    STATE_UNKNOWN,
    CommonServiceArgument,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util


@pytest.mark.freeze_time("2026-04-19 13:00:00+00:00")
async def test_energy_usage_today(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    init_integration: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the easyEnergy - Energy usage sensors."""
    entry_id = init_integration.entry_id

    await snapshot_platform(hass, entity_registry, snapshot, entry_id)

    entry = entity_registry.async_get(
        "sensor.energy_market_price_usage_time_of_highest_price_today"
    )
    assert entry
    assert entry.device_id
    device_entry = device_registry.async_get(entry.device_id)
    assert device_entry
    assert device_entry.identifiers == {(DOMAIN, f"{entry_id}_today_energy_usage")}
    assert device_entry.manufacturer == "easyEnergy"
    assert device_entry.name == "Energy market price - Usage"
    assert device_entry.entry_type is dr.DeviceEntryType.SERVICE
    assert not device_entry.model
    assert not device_entry.sw_version


@pytest.mark.freeze_time("2026-04-19 13:00:00+00:00")
async def test_energy_return_today(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    init_integration: MockConfigEntry,
) -> None:
    """Test the easyEnergy - Energy return sensors."""
    entry_id = init_integration.entry_id

    entry = entity_registry.async_get(
        "sensor.energy_market_price_return_time_of_highest_price_today"
    )
    assert entry
    assert entry.device_id
    device_entry = device_registry.async_get(entry.device_id)
    assert device_entry
    assert device_entry.identifiers == {(DOMAIN, f"{entry_id}_today_energy_return")}
    assert device_entry.manufacturer == "easyEnergy"
    assert device_entry.name == "Energy market price - Return"
    assert device_entry.entry_type is dr.DeviceEntryType.SERVICE
    assert not device_entry.model
    assert not device_entry.sw_version


@pytest.mark.freeze_time("2026-04-19 10:00:00+00:00")
async def test_gas_today(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    init_integration: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the easyEnergy - Gas sensors."""
    entry_id = init_integration.entry_id

    await snapshot_platform(hass, entity_registry, snapshot, entry_id)

    entry = entity_registry.async_get("sensor.gas_market_price_current_hour")
    assert entry
    assert entry.device_id
    device_entry = device_registry.async_get(entry.device_id)
    assert device_entry
    assert device_entry.identifiers == {(DOMAIN, f"{entry_id}_today_gas")}
    assert device_entry.manufacturer == "easyEnergy"
    assert device_entry.name == "Gas market price"
    assert device_entry.entry_type is dr.DeviceEntryType.SERVICE
    assert not device_entry.model
    assert not device_entry.sw_version


@pytest.mark.freeze_time("2026-04-19 13:00:00+00:00")
async def test_no_gas_today(
    hass: HomeAssistant, mock_easyenergy: MagicMock, init_integration: MockConfigEntry
) -> None:
    """Test the easyEnergy - No gas data available."""
    await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})

    mock_easyenergy.gas_prices.side_effect = EasyEnergyNoDataError

    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: "sensor.gas_market_price_current_hour"},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.gas_market_price_current_hour")
    assert state
    assert state.state == STATE_UNKNOWN


@pytest.mark.freeze_time("2026-04-19 00:00:00+00:00")
@pytest.mark.parametrize(
    ("minutes", "granularity"),
    [
        pytest.param(60, "hour", id="hourly"),
        pytest.param(15, "quarter", id="quarter-hourly"),
    ],
)
@pytest.mark.parametrize(
    ("entity_id", "expected_state"),
    [
        pytest.param(
            "sensor.energy_market_price_usage_periods_priced_equal_or_lower_than_current_today",
            "3",
            id="usage",
        ),
        pytest.param(
            "sensor.energy_market_price_return_periods_priced_equal_or_higher_than_current_today",
            "2",
            id="return",
        ),
    ],
)
async def test_price_period_counts(
    hass: HomeAssistant,
    mock_easyenergy: MagicMock,
    mock_config_entry: MockConfigEntry,
    minutes: int,
    granularity: str,
    entity_id: str,
    expected_state: str,
) -> None:
    """Test inclusive counts for distinct usage and return prices at any interval size."""
    data = await async_load_json_object_fixture(hass, "today_energy.json", DOMAIN)
    start = dt_util.utcnow()
    interval = timedelta(minutes=minutes)
    prices = [
        {
            **data["prices"][0],
            "from": (start + index * interval).isoformat(),
            "until": (start + (index + 1) * interval).isoformat(),
            "granularity": granularity,
            "priceIncVat": usage_price,
            "invoicePrice": return_price,
        }
        for index, (usage_price, return_price) in enumerate(
            [(0.2, 0.3), (-0.1, 0.1), (0.2, 0.3), (0.4, 0.2)]
        )
    ]
    mock_easyenergy.energy_prices.return_value = Electricity.from_dict(
        prices, price_key="priceIncVat", return_price_key="invoicePrice"
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected_state
    assert EntityStateAttribute.UNIT_OF_MEASUREMENT not in state.attributes
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes
    assert SensorEntityCapabilityAttribute.STATE_CLASS not in state.attributes


@pytest.mark.freeze_time("2026-04-19 23:30:00+02:00")
async def test_next_hour_prices_across_midnight(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_easyenergy: MagicMock
) -> None:
    """Use tomorrow's first prices without changing today's prices."""
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    data = await async_load_json_object_fixture(hass, "today_energy.json", DOMAIN)
    tomorrow = Electricity.from_dict(
        [
            {
                **data["prices"][0],
                "from": "2026-04-20T00:00:00+02:00",
                "until": "2026-04-20T01:00:00+02:00",
                "priceIncVat": 0.0,
                "invoicePrice": -0.02,
            }
        ],
        price_key="priceIncVat",
        return_price_key="invoicePrice",
    )
    mock_easyenergy.energy_prices.side_effect = [
        mock_easyenergy.energy_prices.return_value,
        tomorrow,
    ]
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.is_state(
        "sensor.energy_market_price_usage_current_hour", "0.13467"
    )
    assert hass.states.is_state("sensor.gas_market_price_current_hour", "0.6169")
    assert hass.states.is_state("sensor.energy_market_price_usage_next_hour", "0.0")
    assert hass.states.is_state("sensor.energy_market_price_return_next_hour", "-0.02")
    assert hass.states.is_state("sensor.gas_market_price_next_hour", "0.57862")
    mock_easyenergy.gas_prices.assert_awaited_once_with(
        start_date=date(2026, 4, 19), end_date=date(2026, 4, 20)
    )


@pytest.mark.freeze_time("2026-04-19 23:30:00+02:00")
async def test_missing_next_hour_prices(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_easyenergy: MagicMock
) -> None:
    """Leave next hour unknown when tomorrow's prices are unpublished."""
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    mock_easyenergy.energy_prices.side_effect = [
        mock_easyenergy.energy_prices.return_value,
        EasyEnergyNoDataError,
    ]
    gas = await async_load_json_object_fixture(hass, "today_gas.json", DOMAIN)
    mock_easyenergy.gas_prices.return_value = Gas.from_dict(
        gas["prices"][:1], price_key="priceIncVat"
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.is_state(
        "sensor.energy_market_price_usage_next_hour", STATE_UNKNOWN
    )
    assert hass.states.is_state(
        "sensor.energy_market_price_return_next_hour", STATE_UNKNOWN
    )
    assert hass.states.is_state("sensor.gas_market_price_next_hour", STATE_UNKNOWN)
