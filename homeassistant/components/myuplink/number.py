"""Number entity for myUplink."""

from typing import override

from aiohttp import ClientError
from myuplink import DevicePoint

from homeassistant.components.number import NumberEntity, NumberEntityDescription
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

DEVICE_POINT_UNIT_DESCRIPTIONS: dict[str, NumberEntityDescription] = {
    "DM": NumberEntityDescription(
        key="degree_minutes",
        translation_key="degree_minutes",
        native_unit_of_measurement="DM",
    ),
}

CATEGORY_BASED_DESCRIPTIONS: dict[str, dict[str, NumberEntityDescription]] = {
    F_SERIES: {
        "40940": NumberEntityDescription(
            key="degree_minutes",
            translation_key="degree_minutes",
            native_unit_of_measurement="DM",
        ),
    },
    "NIBEF": {
        "40940": NumberEntityDescription(
            key="degree_minutes",
            translation_key="degree_minutes",
            native_unit_of_measurement="DM",
        ),
    },
}


def get_description(device_point: DevicePoint) -> NumberEntityDescription | None:
    """Get description for a device point.

    Priorities:
    1. Category specific prefix e.g "NIBEF"
    2. Global parameter_unit e.g. "DM"
    3. Default to None
    """
    prefix, _, _ = device_point.category.partition(" ")
    prefix = transform_model_series(prefix)
    description = CATEGORY_BASED_DESCRIPTIONS.get(prefix, {}).get(
        device_point.parameter_id
    )

    if description is None:
        description = DEVICE_POINT_UNIT_DESCRIPTIONS.get(device_point.parameter_unit)

    return description


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MyUplinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up myUplink number."""
    coordinator = config_entry.runtime_data

    def _entities_for_devices(device_ids: set[str]) -> list[NumberEntity]:
        entities: list[NumberEntity] = []
        # Setup device point number entities
        for device_id, point_data in coordinator.data.points.items():
            if device_id not in device_ids:
                continue
            for point_id, device_point in point_data.items():
                if skip_entity(device_point.category, device_point):
                    continue
                description = get_description(device_point)
                if find_matching_platform(device_point, description) == Platform.NUMBER:
                    entities.append(
                        MyUplinkNumber(
                            coordinator=coordinator,
                            device_id=device_id,
                            device_point=device_point,
                            entity_description=description,
                            unique_id_suffix=point_id,
                        )
                    )
        return entities

    async_add_device_entities(config_entry, async_add_entities, _entities_for_devices)


class MyUplinkNumber(MyUplinkEntity, NumberEntity):
    """Representation of a myUplink number entity."""

    def __init__(
        self,
        coordinator: MyUplinkDataCoordinator,
        device_id: str,
        device_point: DevicePoint,
        entity_description: NumberEntityDescription | None,
        unique_id_suffix: str,
    ) -> None:
        """Initialize the number."""
        super().__init__(
            coordinator=coordinator,
            device_id=device_id,
            unique_id_suffix=unique_id_suffix,
        )

        # Internal properties
        self.point_id = device_point.parameter_id
        self._attr_name = device_point.parameter_name
        _scale = float(device_point.scale_value or 1.0)
        min_value = device_point.min_value
        max_value = device_point.max_value
        step_value = device_point.step_value
        self._attr_native_min_value = (
            min_value if isinstance(min_value, int | float) else -30000
        ) * _scale
        self._attr_native_max_value = (
            max_value if isinstance(max_value, int | float) else 30000
        ) * _scale
        self._attr_native_step = (step_value or 1.0) * _scale
        if is_unit_setting(device_point):
            self._attr_entity_category = EntityCategory.CONFIG
            self._attr_entity_registry_enabled_default = False
        if entity_description is not None:
            self.entity_description = entity_description

    @property
    @override
    def native_value(self) -> float | None:
        """Number state value."""
        device_point = self.coordinator.data.points[self.device_id].get(self.point_id)
        if device_point is None:
            return None
        return float(device_point.value)

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Update the current value."""
        try:
            await self.coordinator.api.async_set_device_points(
                self.device_id, data={self.point_id: str(value)}
            )
        except ClientError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="set_number_error",
                translation_placeholders={
                    "entity": self.entity_id,
                    "point": self.point_id,
                    "value": str(value),
                },
            ) from err

        await self.coordinator.async_request_refresh()
