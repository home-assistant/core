"""Select entity for myUplink."""

from typing import cast, override

from aiohttp import ClientError
from myuplink import DevicePoint

from homeassistant.components.select import SelectEntity
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import MyUplinkConfigEntry, MyUplinkDataCoordinator
from .entity import MyUplinkEntity, async_add_device_entities
from .helpers import find_matching_platform, skip_entity

# Send one command at a time to the API
PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MyUplinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up myUplink select."""
    coordinator: MyUplinkDataCoordinator = config_entry.runtime_data

    def _entities_for_devices(device_ids: set[str]) -> list[SelectEntity]:
        entities: list[SelectEntity] = []
        # Setup device point select entities
        for device_id, point_data in coordinator.data.points.items():
            if device_id not in device_ids:
                continue
            for point_id, device_point in point_data.items():
                if skip_entity(device_point.category, device_point):
                    continue
                if find_matching_platform(device_point, None) == Platform.SELECT:
                    entities.append(
                        MyUplinkSelect(
                            coordinator=coordinator,
                            device_id=device_id,
                            device_point=device_point,
                            unique_id_suffix=point_id,
                        )
                    )
        return entities

    async_add_device_entities(config_entry, async_add_entities, _entities_for_devices)


class MyUplinkSelect(MyUplinkEntity, SelectEntity):
    """Representation of a myUplink select entity."""

    def __init__(
        self,
        coordinator: MyUplinkDataCoordinator,
        device_id: str,
        device_point: DevicePoint,
        unique_id_suffix: str,
    ) -> None:
        """Initialize the select."""
        super().__init__(
            coordinator=coordinator,
            device_id=device_id,
            unique_id_suffix=unique_id_suffix,
        )

        # Internal properties
        self.point_id = device_point.parameter_id
        self._attr_name = device_point.parameter_name

        self._attr_options = [x["text"].capitalize() for x in device_point.enum_values]
        # enum values are numeric strings, with decimals on some devices ("0.3"),
        # so match them as numbers and keep the raw string to write back
        self.options_map = {
            float(x["value"]): x["text"].capitalize() for x in device_point.enum_values
        }
        self.options_rev = {
            x["text"].capitalize(): x["value"] for x in device_point.enum_values
        }

    @property
    @override
    def current_option(self) -> str | None:
        """Retrieve currently selected option."""
        device_point = self.coordinator.data.points[self.device_id].get(self.point_id)
        if device_point is None:
            return None
        return self.options_map.get(float(cast(float, device_point.value_t)))

    @override
    async def async_select_option(self, option: str) -> None:
        """Set the current option."""
        try:
            await self.coordinator.api.async_set_device_points(
                self.device_id, data={self.point_id: self.options_rev[option]}
            )
        except ClientError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="set_select_error",
                translation_placeholders={
                    "entity": self.entity_id,
                    "option": self.options_rev[option],
                    "point": self.point_id,
                },
            ) from err

        await self.coordinator.async_request_refresh()
