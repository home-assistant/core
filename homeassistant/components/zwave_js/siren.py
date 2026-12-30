"""Support for Z-Wave controls using the siren platform."""

from dataclasses import dataclass
from typing import Any, override

from zwave_js_server.const.command_class.sound_switch import ToneID
from zwave_js_server.model.driver import Driver

from homeassistant.components.siren import (
    DOMAIN as SIREN_DOMAIN,
    SirenEntity,
    SirenEntityDescription,
    SirenEntityFeature,
    SirenServiceArgument,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN, SIREN_TONE_SCHEMA
from .entity import (
    ZWaveBaseEntity,
    ZwaveDiscoveryInfo,
    ZWaveEntityDescription,
    ZWaveNameSource,
)
from .models import ZWaveDiscoverySchema, ZwaveJSConfigEntry

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class ZWaveSirenEntityDescription(SirenEntityDescription, ZWaveEntityDescription):
    """Describe a Z-Wave siren entity."""


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ZwaveJSConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Z-Wave Siren entity from Config Entry."""
    client = config_entry.runtime_data.client

    @callback
    def async_add_siren(info: ZwaveDiscoveryInfo) -> None:
        """Add Z-Wave siren entity."""
        driver = client.driver
        assert driver is not None  # Driver is ready before platforms are loaded.
        entities: list[ZWaveBaseEntity] = [
            info.entity_class(config_entry, driver, info)
        ]
        async_add_entities(entities)

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            f"{DOMAIN}_{config_entry.entry_id}_add_{SIREN_DOMAIN}",
            async_add_siren,
        )
    )


class ZwaveSirenEntity(ZWaveBaseEntity, SirenEntity):
    """Representation of a Z-Wave siren entity."""

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: ZwaveDiscoveryInfo,
    ) -> None:
        """Initialize a ZwaveSirenEntity entity."""
        super().__init__(config_entry, driver, info)
        # Entity class attributes
        self._attr_available_tones = {
            int(state_id): val
            for state_id, val in self.info.primary_value.metadata.states.items()
        }
        self._attr_supported_features = (
            SirenEntityFeature.TURN_ON
            | SirenEntityFeature.TURN_OFF
            | SirenEntityFeature.VOLUME_SET
        )
        if self._attr_available_tones:
            self._attr_supported_features |= SirenEntityFeature.TONES

    @property
    @override
    def is_on(self) -> bool | None:
        """Return whether device is on."""
        if self.info.primary_value.value is None:
            return None
        return bool(self.info.primary_value.value)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the device on."""
        tone_id: int | None = kwargs.get(SirenServiceArgument.TONE)
        options = {}
        if (volume := kwargs.get(SirenServiceArgument.VOLUME_LEVEL)) is not None:
            options["volume"] = round(volume * 100)
        # Play the default tone if a tone isn't provided
        if tone_id is None:
            await self._async_set_value(
                self.info.primary_value, ToneID.DEFAULT, options
            )
            return

        await self._async_set_value(self.info.primary_value, tone_id, options)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the device off."""
        await self._async_set_value(self.info.primary_value, ToneID.OFF)


DISCOVERY_SCHEMAS: list[ZWaveDiscoverySchema] = [
    ZWaveDiscoverySchema(
        platform=Platform.SIREN,
        primary_value=SIREN_TONE_SCHEMA,
        entity_description=ZWaveSirenEntityDescription(
            key="siren", name_source=ZWaveNameSource.VALUE_LABEL
        ),
        entity_class=ZwaveSirenEntity,
    ),
]
