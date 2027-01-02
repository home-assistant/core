"""Entities for the ViCare integration."""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from functools import partial
import logging
from typing import override

from PyViCare.PyViCareDevice import Device as PyViCareDevice
from PyViCare.PyViCareHeatingDevice import (
    HeatingCircuit as PyViCareHeatingCircuit,
    HeatingDeviceWithComponent as PyViCareHeatingDeviceComponent,
)
from PyViCare.PyViCareHeatPump import Compressor as PyViCareCompressor
from PyViCare.PyViCareRoomControl import Room as PyViCareRoom
from PyViCare.PyViCareUtils import (
    PyViCareDeviceCommunicationError,
    PyViCareInternalServerError,
    PyViCareInvalidDataError,
    PyViCareRateLimitError,
)
from requests.exceptions import ConnectionError as RequestConnectionError

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import ChildDeviceInfo, DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, VIESSMANN_DEVELOPER_PORTAL
from .coordinator import ViCareCoordinator
from .types import ViCareDevice
from .utils import get_device_identifier, get_device_name

_LOGGER = logging.getLogger(__name__)


class ViCareEntity(Entity):
    """Base class for ViCare entities."""

    _attr_has_entity_name = True
    _logged_api_error: tuple[str, tuple[str, ...]] | None = None

    def __init__(
        self,
        unique_id_suffix: str,
        device: ViCareDevice,
        component: PyViCareHeatingDeviceComponent | None = None,
        *,
        domestic_hot_water: bool = False,
    ) -> None:
        """Initialize the entity."""
        gateway_serial = device.config.getConfig().serial
        model = device.config.getModel().replace("_", " ")
        identifier = get_device_identifier(device.config, device.serial)

        self._api: PyViCareDevice | PyViCareHeatingDeviceComponent = (
            component or device.api
        )
        self._attr_unique_id = f"{identifier}-{unique_id_suffix}"
        if component:
            self._attr_unique_id += f"-{component.id}"

        self._gateway_serial = gateway_serial
        self._device_serial = device.serial
        self._device_identifier = identifier
        self._model = model
        self._device_name = device.name or model
        # completed with the parent device id once the entity is added
        self._child_device_info: Callable[..., ChildDeviceInfo] | None = None
        if isinstance(component, PyViCareRoom):
            self._child_device_info = partial(
                ChildDeviceInfo,
                identifiers={(DOMAIN, f"{identifier}_room_{component.id}")},
                translation_key="room",
                translation_placeholders={"room": component.id},
            )
        elif isinstance(component, PyViCareHeatingCircuit):
            circuit_identifiers = {(DOMAIN, f"{identifier}_circuit_{component.id}")}
            if circuit_name := get_device_name(component):  # named in the ViCare app
                self._child_device_info = partial(
                    ChildDeviceInfo, identifiers=circuit_identifiers, name=circuit_name
                )
            else:
                self._child_device_info = partial(
                    ChildDeviceInfo,
                    identifiers=circuit_identifiers,
                    translation_key="heating_circuit",
                    translation_placeholders={"circuit": component.id},
                )
        elif isinstance(component, PyViCareCompressor):
            self._child_device_info = partial(
                ChildDeviceInfo,
                identifiers={(DOMAIN, f"{identifier}_compressor_{component.id}")},
                translation_key="compressor",
                translation_placeholders={"compressor": component.id},
            )
        elif domestic_hot_water:
            self._child_device_info = partial(
                ChildDeviceInfo,
                identifiers={(DOMAIN, f"{identifier}_dhw")},
                translation_key="domestic_hot_water",
            )

    @contextmanager
    def vicare_api_handler(self) -> Generator[None]:
        """Handle common ViCare API errors."""
        try:
            yield
        except RequestConnectionError:
            self._log_once(logging.ERROR, "Unable to retrieve data from ViCare server")
        except ValueError:
            self._log_once(logging.ERROR, "Unable to decode data from ViCare server")
        except PyViCareRateLimitError as err:
            self._log_once(logging.ERROR, "ViCare API rate limit exceeded: %s", err)
        except PyViCareInvalidDataError as err:
            self._log_once(logging.ERROR, "Invalid data from ViCare server: %s", err)
        except PyViCareDeviceCommunicationError as err:
            self._log_once(logging.WARNING, "Device communication error: %s", err)
        except PyViCareInternalServerError as err:
            self._log_once(logging.WARNING, "ViCare server error: %s", err)
        else:
            self._logged_api_error = None

    def _log_once(self, level: int, message: str, *args: object) -> None:
        """Log an API error when it appears, then at debug while it lasts.

        Every entity of a device runs this on every poll, so an outage logged
        per read writes a line per entity per poll.
        """
        error = (message, tuple(str(arg) for arg in args))
        if error == self._logged_api_error:
            _LOGGER.debug(message, *args)
            return
        self._logged_api_error = error
        _LOGGER.log(level, message, *args)

    @property
    @override
    def device_info(self) -> DeviceInfo | ChildDeviceInfo:
        """Return device info, resolving the zigbee gateway link at add time."""
        if self._child_device_info is not None:
            config_entry = self.platform.config_entry
            assert config_entry is not None
            # registered by async_setup_entry before the platforms
            parent = dr.async_get(self.hass).async_get_device_by_identifier(
                (DOMAIN, self._device_identifier), config_entry.entry_id
            )
            assert parent is not None
            return self._child_device_info(parent_device_id=parent.id)

        device_info = DeviceInfo(
            identifiers={(DOMAIN, self._device_identifier)},
            name=self._device_name,
            manufacturer="Viessmann",
            model=self._model,
            configuration_url=VIESSMANN_DEVELOPER_PORTAL,
        )

        device_serial = self._device_serial
        if device_serial and device_serial.startswith("zigbee-"):
            parts = device_serial.split("-", 2)
            if len(parts) == 3:
                _, zigbee_ieee, _ = parts
                config_entry = self.platform.config_entry
                assert config_entry is not None
                # Link best effort: the gateway may be absent (its main device
                # was omitted or its serial could not be retrieved), in which
                # case the channel stays unlinked rather than aborting setup.
                gateway_device = dr.async_get(self.hass).async_get_device_by_identifier(
                    (DOMAIN, f"{self._gateway_serial}_zigbee_{zigbee_ieee}"),
                    config_entry.entry_id,
                )
                if gateway_device is not None:
                    device_info.via_device_id = gateway_device.id
            elif (
                len(parts) == 2
                and len(zigbee_ieee := device_serial.removeprefix("zigbee-")) == 16
            ):
                device_info.serial_number = "-".join(
                    zigbee_ieee.upper()[i : i + 2] for i in range(0, 16, 2)
                )
        else:
            device_info.serial_number = device_serial

        return device_info


class ViCareCoordinatorEntity(CoordinatorEntity[ViCareCoordinator], ViCareEntity):
    """Base class for ViCare entities backed by the update coordinator.

    Values are read in ``_read_value``, which the coordinator calls from its
    executor job. Properties must only return what was read there: a PyViCare
    getter takes the library cache lock and does blocking I/O when that cache
    is cold.
    """

    def __init__(
        self,
        coordinator: ViCareCoordinator,
        unique_id_suffix: str,
        device: ViCareDevice,
        component: PyViCareHeatingDeviceComponent | None = None,
        *,
        domestic_hot_water: bool = False,
    ) -> None:
        """Initialize the entity."""
        CoordinatorEntity.__init__(self, coordinator)
        ViCareEntity.__init__(
            self,
            unique_id_suffix,
            device,
            component,
            domestic_hot_water=domestic_hot_water,
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Register the value reader and prime the first value."""
        await super().async_added_to_hass()
        self.async_on_remove(self.coordinator.async_add_value_reader(self._read_value))
        # The coordinator's first refresh ran before this entity existed.
        await self.hass.async_add_executor_job(self._read_value)

    def _read_value(self) -> None:
        """Read this entity's value from the API. Runs in the executor."""
