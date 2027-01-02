"""Switch entity for myUplink."""

from typing import Any, override

import aiohttp
from myuplink import DevicePoint

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN, F_SERIES
from .coordinator import MyUplinkConfigEntry, MyUplinkDataCoordinator
from .entity import MyUplinkEntity, async_add_device_entities
from .helpers import (
    find_matching_platform,
    is_unit_setting,
    skip_entity,
    transform_model_series,
)

# Send one command at a time to the API
PARALLEL_UPDATES = 1

CATEGORY_BASED_DESCRIPTIONS: dict[str, dict[str, SwitchEntityDescription]] = {
    F_SERIES: {
        "50004": SwitchEntityDescription(
            key="temporary_lux",
            translation_key="temporary_lux",
        ),
        "50005": SwitchEntityDescription(
            key="boost_ventilation",
            translation_key="boost_ventilation",
        ),
    },
    "NIBEF": {
        "50004": SwitchEntityDescription(
            key="temporary_lux",
            translation_key="temporary_lux",
        ),
        "50005": SwitchEntityDescription(
            key="boost_ventilation",
            translation_key="boost_ventilation",
        ),
    },
}


def get_description(device_point: DevicePoint) -> SwitchEntityDescription | None:
    """Get description for a device point.

    Priorities:
    1. Category specific prefix e.g "NIBEF"
    2. Default to None
    """
    prefix, _, _ = device_point.category.partition(" ")
    prefix = transform_model_series(prefix)
    return CATEGORY_BASED_DESCRIPTIONS.get(prefix, {}).get(device_point.parameter_id)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MyUplinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up myUplink switch."""
    coordinator = config_entry.runtime_data

    def _entities_for_devices(device_ids: set[str]) -> list[SwitchEntity]:
        entities: list[SwitchEntity] = []
        # Setup device point switches
        for device_id, point_data in coordinator.data.points.items():
            if device_id not in device_ids:
                continue
            for point_id, device_point in point_data.items():
                if skip_entity(device_point.category, device_point):
                    continue
                if find_matching_platform(device_point) == Platform.SWITCH:
                    description = get_description(device_point)

                    entities.append(
                        MyUplinkDevicePointSwitch(
                            coordinator=coordinator,
                            device_id=device_id,
                            device_point=device_point,
                            entity_description=description,
                            unique_id_suffix=point_id,
                        )
                    )
        return entities

    async_add_device_entities(config_entry, async_add_entities, _entities_for_devices)


class MyUplinkDevicePointSwitch(MyUplinkEntity, SwitchEntity):
    """Representation of a myUplink device point switch."""

    def __init__(
        self,
        coordinator: MyUplinkDataCoordinator,
        device_id: str,
        device_point: DevicePoint,
        entity_description: SwitchEntityDescription | None,
        unique_id_suffix: str,
    ) -> None:
        """Initialize the switch."""
        super().__init__(
            coordinator=coordinator,
            device_id=device_id,
            unique_id_suffix=unique_id_suffix,
        )

        # Internal properties
        self.point_id = device_point.parameter_id
        self._attr_name = device_point.parameter_name
        if is_unit_setting(device_point):
            self._attr_entity_category = EntityCategory.CONFIG
            self._attr_entity_registry_enabled_default = False

        if entity_description is not None:
            self.entity_description = entity_description

    @property
    @override
    def is_on(self) -> bool | None:
        """Switch state value."""
        device_point = self.coordinator.data.points[self.device_id].get(self.point_id)
        if device_point is None:
            return None
        return int(device_point.value) != 0

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on switch."""
        await self._async_turn_switch(1)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off switch."""
        await self._async_turn_switch(0)

    async def _async_turn_switch(self, mode: int) -> None:
        """Set switch mode."""
        try:
            await self.coordinator.api.async_set_device_points(
                self.device_id, data={self.point_id: mode}
            )
        except aiohttp.ClientError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="set_switch_error",
                translation_placeholders={
                    "entity": self.entity_id,
                },
            ) from err

        await self.coordinator.async_request_refresh()
