"""Shared coordinator entity for iZone."""

from collections.abc import Awaitable
from typing import override

import pizone

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import IZoneCoordinator


def controller_device_info(controller: pizone.Controller) -> DeviceInfo:
    """Return the device info for a controller."""
    return DeviceInfo(
        identifiers={(DOMAIN, controller.device_uid)},
        manufacturer="IZone",
        model=controller.sys_type,
        name=f"iZone Controller {controller.device_uid}",
    )


def zone_device_info(coordinator: IZoneCoordinator, zone: pizone.Zone) -> DeviceInfo:
    """Return the device info for a zone, linked via its controller device."""
    uid = coordinator.controller.device_uid
    return DeviceInfo(
        identifiers={(DOMAIN, uid, zone.index)},  # type:ignore[arg-type]
        manufacturer="IZone",
        model=zone.type.name.title(),
        name=zone.name.title(),
        via_device_id=dr.async_get_device_id_by_identifier(
            coordinator.hass,
            (DOMAIN, uid),
            config_entry_id=coordinator.config_entry.entry_id,
        ),
    )


class IZoneCoordinatorEntity(CoordinatorEntity[IZoneCoordinator]):
    """Coordinator entity with soft-fault availability and command helper."""

    _attr_has_entity_name = True

    @property
    def controller(self) -> pizone.Controller:
        """Return the pizone controller owned by the entry coordinator."""
        return self.coordinator.controller

    @property
    @override
    def available(self) -> bool:
        """Return True when the last refresh succeeded and the ASH is reachable."""
        return super().available and self.controller.connected

    async def _async_run_and_update(self, coro: Awaitable[None]) -> None:
        """Run a controller/zone command and push local state to the coordinator.

        Rejected commands stay available and raise HomeAssistantError. Transport
        failures mark the coordinator unavailable and also raise HomeAssistantError
        so multi-step service calls stop. A successful command would clear that
        failed flag via async_set_updated_data, but service calls skip unavailable
        entities, so recovery in practice is a later successful coordinator refresh.
        """
        try:
            await coro
        except pizone.ControllerCommandError as ex:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_rejected",
                translation_placeholders={
                    "uid": self.controller.device_uid,
                    "error": str(ex),
                },
            ) from ex
        except pizone.DeviceReconfigurationError as ex:
            self.coordinator.async_schedule_reconfigure_reload()
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="system_reconfigured",
            ) from ex
        except ConnectionError as ex:
            self.coordinator.async_set_update_error(ex)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="unable_to_connect",
                translation_placeholders={"uid": self.controller.device_uid},
            ) from ex
        else:
            self.coordinator.async_set_updated_data(self.controller)


class IZoneZoneEntity(IZoneCoordinatorEntity):
    """Entity described by an entity description for one zone."""

    def __init__(
        self,
        coordinator: IZoneCoordinator,
        description: EntityDescription,
        zone: pizone.Zone,
    ) -> None:
        """Initialize the entity for *zone*."""
        super().__init__(coordinator)
        self.entity_description = description
        self._zone = zone
        self._attr_unique_id = (
            f"{coordinator.controller.device_uid}_z{zone.index + 1}_{description.key}"
        )
        self._attr_device_info = zone_device_info(coordinator, zone)
