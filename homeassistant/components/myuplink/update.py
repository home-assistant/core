"""Update entity for myUplink."""

from typing import override

from homeassistant.components.update import (
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import MyUplinkConfigEntry, MyUplinkDataCoordinator
from .entity import MyUplinkEntity, async_add_device_entities

# The coordinator fetches the data, so there is no limit on updates
PARALLEL_UPDATES = 0

UPDATE_DESCRIPTION = UpdateEntityDescription(
    key="update",
    device_class=UpdateDeviceClass.FIRMWARE,
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MyUplinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up update entity."""
    coordinator = config_entry.runtime_data

    async_add_device_entities(
        config_entry,
        async_add_entities,
        lambda device_ids: (
            MyUplinkDeviceUpdate(
                coordinator=coordinator,
                device_id=device_id,
                entity_description=UPDATE_DESCRIPTION,
                unique_id_suffix="upd",
            )
            for device_id in coordinator.data.devices
            if device_id in device_ids
        ),
    )


class MyUplinkDeviceUpdate(MyUplinkEntity, UpdateEntity):
    """Representation of a myUplink device update entity."""

    def __init__(
        self,
        coordinator: MyUplinkDataCoordinator,
        device_id: str,
        entity_description: UpdateEntityDescription,
        unique_id_suffix: str,
    ) -> None:
        """Initialize the update entity."""
        super().__init__(
            coordinator=coordinator,
            device_id=device_id,
            unique_id_suffix=unique_id_suffix,
        )

        self.entity_description = entity_description

    @property
    @override
    def installed_version(self) -> str | None:
        """Return installed_version."""
        return self.coordinator.data.devices[self.device_id].firmwareCurrent

    @property
    @override
    def latest_version(self) -> str | None:
        """Return latest_version."""
        return self.coordinator.data.devices[self.device_id].firmwareDesired
