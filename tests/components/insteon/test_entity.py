"""Tests for the Insteon base entity."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, patch

from pyinsteon.address import Address
from pyinsteon.constants import ResponseStatus
from pyinsteon.device_types.ipdb import ClimateControl_Thermostat
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components import insteon
from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateService,
    ClimateServiceArgument,
)
from homeassistant.components.insteon import (
    DOMAIN,
    entity as insteon_entity,
    services as insteon_services,
    utils as insteon_utils,
)
from homeassistant.components.insteon.climate import HUMIDITY_HIGH, HUMIDITY_LOW
from homeassistant.components.insteon.entity import InsteonEntity
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .const import MOCK_USER_INPUT_PLM
from .mock_devices import MockDevices

THERMOSTAT_ADDRESS = "66.66.66"


class _MockDevicesWithThermostat(MockDevices):
    """Mock devices including a thermostat."""

    async def async_load(self, *args: Any, **kwargs: Any) -> None:
        """Load the mock devices and a thermostat."""
        await super().async_load(*args, **kwargs)
        address = Address(THERMOSTAT_ADDRESS)
        thermostat = ClimateControl_Thermostat(
            address, 0x05, 0x0B, 0x00, "Device 66.66.66", "6"
        )
        thermostat.aldb.async_load = AsyncMock()
        thermostat.async_read_op_flags = AsyncMock(return_value=ResponseStatus.SUCCESS)
        self._devices[address] = thermostat


devices = _MockDevicesWithThermostat()


@pytest.fixture(autouse=True)
def patch_setup_and_devices() -> Generator[None]:
    """Patch the Insteon setup process and devices."""
    with (
        patch.object(insteon, "async_connect", new=mock_connection),
        patch.object(insteon, "async_close"),
        patch.object(insteon, "devices", devices),
        patch.object(insteon_utils, "devices", devices),
        patch.object(insteon_entity, "devices", devices),
        patch.object(insteon_services, "devices", devices),
    ):
        yield


async def mock_connection(*args: Any, **kwargs: Any) -> bool:
    """Return a successful connection."""
    return True


@pytest.mark.parametrize(
    ("platform", "address", "old_entity_id", "new_entity_id"),
    [
        pytest.param(
            Platform.LOCK,
            "55.55.55",
            "lock.device_55_55_55_55_55_55",
            "lock.renamed",
            id="lock",
        ),
        pytest.param(
            Platform.CLIMATE,
            THERMOSTAT_ADDRESS,
            "climate.device_66_66_66_66_66_66_group_1",
            "climate.renamed",
            id="climate",
        ),
    ],
)
@pytest.mark.parametrize(
    "service", ["load_all_link_database", "print_all_link_database"]
)
async def test_aldb_services_after_entity_id_change(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    platform: Platform,
    address: str,
    old_entity_id: str,
    new_entity_id: str,
    service: str,
) -> None:
    """Test the ALDB services target the new entity_id after a rename."""
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_INPUT_PLM)
    config_entry.add_to_hass(hass)
    with patch("homeassistant.components.insteon.INSTEON_PLATFORMS", (platform,)):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    with patch.object(
        InsteonEntity,
        "async_will_remove_from_hass",
        autospec=True,
        side_effect=InsteonEntity.async_will_remove_from_hass,
    ) as mock_will_remove:
        entity_registry.async_update_entity(old_entity_id, new_entity_id=new_entity_id)
        await hass.async_block_till_done()

    # The entity_id is changed in place, the entity is not removed and re-added
    mock_will_remove.assert_not_called()

    try:
        with patch.object(insteon_entity, "print_aldb_to_log") as mock_print:
            await hass.services.async_call(
                DOMAIN, service, {"entity_id": old_entity_id}, blocking=True
            )
            await hass.async_block_till_done()
            mock_print.assert_not_called()

            await hass.services.async_call(
                DOMAIN, service, {"entity_id": new_entity_id}, blocking=True
            )
            await hass.async_block_till_done()
            mock_print.assert_called_once_with(devices[address].aldb)
    finally:
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()


async def test_climate_set_temperature_range_failures(hass: HomeAssistant) -> None:
    """Test failed climate range setpoint writes raise HomeAssistantError."""
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_INPUT_PLM)
    config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.insteon.INSTEON_PLATFORMS",
        (Platform.CLIMATE,),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    thermostat = devices[THERMOSTAT_ADDRESS]
    service_data = {
        TargetKey.ENTITY_ID: "climate.device_66_66_66_66_66_66_group_1",
        ClimateServiceArgument.TARGET_TEMP_LOW: 20,
        ClimateServiceArgument.TARGET_TEMP_HIGH: 24,
    }

    try:
        with (
            patch.object(
                thermostat,
                "async_set_heat_set_point",
                AsyncMock(return_value=ResponseStatus.DEVICE_UNRESPONSIVE),
            ) as mock_heat,
            patch.object(
                thermostat,
                "async_set_cool_set_point",
                AsyncMock(return_value=ResponseStatus.SUCCESS),
            ) as mock_cool,
            pytest.raises(HomeAssistantError) as err,
        ):
            await hass.services.async_call(
                CLIMATE_DOMAIN,
                ClimateService.SET_TEMPERATURE,
                service_data,
                blocking=True,
            )
        assert err.value.translation_domain == DOMAIN
        assert err.value.translation_key == "command_failed"
        mock_heat.assert_awaited_once()
        mock_cool.assert_awaited_once()

        with (
            patch.object(
                thermostat,
                "async_set_heat_set_point",
                AsyncMock(return_value=ResponseStatus.SUCCESS),
            ) as mock_heat,
            patch.object(
                thermostat,
                "async_set_cool_set_point",
                AsyncMock(return_value=ResponseStatus.DEVICE_UNRESPONSIVE),
            ) as mock_cool,
            pytest.raises(HomeAssistantError) as err,
        ):
            await hass.services.async_call(
                CLIMATE_DOMAIN,
                ClimateService.SET_TEMPERATURE,
                service_data,
                blocking=True,
            )
        assert err.value.translation_domain == DOMAIN
        assert err.value.translation_key == "command_failed"
        mock_heat.assert_awaited_once()
        mock_cool.assert_awaited_once()

        thermostat.groups[HUMIDITY_LOW].set_value(40)
        thermostat.groups[HUMIDITY_HIGH].set_value(60)
        humidity_data = {
            TargetKey.ENTITY_ID: "climate.device_66_66_66_66_66_66_group_1",
            ClimateServiceArgument.HUMIDITY: 55,
        }

        with (
            patch.object(
                thermostat,
                "async_set_humidity_low_set_point",
                AsyncMock(return_value=ResponseStatus.DEVICE_UNRESPONSIVE),
            ) as mock_low,
            patch.object(
                thermostat,
                "async_set_humidity_high_set_point",
                AsyncMock(return_value=ResponseStatus.SUCCESS),
            ) as mock_high,
            pytest.raises(HomeAssistantError) as err,
        ):
            await hass.services.async_call(
                CLIMATE_DOMAIN,
                ClimateService.SET_HUMIDITY,
                humidity_data,
                blocking=True,
            )
        assert err.value.translation_domain == DOMAIN
        assert err.value.translation_key == "command_failed"
        mock_low.assert_awaited_once()
        mock_high.assert_awaited_once()

        with (
            patch.object(
                thermostat,
                "async_set_humidity_low_set_point",
                AsyncMock(return_value=ResponseStatus.SUCCESS),
            ) as mock_low,
            patch.object(
                thermostat,
                "async_set_humidity_high_set_point",
                AsyncMock(return_value=ResponseStatus.DEVICE_UNRESPONSIVE),
            ) as mock_high,
            pytest.raises(HomeAssistantError) as err,
        ):
            await hass.services.async_call(
                CLIMATE_DOMAIN,
                ClimateService.SET_HUMIDITY,
                humidity_data,
                blocking=True,
            )
        assert err.value.translation_domain == DOMAIN
        assert err.value.translation_key == "command_failed"
        mock_low.assert_awaited_once()
        mock_high.assert_awaited_once()
    finally:
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()
