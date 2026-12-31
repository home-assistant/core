"""Base class for ThinQ entities."""

from collections.abc import Callable, Coroutine
import logging
from typing import Any, override

from aiohttp import ClientError
from thinqconnect import DeviceDeletedError, ThinQAPIException
from thinqconnect.devices.const import Location
from thinqconnect.integration import PropertyState

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import COMPANY, DEVICE_UNIT_TO_HA, DOMAIN
from .coordinator import DeviceDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

EMPTY_STATE = PropertyState()


class ThinQEntity(CoordinatorEntity[DeviceDataUpdateCoordinator]):
    """The base implementation of all lg thinq entities."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: DeviceDataUpdateCoordinator,
        entity_description: EntityDescription,
        property_id: str,
        postfix_id: str | None = None,
    ) -> None:
        """Initialize an entity."""
        super().__init__(coordinator)

        self.entity_description = entity_description
        self.property_id = property_id
        self.location = self.coordinator.api.get_location_for_idx(self.property_id)

        self._attr_device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, coordinator.unique_id)},
            manufacturer=COMPANY,
            model=(
                f"{coordinator.api.device.model_name}"
                f" ({self.coordinator.api.device.device_type})"
            ),
            name=coordinator.device_name,
        )
        self._attr_unique_id = (
            f"{coordinator.unique_id}_{self.property_id}"
            if postfix_id is None
            else f"{coordinator.unique_id}_{self.property_id}_{postfix_id}"
        )
        if self.location is not None and self.location not in (
            Location.MAIN,
            Location.OVEN,
            coordinator.sub_id,
        ):
            self._attr_translation_placeholders = {
                "location": self.coordinator.config_entry.runtime_data.location_names.get(
                    self.location, self.location.replace("_", " ").capitalize()
                )
            }
            self._attr_translation_key = (
                f"{entity_description.translation_key}_for_location"
            )

    @property
    @override
    def suggested_object_id(self) -> str | None:
        """Keep raw location identifiers in entity IDs."""
        if self.location is not None and (key := self._name_translation_key):
            if name := self.platform_data.object_id_platform_translations.get(key):
                return name.format(location=self.location)
        return super().suggested_object_id

    @property
    def data(self) -> PropertyState:
        """Return the state data of entity."""
        return self.coordinator.data.get(self.property_id, EMPTY_STATE)

    def _get_unit_of_measurement(self, unit: str | None) -> str | None:
        """Convert thinq unit string to HA unit string."""
        if unit is None:
            return None

        return DEVICE_UNIT_TO_HA.get(unit)

    def _update_status(self) -> None:
        """Update status itself.

        All inherited classes can update their own status in here.
        """

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._update_status()
        self.async_write_ha_state()

    @override
    async def async_added_to_hass(self) -> None:
        """Call when entity is added to hass."""
        await super().async_added_to_hass()
        self._handle_coordinator_update()

    async def async_call_api(
        self,
        target: Coroutine[Any, Any, Any],
        on_fail_method: Callable[[], None] | None = None,
    ) -> None:
        """Call the given api and handle exception."""
        try:
            await target
        except ThinQAPIException as exc:
            if on_fail_method:
                on_fail_method()
            if isinstance(exc, DeviceDeletedError):
                self.coordinator.async_handle_device_deleted()
            raise ServiceValidationError(exc.message) from exc
        except ValueError as exc:
            if on_fail_method:
                on_fail_method()
            raise ServiceValidationError(exc) from exc
        except (TimeoutError, ClientError) as exc:
            if on_fail_method:
                on_fail_method()
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="connection_error",
            ) from exc
        else:
            # A successful command proves the device still exists.
            self.coordinator.async_clear_device_deleted()
