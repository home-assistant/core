"""Representation of Z-Wave buttons."""

from dataclasses import dataclass
from typing import override

from zwave_js_server.const import CommandClass
from zwave_js_server.const.command_class.meter import (
    RESET_PROPERTY as RESET_METER_PROPERTY,
)
from zwave_js_server.model.driver import Driver

from homeassistant.components.button import (
    DOMAIN as BUTTON_DOMAIN,
    ButtonEntity,
    ButtonEntityDescription,
)
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .entity import (
    ZWaveBaseEntity,
    ZwaveDiscoveryInfo,
    ZWaveEntityDescription,
    ZWaveNameSource,
    ZWaveNodeBaseEntity,
    ZWaveNodeDiscoveryInfo,
)
from .models import (
    ValueType,
    ZWaveDiscoverySchema,
    ZwaveJSConfigEntry,
    ZWaveNodeDiscoverySchema,
    ZWaveValueDiscoverySchema,
)

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class ZWaveButtonEntityDescription(ButtonEntityDescription, ZWaveEntityDescription):
    """Describe a Z-Wave button entity."""


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ZwaveJSConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Z-Wave button from config entry."""
    client = config_entry.runtime_data.client

    @callback
    def async_add_button(info: ZwaveDiscoveryInfo) -> None:
        """Add Z-Wave Button."""
        driver = client.driver
        assert driver is not None  # Driver is ready before platforms are loaded.
        entities: list[ZWaveBaseEntity] = [
            info.entity_class(config_entry, driver, info)
        ]
        async_add_entities(entities)

    @callback
    def async_add_node_button(info: ZWaveNodeDiscoveryInfo) -> None:
        """Add Z-Wave node button."""
        driver = client.driver
        assert driver is not None  # Driver is ready before platforms are loaded.
        async_add_entities([info.entity_class(config_entry, driver, info)])

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            f"{DOMAIN}_{config_entry.entry_id}_add_node_{BUTTON_DOMAIN}",
            async_add_node_button,
        )
    )

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            f"{DOMAIN}_{config_entry.entry_id}_add_{BUTTON_DOMAIN}",
            async_add_button,
        )
    )


class ZwaveBooleanNodeButton(ZWaveBaseEntity, ButtonEntity):
    """Representation of a ZWave button entity for a boolean value."""

    @override
    async def async_press(self) -> None:
        """Press the button."""
        await self._async_set_value(self.info.primary_value, True)


class ZWaveNodePingButton(ZWaveNodeBaseEntity, ButtonEntity):
    """Representation of a ping button entity."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "ping"

    @override
    async def async_press(self) -> None:
        """Press the button."""
        self.hass.async_create_task(self.node.async_ping())


class ZWaveNotificationIdleButton(ZWaveBaseEntity, ButtonEntity):
    """Button to idle Notification CC values."""

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: ZwaveDiscoveryInfo,
    ) -> None:
        """Initialize a ZWaveNotificationIdleButton entity."""
        super().__init__(config_entry, driver, info)
        primary_value = self.info.primary_value
        self._attr_translation_placeholders = {
            "name": self._add_endpoint_suffix(
                " ".join(
                    part
                    for part in (
                        primary_value.property_name,
                        primary_value.property_key_name,
                    )
                    if part
                )
            )
        }
        self._attr_unique_id = f"{self._attr_unique_id}.notification_idle"

    @override
    async def async_press(self) -> None:
        """Press the button."""
        await self.info.node.async_manually_idle_notification_value(
            self.info.primary_value
        )


DISCOVERY_SCHEMAS: list[ZWaveDiscoverySchema] = [
    # Indicator CC
    ZWaveDiscoverySchema(
        platform=Platform.BUTTON,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.INDICATOR},
            type={ValueType.BOOLEAN},
            readable=False,
            writeable=True,
        ),
        entity_description=ZWaveButtonEntityDescription(
            key="indicator",
            entity_category=EntityCategory.CONFIG,
            name_source=ZWaveNameSource.VALUE_LABEL,
        ),
        entity_class=ZwaveBooleanNodeButton,
    ),
    # Notification CC idle
    ZWaveDiscoverySchema(
        platform=Platform.BUTTON,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.NOTIFICATION},
            type={ValueType.NUMBER},
            any_available_states={(0, "idle")},
        ),
        allow_multi=True,
        entity_description=ButtonEntityDescription(
            key="notification_idle",
            translation_key="notification_idle",
            entity_category=EntityCategory.CONFIG,
            entity_registry_enabled_default=False,
        ),
        entity_class=ZWaveNotificationIdleButton,
    ),
    # Meter CC reset
    ZWaveDiscoverySchema(
        platform=Platform.BUTTON,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.METER},
            property={RESET_METER_PROPERTY},
            type={ValueType.BOOLEAN},
        ),
        entity_description=ZWaveButtonEntityDescription(
            key="meter_reset",
            entity_category=EntityCategory.CONFIG,
            name_source=ZWaveNameSource.VALUE_LABEL,
        ),
        entity_class=ZwaveBooleanNodeButton,
    ),
]

NODE_DISCOVERY_SCHEMAS: list[ZWaveNodeDiscoverySchema] = [
    ZWaveNodeDiscoverySchema(
        platform=Platform.BUTTON,
        entity_class=ZWaveNodePingButton,
        unique_id_suffix="ping",
        is_controller_node=False,
    ),
]
