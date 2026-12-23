"""Base entity for the Bambu Lab integration."""

from collections.abc import Awaitable, Callable, Coroutine
from functools import wraps
from typing import Any, Concatenate, override

from aiobambulab import (
    Ams,
    AmsTray,
    BambuLabClient,
    BambuLabError,
    ExternalSpool,
    ExtruderPosition,
    Filament,
    PrinterFeature,
    RackSlot,
)

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import ChildDeviceInfo, DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN


def command[_EntityT: BambuLabEntity, **_P](
    func: Callable[Concatenate[_EntityT, _P], Awaitable[None]],
) -> Callable[Concatenate[_EntityT, _P], Coroutine[Any, Any, None]]:
    """Raise a Home Assistant error when a command cannot be sent."""

    @wraps(func)
    async def wrapper(self: _EntityT, *args: _P.args, **kwargs: _P.kwargs) -> None:
        try:
            await func(self, *args, **kwargs)
        except BambuLabError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_error",
            ) from err

    return wrapper


def printer_device_info(client: BambuLabClient) -> DeviceInfo:
    """Return the device of the printer."""
    return DeviceInfo(
        identifiers={(DOMAIN, client.serial)},
        manufacturer="Bambu Lab",
        model=client.info.model_name,
        serial_number=client.serial,
        sw_version=client.info.firmware_version,
        hw_version=client.info.hardware_version,
    )


class BambuLabEntity(Entity):
    """Base class for the entities of a Bambu Lab printer."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, client: BambuLabClient) -> None:
        """Initialize the entity."""
        self._client = client
        self._attr_device_info = printer_device_info(client)

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the printer once the entity is added."""
        await super().async_added_to_hass()
        self.async_on_remove(self._client.add_listener(self.async_write_ha_state))

    @override
    @property
    def available(self) -> bool:
        """Return whether the printer is available."""
        return super().available and self._client.available


class BambuLabAmsEntity(BambuLabEntity):
    """Base class for the entities of an AMS of a Bambu Lab printer."""

    def __init__(
        self, client: BambuLabClient, printer_device_id: str, ams: Ams
    ) -> None:
        """Initialize the entity."""
        super().__init__(client)
        self._ams_id = ams.id
        info = client.info.ams.get(ams.id)
        self._ams_key = (info and info.serial) or f"{client.serial}_ams_{ams.id}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._ams_key)},
            manufacturer="Bambu Lab",
            model=ams.model.value if ams.model else None,
            name=ams.label,
            serial_number=info.serial if info else None,
            sw_version=info.firmware_version if info else None,
            hw_version=info.hardware_version if info else None,
            via_device_id=printer_device_id,
        )

    @property
    def _ams(self) -> Ams:
        """Return the state of the AMS."""
        return self._client.state.ams[self._ams_id]

    @override
    @property
    def available(self) -> bool:
        """Return whether the printer is available and still has the AMS."""
        return super().available and self._ams_id in self._client.state.ams


class BambuLabAmsSlotEntity(BambuLabAmsEntity):
    """Base class for the entities of a slot of an AMS of a Bambu Lab printer."""

    def __init__(
        self,
        client: BambuLabClient,
        printer_device_id: str,
        ams: Ams,
        tray_id: int,
        key: str,
    ) -> None:
        """Initialize the entity."""
        super().__init__(client, printer_device_id, ams)
        self._tray_id = tray_id
        number = tray_id + 1
        self._slot_key = f"{self._ams_key}_slot_{number}"
        self._attr_translation_key = key if len(ams.trays) > 1 else f"single_{key}"
        self._attr_translation_placeholders = {"slot": str(number)}

    @property
    def _tray(self) -> AmsTray:
        """Return the state of the slot."""
        return self._ams.trays[self._tray_id]

    @property
    def _filament(self) -> Filament | None:
        """Return the filament in the slot, or None if the slot is empty."""
        return self._tray.filament

    @override
    @property
    def available(self) -> bool:
        """Return whether the printer is available and the AMS still has the slot."""
        return super().available and self._tray_id in self._ams.trays


class BambuLabLoadedFilamentEntity(BambuLabEntity):
    """Base class for the entities of the filament that is loaded in an extruder."""

    def __init__(
        self, client: BambuLabClient, position: ExtruderPosition, key: str
    ) -> None:
        """Initialize the entity."""
        super().__init__(client)
        self._position = position
        self._attr_translation_key = key
        self._attr_unique_id = f"{client.serial}_{key}"

    @property
    def _loaded(self) -> bool:
        """Return whether a filament is loaded in the extruder."""
        extruder = self._client.state.extruders.get(self._position)
        return extruder is not None and extruder.filament_source is not None

    @property
    def _filament(self) -> Filament | None:
        """Return the filament in the extruder, or None if the printer tells none."""
        return self._client.state.loaded_filament(self._position)


class BambuLabExternalSpoolEntity(BambuLabEntity):
    """Base class for the entities of an external spool of a Bambu Lab printer."""

    def __init__(
        self,
        client: BambuLabClient,
        printer_device_id: str,
        position: ExtruderPosition,
    ) -> None:
        """Initialize the entity."""
        super().__init__(client)
        self._position = position
        key = (
            f"{position}_external_spool"
            if len(client.state.extruders) > 1
            else "external_spool"
        )
        self._spool_key = f"{client.serial}_{key}"
        self._attr_device_info = ChildDeviceInfo(
            identifiers={(DOMAIN, self._spool_key)},
            parent_device_id=printer_device_id,
            translation_key=key,
        )

    @property
    def _spool(self) -> ExternalSpool:
        """Return the state of the spool."""
        return self._client.state.external_spools[self._position]

    @override
    @property
    def available(self) -> bool:
        """Return whether the printer is available and reports the spool."""
        return (
            super().available and self._position in self._client.state.external_spools
        )


class BambuLabRackEntity(BambuLabEntity):
    """Base class for the entities of the rack of a Bambu Lab printer."""

    def __init__(self, client: BambuLabClient, printer_device_id: str) -> None:
        """Initialize the entity."""
        super().__init__(client)
        self._changes_tools = PrinterFeature.TOOL_CHANGER in client.features
        self._rack_key = f"{client.serial}_rack"
        self._attr_device_info = ChildDeviceInfo(
            identifiers={(DOMAIN, self._rack_key)},
            parent_device_id=printer_device_id,
            translation_key="tool_rack" if self._changes_tools else "hotend_rack",
        )

    @override
    @property
    def available(self) -> bool:
        """Return whether the printer is available and reports its rack."""
        return super().available and bool(self._client.state.nozzle_rack)


class BambuLabRackSlotEntity(BambuLabRackEntity):
    """Base class for the entities of a slot of the rack of a Bambu Lab printer."""

    def __init__(
        self, client: BambuLabClient, printer_device_id: str, number: int
    ) -> None:
        """Initialize the entity."""
        super().__init__(client, printer_device_id)
        self._number = number

    @property
    def _slot(self) -> RackSlot:
        """Return the state of the slot."""
        return self._client.state.nozzle_rack[self._number]

    @override
    @property
    def available(self) -> bool:
        """Return whether the printer is available and the rack still has the slot."""
        return super().available and self._number in self._client.state.nozzle_rack
