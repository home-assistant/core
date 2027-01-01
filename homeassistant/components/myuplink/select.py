"""Select entity for myUplink."""

from datetime import datetime, timedelta
from typing import cast, override

from aiohttp import ClientError
from myuplink import DevicePoint

from homeassistant.components.select import SelectEntity
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import MyUplinkConfigEntry, MyUplinkDataCoordinator
from .entity import MyUplinkEntity, MyUplinkSystemEntity, async_add_device_entities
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

    # Own listener, so a mode that couldn't be read at setup gets its select later.
    known_systems: set[str] = set()

    @callback
    def _async_add_smart_home_mode_selects() -> None:
        new_selects = [
            MyUplinkSmartHomeModeSelect(
                coordinator=coordinator,
                system_id=system.id,
                device_id=system.devices[0].id,
                unique_id_suffix="smart_home_mode",
            )
            for system in coordinator.data.systems
            if system.id not in known_systems
            and coordinator.data.smart_home_modes.get(system.id) is not None
        ]
        if not new_selects:
            return
        known_systems.update(select.system_id for select in new_selects)
        async_add_entities(new_selects)

    _async_add_smart_home_mode_selects()
    config_entry.async_on_unload(
        coordinator.async_add_listener(_async_add_smart_home_mode_selects)
    )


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


# API values of the system's smart home mode; the option keys are their
# lowercase forms.
SMART_HOME_MODES = ["Default", "Normal", "Away", "Vacation", "Home"]

# The API accepts a new mode at once but can take up to about 30 minutes to
# report it, so the chosen mode is shown until the API agrees or this time has
# passed.
SMART_HOME_MODE_PENDING = timedelta(minutes=30)


class MyUplinkSmartHomeModeSelect(MyUplinkSystemEntity, SelectEntity):
    """Representation of a myUplink system's smart home mode."""

    _attr_translation_key = "smart_home_mode"
    _attr_options = [mode.lower() for mode in SMART_HOME_MODES]

    def __init__(
        self,
        coordinator: MyUplinkDataCoordinator,
        system_id: str,
        device_id: str,
        unique_id_suffix: str,
    ) -> None:
        """Initialize the select."""
        super().__init__(
            coordinator=coordinator,
            system_id=system_id,
            device_id=device_id,
            unique_id_suffix=unique_id_suffix,
        )
        self._pending: tuple[str, datetime] | None = None

    @property
    @override
    def available(self) -> bool:
        """Return if the smart home mode could be read."""
        return (
            super().available
            and self.coordinator.data.smart_home_modes.get(self.system_id) is not None
        )

    @property
    @override
    def current_option(self) -> str | None:
        """Retrieve the current smart home mode."""
        mode = self.coordinator.data.smart_home_modes.get(self.system_id)
        reported = mode.lower() if mode else None
        if self._pending is not None:
            option, until = self._pending
            if reported != option and dt_util.utcnow() < until:
                return option
            self._pending = None
        return reported if reported in self.options else None

    @override
    async def async_select_option(self, option: str) -> None:
        """Set the smart home mode."""
        mode = SMART_HOME_MODES[self.options.index(option)]
        try:
            await self.coordinator.api.async_set_smart_home_mode(
                self.system_id, {"smartHomeMode": mode}
            )
        except ClientError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="set_smart_home_mode_error",
                translation_placeholders={"entity": self.entity_id, "mode": mode},
            ) from err

        self._pending = (option, dt_util.utcnow() + SMART_HOME_MODE_PENDING)
        self.async_write_ha_state()
