"""The Nibe Heat Pump integration."""

from nibe.connection import Connection
from nibe.connection.modbus import Modbus
from nibe.connection.nibegw import NibeGW, ProductInfo
from nibe.exceptions import AddressInUseException, ModbusUrlException
from nibe.heatpump import HeatPump, Model

from homeassistant.const import (
    CONF_IP_ADDRESS,
    CONF_MODEL,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryError,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_CONNECTION_TYPE,
    CONF_CONNECTION_TYPE_MODBUS,
    CONF_CONNECTION_TYPE_NIBEGW,
    CONF_LISTENING_PORT,
    CONF_MODBUS_UNIT,
    CONF_MODBUS_URL,
    CONF_REMOTE_READ_PORT,
    CONF_REMOTE_WRITE_PORT,
    CONF_WORD_SWAP,
    DOMAIN,
)
from .coordinator import CoilCoordinator, NibeHeatpumpConfigEntry
from .http import LogSetView

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.DATE,
    Platform.IMAGE,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.WATER_HEATER,
]
COIL_READ_RETRIES = 5


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Nibe Heat Pump integration."""
    hass.http.register_view(LogSetView)
    return True


async def async_setup_entry(
    hass: HomeAssistant, entry: NibeHeatpumpConfigEntry
) -> None:
    """Set up Nibe Heat Pump from a config entry."""

    heatpump = HeatPump(Model[entry.data[CONF_MODEL]])
    heatpump.word_swap = entry.data.get(CONF_WORD_SWAP, True)
    await heatpump.initialize()

    connection: Connection
    connection_type = entry.data[CONF_CONNECTION_TYPE]

    if connection_type == CONF_CONNECTION_TYPE_NIBEGW:
        connection = NibeGW(
            heatpump,
            entry.data[CONF_IP_ADDRESS],
            entry.data[CONF_REMOTE_READ_PORT],
            entry.data[CONF_REMOTE_WRITE_PORT],
            listening_port=entry.data[CONF_LISTENING_PORT],
        )
    elif connection_type == CONF_CONNECTION_TYPE_MODBUS:
        try:
            connection = Modbus(
                heatpump, entry.data[CONF_MODBUS_URL], entry.data[CONF_MODBUS_UNIT]
            )
        except ModbusUrlException as err:
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="modbus_url_invalid",
                translation_placeholders={"url": entry.data[CONF_MODBUS_URL]},
            ) from err
    else:
        raise HomeAssistantError(f"Connection type {connection_type} is not supported.")

    try:
        await connection.start()
    except AddressInUseException as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="address_in_use",
            translation_placeholders={
                "port": str(entry.data.get(CONF_LISTENING_PORT, ""))
            },
        ) from err

    assert heatpump.model

    async def _async_stop(_):
        await connection.stop()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop)
    )

    coordinator = CoilCoordinator(hass, entry, heatpump, connection)

    entry.runtime_data = coordinator

    reg = dr.async_get(hass)
    device_entry = reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.unique_id or entry.entry_id)},
        manufacturer="NIBE Energy Systems",
        name=heatpump.model.name,
    )

    def _on_product_info(product_info: ProductInfo):
        reg.async_update_device(
            device_id=device_entry.id,
            model=product_info.model,
            sw_version=str(product_info.firmware_version),
        )

    if hasattr(connection, "PRODUCT_INFO_EVENT") and hasattr(connection, "subscribe"):
        connection.subscribe(connection.PRODUCT_INFO_EVENT, _on_product_info)
    else:
        reg.async_update_device(device_id=device_entry.id, model=heatpump.model.name)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Trigger a refresh again now that all platforms have registered
    entry.async_create_background_task(
        hass, coordinator.async_refresh(), "NIBE initial refresh"
    )


async def async_unload_entry(
    hass: HomeAssistant, entry: NibeHeatpumpConfigEntry
) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
