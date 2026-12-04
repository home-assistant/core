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

from homeassistant.components.forecast import NumericForecastProviderEntity
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry, ConfigFlow
from homeassistant.const import Platform, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

TEST_DOMAIN = "test"
SENSOR_ENTITY_ID = "sensor.temperature"
OTHER_SENSOR_ENTITY_ID = "sensor.humidity"
TOTAL_SENSOR_ENTITY_ID = "sensor.energy"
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


class MockProvider(NumericForecastProviderEntity):
    """Mock forecast provider."""

    def __init__(self, name: str) -> None:
        """Initialize the provider."""
        self._attr_name = name
        self._attr_unique_id = name.lower()
        self.subscription_events: list[tuple[str, str]] = []

    @override
    def _async_subscription_started(self, target_registry_id: str) -> None:
        self.subscription_events.append(("started", target_registry_id))

    @override
    def _async_subscription_ended(self, target_registry_id: str) -> None:
        self.subscription_events.append(("ended", target_registry_id))


@pytest.fixture
def config_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Return the config entry owning the sensors and the providers."""
    entry = MockConfigEntry(domain=TEST_DOMAIN)
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def provider() -> MockProvider:
    """Return the primary provider."""
    return MockProvider("Provider")


@pytest.fixture
def other_provider() -> MockProvider:
    """Return a second provider."""
    return MockProvider("Other provider")


@pytest.fixture
def platforms() -> list[Platform]:
    """Return the platforms to set up."""
    return [Platform.SENSOR, Platform.FORECAST]


@pytest.fixture(autouse=True)
async def init_components(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    provider: MockProvider,
    other_provider: MockProvider,
    platforms: list[Platform],
) -> None:
    """Set up a config entry with sensors and forecast providers."""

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
        async_add_entities(
            [
                MockSensor(
                    "Temperature",
                    SensorDeviceClass.TEMPERATURE,
                    UnitOfTemperature.CELSIUS,
                ),
                MockSensor("Humidity", SensorDeviceClass.HUMIDITY, "%"),
                MockSensor(
                    "Energy",
                    SensorDeviceClass.ENERGY,
                    "kWh",
                    SensorStateClass.TOTAL_INCREASING,
                ),
            ]
        )

    async def async_setup_providers(
        hass: HomeAssistant,
        entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        async_add_entities([provider, other_provider])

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
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()


@pytest.fixture
def target_registry_id(
    entity_registry: er.EntityRegistry, provider: MockProvider
) -> str:
    """Return the registry id of the temperature sensor, a target of the provider."""
    registry_id = entity_registry.entities[SENSOR_ENTITY_ID].id
    provider.async_add_target(registry_id)
    return registry_id
