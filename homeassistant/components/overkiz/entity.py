"""Parent class for every Overkiz device."""

from datetime import datetime, timedelta
from typing import cast, override

from pyoverkiz.enums import (
    APIType,
    OverkizAttribute,
    OverkizCommand,
    OverkizCommandParam,
    OverkizState,
)
from pyoverkiz.models import Command, Device

from homeassistant.core import CALLBACK_TYPE
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, LOGGER
from .coordinator import OverkizDataUpdateCoordinator
from .executor import OverkizExecutor


class OverkizEntity(CoordinatorEntity[OverkizDataUpdateCoordinator]):
    """Representation of an Overkiz device entity."""

    _attr_has_entity_name = True
    _attr_name: str | None
    _attr_device_info: DeviceInfo | None = None

    def __init__(
        self, device_url: str, coordinator: OverkizDataUpdateCoordinator
    ) -> None:
        """Initialize the device."""
        super().__init__(coordinator)
        self.device_url = device_url
        self.executor = OverkizExecutor(device_url, coordinator)

        self._attr_assumed_state = not self.device.states
        self._attr_unique_id = self.device.device_url

        if self.device.identifier.is_sub_device:
            # In case of sub entity, use the provided label as name
            self._attr_name = self.device.label

        self._attr_device_info = self.generate_device_info()

    @property
    @override
    def available(self) -> bool:
        """Return True if entity is available."""
        # An unreachable gateway keeps serving its devices' last known states,
        # so device.available stays True for as long as the outage lasts.
        if self.device.identifier.gateway_id in self.coordinator.unreachable_gateways:
            return False

        if self.device.available:
            return super().available

        # Workaround: local API may incorrectly report
        # available=False (Somfy-TaHoma-Developer-Mode#217)
        if self.coordinator.client.server_config.api_type != APIType.LOCAL:
            return False

        if status_state := self.device.states.get(OverkizState.CORE_STATUS):
            return (
                status_state.value == OverkizCommandParam.AVAILABLE
                and super().available
            )

        return False

    @property
    def device(self) -> Device:
        """Return Overkiz device linked to this entity."""
        return self.coordinator.data[self.device_url]

    def generate_device_info(self) -> DeviceInfo:
        """Return device registry information for this entity."""
        # Some devices, such as the Smart Thermostat have several devices
        # in one physical device, with same device url, terminated by '#' and a number.
        # In this case, we use the base device url as the device identifier.
        if self.device.identifier.is_sub_device:
            # Only return the url of the base device, to inherit device name
            # and model from parent device.
            return DeviceInfo(
                identifiers={(DOMAIN, self.device.identifier.base_device_url)},
            )

        manufacturer = (
            self.device.attributes.get_value(OverkizAttribute.CORE_MANUFACTURER)
            or self.device.states.get_value(OverkizState.CORE_MANUFACTURER_NAME)
            or self.coordinator.client.server_config.manufacturer
        )

        model = (
            self.device.states.first_value(
                [
                    OverkizState.CORE_MODEL,
                    OverkizState.CORE_PRODUCT_MODEL_NAME,
                    OverkizState.IO_MODEL,
                ]
            )
            or self.device.ui_class.value
        )

        suggested_area = (
            self.coordinator.areas[self.device.place_oid]
            if self.coordinator.areas and self.device.place_oid
            else None
        )

        return DeviceInfo(
            identifiers={(DOMAIN, self.device.identifier.base_device_url)},
            name=self.device.label,
            manufacturer=str(manufacturer),
            model=str(model),
            sw_version=cast(
                str,
                self.device.attributes.get_value(
                    OverkizAttribute.CORE_FIRMWARE_REVISION
                ),
            ),
            model_id=self.device.widget,
            hw_version=self.device.controllable_name,
            suggested_area=suggested_area,
            via_device_id=dr.async_get_device_id_by_identifier(
                self.coordinator.hass,
                (DOMAIN, self.device.identifier.gateway_id),
                config_entry_id=self.coordinator.config_entry.entry_id,
            ),
            configuration_url=self.coordinator.client.server_config.configuration_url,
        )


class OverkizDescriptiveEntity(OverkizEntity):
    """Representation of a Overkiz device entity based on a description."""

    def __init__(
        self,
        device_url: str,
        coordinator: OverkizDataUpdateCoordinator,
        description: EntityDescription,
    ) -> None:
        """Initialize the device."""
        super().__init__(device_url, coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{super().unique_id}-{self.entity_description.key}"

        if self.device.identifier.is_sub_device:
            if isinstance(description.name, str):
                self._attr_name = f"{self.device.label} {description.name}"
            else:
                self._attr_name = self.device.label
        elif isinstance(description.name, str):
            self._attr_name = description.name
        elif description.translation_key is None:
            # Fall back to the device name, not the device class name.
            self._attr_name = None


class OverkizExecutableEntity(OverkizDescriptiveEntity):
    """Descriptive entity unavailable while the device blocks remote control."""

    @property
    @override
    def available(self) -> bool:
        """Return if entity is available."""
        if not super().available:
            return False

        if features := self.device.states.get(OverkizState.OGP_UNAVAILABLE_FEATURES):
            value = features.value
            if isinstance(value, list):
                for entry in value:
                    if (
                        isinstance(entry, dict)
                        and entry.get("feature") == "*"
                        and "*" in (entry.get("commands") or [])
                    ):
                        return False

        return True


# An Atlantic Pass APC zone does not report its new target temperature and profile
# after a change of its settings. Its own refresh commands leave them unchanged; the
# zone control's refresh of all its zones reports them, once the zone has worked them
# out again (hence the delay).
ZONE_REFRESH_DELAY = timedelta(seconds=60)
ZONE_CONTROL_DEVICE_INDEX = 1
ZONE_REFRESH_COMMANDS = (
    OverkizCommand.REFRESH_ZONES_TARGET_TEMPERATURE,
    OverkizCommand.REFRESH_ZONES_PASS_APC_HEATING_PROFILE,
    OverkizCommand.REFRESH_ZONES_PASS_APC_COOLING_PROFILE,
)


class OverkizZoneRefreshEntity(OverkizDescriptiveEntity):
    """Entity of an Atlantic Pass APC zone that refreshes the zone after a change."""

    _cancel_zone_refresh: CALLBACK_TYPE | None = None

    def plan_zone_refresh(self) -> None:
        """Plan one refresh of the zone states, a while after the last change."""
        if self._cancel_zone_refresh:
            self._cancel_zone_refresh()
        self._cancel_zone_refresh = async_call_later(
            self.hass, ZONE_REFRESH_DELAY, self._async_zone_refresh
        )

    async def _async_zone_refresh(self, _: datetime) -> None:
        """Ask the zone control for the states of its zones."""
        self._cancel_zone_refresh = None
        if (
            zone_control := self.executor.linked_device(ZONE_CONTROL_DEVICE_INDEX)
        ) is None:
            return
        commands = [
            Command(name=command)
            for command in ZONE_REFRESH_COMMANDS
            if zone_control.supports_command(command)
        ]
        if not commands:
            return
        try:
            await OverkizExecutor(
                zone_control.device_url, self.coordinator
            ).async_execute_commands(commands)
        except HomeAssistantError as err:
            LOGGER.debug("Zone refresh for %s failed: %s", self.entity_id, err)

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Cancel a planned refresh."""
        if self._cancel_zone_refresh:
            self._cancel_zone_refresh()
            self._cancel_zone_refresh = None
        await super().async_will_remove_from_hass()
