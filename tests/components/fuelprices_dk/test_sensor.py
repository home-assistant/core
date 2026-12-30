"""Test sensor platform for Fuelprices.dk."""

import logging
from unittest.mock import AsyncMock, patch

from aiohttp import ClientConnectionError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_json_array_fixture,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.fuelprices_dk.const import (
    DOMAIN,
    SUBENTRY_TYPE_CHARGING_STATION,
)
from homeassistant.components.sensor import SensorEntityCapabilityAttribute
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import client_error, setup_integration


async def test_sensors(
    hass: HomeAssistant,
    mock_braendstofpriser: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the sensor entities."""
    with patch("homeassistant.components.fuelprices_dk.PLATFORMS", ["sensor"]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_sensor_updates(
    hass: HomeAssistant,
    mock_braendstofpriser: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the sensor updates when the coordinator refreshes."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("sensor.aarhus_c_blyfri95").state == "14.29"

    mock_braendstofpriser.get_prices_bulk.return_value[0]["prices"]["Blyfri95"] = (
        "15.99"
    )

    freezer.tick(3600)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.aarhus_c_blyfri95").state == "15.99"


async def test_missing_product_price_recovers(
    hass: HomeAssistant,
    mock_braendstofpriser: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a missing product price is unknown until the price returns."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("sensor.aarhus_c_blyfri95").state == "14.29"

    prices = mock_braendstofpriser.get_prices_bulk.return_value[0]["prices"]
    del prices["Blyfri95"]

    freezer.tick(3600)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.aarhus_c_blyfri95").state == STATE_UNKNOWN
    assert hass.states.get("sensor.aarhus_c_diesel").state == "12.99"

    prices["Blyfri95"] = "15.99"
    freezer.tick(3600)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.aarhus_c_blyfri95").state == "15.99"


async def test_sensor_ignores_non_numeric_price(
    hass: HomeAssistant,
    mock_braendstofpriser: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a sensor reports unknown when the API returns a non-numeric price."""
    await setup_integration(hass, mock_config_entry)

    mock_braendstofpriser.get_prices_bulk.return_value[0]["prices"]["Blyfri95"] = "n/a"

    freezer.tick(3600)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.aarhus_c_blyfri95").state == STATE_UNKNOWN


@pytest.mark.parametrize("mock_config_entry", [2], indirect=True)
async def test_bulk_updates(
    hass: HomeAssistant,
    mock_braendstofpriser: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test all stations share one update and retain their entity identities."""
    data = await async_load_json_array_fixture(hass, "bulk_prices.json", DOMAIN)
    mock_braendstofpriser.get_prices_bulk.return_value = data
    await setup_integration(hass, mock_config_entry)

    mock_braendstofpriser.get_prices_bulk.assert_awaited_once_with([1234, 4321])
    mock_braendstofpriser.get_prices.assert_not_called()
    assert hass.states.get("sensor.aarhus_c_blyfri95").state == "14.29"
    assert hass.states.get("sensor.aarhus_n_blyfri95").state == "15.29"
    first, second = mock_config_entry.subentries.values()
    entity = entity_registry.async_get("sensor.aarhus_c_blyfri95")
    assert entity.unique_id == "1234_price_blyfri95"
    assert entity.config_subentry_id == first.subentry_id
    entity = entity_registry.async_get("sensor.aarhus_n_blyfri95")
    assert entity.unique_id == "4321_price_blyfri95"
    assert entity.config_subentry_id == second.subentry_id

    mock_braendstofpriser.get_prices_bulk.reset_mock()
    data[0]["prices"]["Blyfri95"] = "16.29"
    data[1]["prices"]["Blyfri95"] = "17.29"
    freezer.tick(3600)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_braendstofpriser.get_prices_bulk.assert_awaited_once_with([1234, 4321])
    assert hass.states.get("sensor.aarhus_c_blyfri95").state == "16.29"
    assert hass.states.get("sensor.aarhus_n_blyfri95").state == "17.29"


async def test_mixed_station_prices(
    hass: HomeAssistant,
    mock_braendstofpriser: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test mixed station categories and charging price unit updates."""
    charging = await async_load_json_array_fixture(hass, "charging_prices.json", DOMAIN)
    mock_braendstofpriser.get_prices_bulk.return_value.extend(charging)
    charging_station = charging[0]["station"]
    mock_config_entry.add_to_hass(hass)
    existing_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        config_subentry_id=next(iter(mock_config_entry.subentries)),
        identifiers={(DOMAIN, "1234")},
        entry_type=dr.DeviceEntryType.SERVICE,
        name="Aarhus C",
        model="Aarhus C",
    )
    charging_subentry = ConfigSubentry(
        subentry_type=SUBENTRY_TYPE_CHARGING_STATION,
        title="Test Charging - Aarhus Charging",
        unique_id="Test Charging_5678",
        data={"company": "Test Charging", "station": charging_station},
    )
    hass.config_entries.async_add_subentry(mock_config_entry, charging_subentry)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_braendstofpriser.get_prices_bulk.assert_awaited_once_with([1234, 5678])
    fuel = hass.states.get("sensor.aarhus_c_blyfri95")
    assert fuel.state == "14.29"
    assert fuel.attributes[ATTR_UNIT_OF_MEASUREMENT] == "DKK/L"
    charging_price = hass.states.get("sensor.aarhus_charging_dc")
    assert charging_price.state == "3.49"
    assert charging_price.attributes[ATTR_UNIT_OF_MEASUREMENT] == "DKK/kWh"
    start_fee = hass.states.get("sensor.aarhus_charging_start_fee")
    assert start_fee.state == "5.0"
    assert start_fee.attributes[ATTR_UNIT_OF_MEASUREMENT] == "DKK"

    fuel_device = device_registry.async_get(existing_device.id)
    assert fuel_device is not None
    assert fuel_device.name == existing_device.name
    assert fuel_device.model == "Fuel station"
    charging_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, str(charging_station["id"])), mock_config_entry.entry_id
    )
    assert charging_device is not None
    assert charging_device.model == "Charging station"

    charging[0]["prices"]["DC"] = "4.29"
    charging[0]["price_units"]["DC"] = "DKK/min"
    freezer.tick(3600)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    updated_price = hass.states.get(charging_price.entity_id)
    assert updated_price.state == "4.29"
    assert updated_price.attributes[ATTR_UNIT_OF_MEASUREMENT] == "DKK/min"
    assert SensorEntityCapabilityAttribute.STATE_CLASS not in updated_price.attributes


@pytest.mark.parametrize("mock_config_entry", [2], indirect=True)
@pytest.mark.parametrize(
    "unavailable_stations",
    [
        pytest.param([], id="omitted"),
        pytest.param(
            [
                {
                    "station": {"id": 1234, "name": "Aarhus C"},
                    "inactive": True,
                    "prices": {},
                }
            ],
            id="inactive",
        ),
    ],
)
async def test_unavailable_station_recovers(
    hass: HomeAssistant,
    mock_braendstofpriser: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    unavailable_stations: list[dict[str, object]],
) -> None:
    """Test an unavailable station does not affect other stations and can recover."""
    data = await async_load_json_array_fixture(hass, "bulk_prices.json", DOMAIN)
    mock_braendstofpriser.get_prices_bulk.return_value = data
    await setup_integration(hass, mock_config_entry)

    data[1]["prices"]["Blyfri95"] = "16.29"
    mock_braendstofpriser.get_prices_bulk.return_value = [
        *unavailable_stations,
        data[1],
    ]
    freezer.tick(3600)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.aarhus_c_blyfri95").state == STATE_UNAVAILABLE
    assert hass.states.get("sensor.aarhus_n_blyfri95").state == "16.29"

    mock_braendstofpriser.get_prices_bulk.return_value = data
    freezer.tick(3600)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.aarhus_c_blyfri95").state == "14.29"
    assert (
        len(
            er.async_entries_for_config_entry(
                entity_registry, mock_config_entry.entry_id
            )
        )
        == 6
    )


@pytest.mark.parametrize("mock_config_entry", [2], indirect=True)
async def test_station_missing_at_setup(
    hass: HomeAssistant,
    mock_braendstofpriser: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test sensors are added when a station first appears in an update."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get("sensor.aarhus_n_blyfri95") is None

    mock_braendstofpriser.get_prices_bulk.return_value = (
        await async_load_json_array_fixture(hass, "bulk_prices.json", DOMAIN)
    )
    freezer.tick(3600)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.aarhus_n_blyfri95").state == "15.29"


@pytest.mark.parametrize("mock_config_entry", [2], indirect=True)
@pytest.mark.parametrize(
    "error",
    [
        pytest.param(client_error(500), id="server_error"),
        pytest.param(client_error(429), id="rate_limit"),
        pytest.param(ClientConnectionError("Connection failed"), id="connection"),
        pytest.param(TimeoutError(), id="timeout"),
    ],
)
async def test_failed_update_recovers(
    hass: HomeAssistant,
    mock_braendstofpriser: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
) -> None:
    """Test a failed bulk request marks all stations unavailable until recovery."""
    mock_braendstofpriser.get_prices_bulk.return_value = (
        await async_load_json_array_fixture(hass, "bulk_prices.json", DOMAIN)
    )
    await setup_integration(hass, mock_config_entry)
    logger = "homeassistant.components.fuelprices_dk.coordinator"
    caplog.set_level(logging.INFO, logger=logger)
    caplog.clear()

    mock_braendstofpriser.get_prices_bulk.side_effect = error
    freezer.tick(3600)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.aarhus_c_blyfri95").state == STATE_UNAVAILABLE
    assert hass.states.get("sensor.aarhus_n_blyfri95").state == STATE_UNAVAILABLE

    outage_logs = [record for record in caplog.records if record.name == logger]
    assert len(outage_logs) == 1
    assert outage_logs[0].levelno == logging.INFO
    assert "is unavailable" in outage_logs[0].getMessage()
    caplog.clear()

    freezer.tick(3600)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert not [record for record in caplog.records if record.name == logger]

    mock_braendstofpriser.get_prices_bulk.side_effect = None
    freezer.tick(3600)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.aarhus_c_blyfri95").state == "14.29"
    assert hass.states.get("sensor.aarhus_n_blyfri95").state == "15.29"
    assert [record for record in caplog.record_tuples if record[0] == logger] == [
        (logger, logging.INFO, f"Fetching {DOMAIN} data recovered")
    ]


@pytest.mark.parametrize("mock_config_entry", [2], indirect=True)
async def test_invalid_api_key_starts_reauth(
    hass: HomeAssistant,
    mock_braendstofpriser: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an invalid key starts one reauth flow and stops polling."""
    mock_braendstofpriser.get_prices_bulk.return_value = (
        await async_load_json_array_fixture(hass, "bulk_prices.json", DOMAIN)
    )
    await setup_integration(hass, mock_config_entry)

    mock_braendstofpriser.get_prices_bulk.side_effect = client_error(401)
    freezer.tick(3600)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id
    assert hass.states.get("sensor.aarhus_c_blyfri95").state == STATE_UNAVAILABLE
    assert hass.states.get("sensor.aarhus_n_blyfri95").state == STATE_UNAVAILABLE

    mock_braendstofpriser.get_prices_bulk.reset_mock()
    freezer.tick(3600)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_braendstofpriser.get_prices_bulk.assert_not_called()
