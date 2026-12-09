"""Test helpers for the Forecast integration."""

from typing import override

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockModule,
    MockPlatform,
    mock_config_flow,
    mock_integration,
    mock_platform,
)

from homeassistant.components.forecast import (
    ForecastProviderEntity,
    ForecastSeries,
    NoForecastError,
)
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry, ConfigFlow
from homeassistant.const import Platform, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

TEST_DOMAIN = "test"
SENSOR_ENTITY_ID = "sensor.temperature"
OTHER_SENSOR_ENTITY_ID = "sensor.humidity"
TOTAL_SENSOR_ENTITY_ID = "sensor.energy"
ALIAS_UNIT_SENSOR_ENTITY_ID = "sensor.reactive_power"
OTHER_ENTRY_SENSOR_ENTITY_ID = "sensor.outdoor_temperature"
PROVIDER_ENTITY_ID = "forecast.provider"
OTHER_PROVIDER_ENTITY_ID = "forecast.other_provider"


class MockSensor(SensorEntity):
    """Mock sensor."""

    def __init__(
        self,
        name: str,
        device_class: SensorDeviceClass,
        unit: str,
        state_class: SensorStateClass = SensorStateClass.MEASUREMENT,
    ) -> None:
        """Initialize the sensor."""
        self._attr_name = name
        self._attr_unique_id = name.lower()
        self._attr_device_class = device_class
        self._attr_native_unit_of_measurement = unit
        self._attr_state_class = state_class
        self._attr_native_value = 20


class MockProvider(ForecastProviderEntity):
    """Mock forecast provider, with its series by the unique ID of the sensor."""

    def __init__(self, name: str = "Provider") -> None:
        """Initialize the provider."""
        self._attr_name = name
        self._attr_unique_id = name.lower()
        self.forecasts: dict[str, ForecastSeries | None] = {}

    @callback
    @override
    def has_forecast(self, target: er.RegistryEntry) -> bool:
        return target.unique_id in self.forecasts

    @override
    async def async_get_forecast(self, target: er.RegistryEntry) -> ForecastSeries:
        if (series := self.forecasts.get(target.unique_id)) is None:
            raise NoForecastError(target.entity_id)
        return series


@pytest.fixture
def config_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Return the config entry owning the provider and its sensors."""
    entry = MockConfigEntry(domain=TEST_DOMAIN)
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def other_config_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Return a config entry owning a sensor and no provider."""
    entry = MockConfigEntry(domain=TEST_DOMAIN)
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def provider() -> MockProvider:
    """Return the provider."""
    return MockProvider()


@pytest.fixture
def other_provider() -> MockProvider:
    """Return a second provider of the same config entry, forecasting nothing."""
    return MockProvider("Other provider")


@pytest.fixture(autouse=True)
async def init_components(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    other_config_entry: MockConfigEntry,
    provider: MockProvider,
    other_provider: MockProvider,
) -> None:
    """Set up the config entries with their sensors and the provider."""
    platforms = [Platform.SENSOR, Platform.FORECAST]
    entities: dict[str, dict[str, list[Entity]]] = {
        config_entry.entry_id: {
            Platform.SENSOR: [
                MockSensor(
                    "Temperature",
                    SensorDeviceClass.TEMPERATURE,
                    UnitOfTemperature.CELSIUS,
                ),
                MockSensor("Humidity", SensorDeviceClass.HUMIDITY, "%"),
                MockSensor("Reactive power", SensorDeviceClass.REACTIVE_POWER, "VAr"),
                MockSensor(
                    "Energy",
                    SensorDeviceClass.ENERGY,
                    "kWh",
                    SensorStateClass.TOTAL_INCREASING,
                ),
            ],
            Platform.FORECAST: [provider, other_provider],
        },
        other_config_entry.entry_id: {
            Platform.SENSOR: [
                MockSensor(
                    "Outdoor temperature",
                    SensorDeviceClass.TEMPERATURE,
                    UnitOfTemperature.CELSIUS,
                ),
            ],
            Platform.FORECAST: [],
        },
    }

    async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
        await hass.config_entries.async_forward_entry_setups(entry, platforms)

    async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
        await hass.config_entries.async_unload_platforms_or_raise(entry, platforms)

    mock_integration(
        hass,
        MockModule(
            TEST_DOMAIN,
            async_setup_entry=async_setup_entry,
            async_unload_entry=async_unload_entry,
        ),
    )

    async def async_setup_sensors(
        hass: HomeAssistant,
        entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        async_add_entities(entities[entry.entry_id][Platform.SENSOR])

    async def async_setup_providers(
        hass: HomeAssistant,
        entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        async_add_entities(entities[entry.entry_id][Platform.FORECAST])

    mock_platform(
        hass,
        f"{TEST_DOMAIN}.{Platform.SENSOR}",
        MockPlatform(async_setup_entry=async_setup_sensors),
    )
    mock_platform(
        hass,
        f"{TEST_DOMAIN}.{Platform.FORECAST}",
        MockPlatform(async_setup_entry=async_setup_providers),
    )
    mock_platform(hass, f"{TEST_DOMAIN}.config_flow")

    with mock_config_flow(TEST_DOMAIN, ConfigFlow):
        # Sets up every config entry of the domain
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
