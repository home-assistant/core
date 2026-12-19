"""Component providing support for Reolink siren entities."""

from dataclasses import dataclass
from typing import Any, override

from homeassistant.components.siren import (
    SirenEntity,
    SirenEntityDescription,
    SirenEntityFeature,
    SirenServiceArgument,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import (
    ReolinkChannelCoordinatorEntity,
    ReolinkChannelEntityDescription,
    ReolinkHostCoordinatorEntity,
    ReolinkHostEntityDescription,
)
from .util import ReolinkConfigEntry, ReolinkData, raise_translated_error

PARALLEL_UPDATES = 0


@dataclass(frozen=True)
class ReolinkSirenEntityDescription(
    SirenEntityDescription, ReolinkChannelEntityDescription
):
    """A class that describes siren entities."""


@dataclass(frozen=True)
class ReolinkHostSirenEntityDescription(
    SirenEntityDescription, ReolinkHostEntityDescription
):
    """A class that describes siren entities."""


SIREN_ENTITIES = (
    ReolinkSirenEntityDescription(
        key="siren",
        cmd_id=547,
        translation_key="siren",
        supported=lambda api, ch, sub: api.supported(ch, "siren_play", sub),
    ),
)

HOST_SIREN_ENTITIES = (
    ReolinkHostSirenEntityDescription(
        key="siren",
        translation_key="siren",
        supported=lambda api: api.supported(None, "siren_play"),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ReolinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a Reolink siren entities."""
    reolink_data: ReolinkData = config_entry.runtime_data

    entities: list[SirenEntity] = [
        ReolinkSirenEntity(reolink_data, channel, sub_channel, entity_description)
        for entity_description in SIREN_ENTITIES
        for channel in reolink_data.host.api.channels
        for sub_channel in reolink_data.host.api.sub_channels(channel)
        if entity_description.supported(reolink_data.host.api, channel, sub_channel)
    ]
    entities.extend(
        ReolinkHostSirenEntity(reolink_data, entity_description)
        for entity_description in HOST_SIREN_ENTITIES
        if entity_description.supported(reolink_data.host.api)
    )
    async_add_entities(entities)


class ReolinkSirenEntity(ReolinkChannelCoordinatorEntity, SirenEntity):
    """Base siren entity class for Reolink IP cameras."""

    _attr_supported_features = (
        SirenEntityFeature.TURN_ON
        | SirenEntityFeature.TURN_OFF
        | SirenEntityFeature.DURATION
        | SirenEntityFeature.VOLUME_SET
    )
    entity_description: ReolinkSirenEntityDescription

    def __init__(
        self,
        reolink_data: ReolinkData,
        channel: int,
        sub_channel: int | None,
        entity_description: ReolinkSirenEntityDescription,
    ) -> None:
        """Initialize Reolink siren entity."""
        self.entity_description = entity_description
        super().__init__(reolink_data, channel, sub_channel)

    @property
    @override
    def is_on(self) -> bool | None:
        """State of the siren."""
        return self._host.api.baichuan.siren_state(self._channel)

    @raise_translated_error
    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on the siren."""
        if (volume := kwargs.get(SirenServiceArgument.VOLUME_LEVEL)) is not None:
            await self._host.api.set_volume(self._channel, int(volume * 100))
        duration = kwargs.get(SirenServiceArgument.DURATION)
        await self._host.api.set_siren(self._channel, True, duration)

    @raise_translated_error
    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the siren."""
        await self._host.api.set_siren(self._channel, False, None)


class ReolinkHostSirenEntity(ReolinkHostCoordinatorEntity, SirenEntity):
    """Base siren class for Reolink hub/NVR."""

    _attr_supported_features = (
        SirenEntityFeature.TURN_ON | SirenEntityFeature.VOLUME_SET
    )
    entity_description: ReolinkHostSirenEntityDescription

    def __init__(
        self,
        reolink_data: ReolinkData,
        entity_description: ReolinkHostSirenEntityDescription,
    ) -> None:
        """Initialize Reolink host siren."""
        self.entity_description = entity_description
        super().__init__(reolink_data)

    @raise_translated_error
    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on the siren."""
        if (volume := kwargs.get(SirenServiceArgument.VOLUME_LEVEL)) is not None:
            await self._host.api.set_hub_audio(alarm_volume=int(volume * 100))
        else:
            await self._host.api.set_siren()
