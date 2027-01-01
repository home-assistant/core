"""Viessmann ViCare switch device."""

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
import enum
from typing import Any, override

from PyViCare.PyViCareDevice import Device as PyViCareDevice
from PyViCare.PyViCareHeatingDevice import (
    HeatingDeviceWithComponent as PyViCareHeatingDeviceComponent,
)
from PyViCare.PyViCareUtils import (
    PyViCareCommandError,
    PyViCareNotSupportedFeatureError,
)
from PyViCare.PyViCareVentilationDevice import (
    VentilationDevice as PyViCareVentilationDevice,
)

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import ViCareCoordinator
from .entity import ViCareCoordinatorEntity, ViCareEntity
from .types import ViCareConfigEntry, ViCareDevice, ViCareRequiredKeysMixin
from .utils import get_circuits, is_supported

FORCED_LAST_FROM_SCHEDULE = "forcedLastFromSchedule"


class VentilationQuickmode(enum.StrEnum):
    """ViCare ventilation quickmodes that can be switched on and off.

    `standby` is used by the fan entity, `holiday` is scheduled instead of
    activated.
    """

    COMFORT = "comfort"
    ECO = "eco"
    FORCED_LEVEL_FOUR = "forcedLevelFour"
    SILENT = "silent"


# Also used as unique id suffix, so the quickmodes cannot collide with other
# switches that may be added for the same device later on.
ENTITY_KEYS = {
    VentilationQuickmode.COMFORT: "quickmode_comfort",
    VentilationQuickmode.ECO: "quickmode_eco",
    VentilationQuickmode.FORCED_LEVEL_FOUR: "quickmode_forced_level_four",
    VentilationQuickmode.SILENT: "quickmode_silent",
}


@dataclass(frozen=True, kw_only=True)
class ViCareSwitchEntityDescription(SwitchEntityDescription, ViCareRequiredKeysMixin):
    """Describes a ViCare switch entity."""

    value_setter: Callable[[PyViCareDevice, bool], Any]


CIRCUIT_ENTITY_DESCRIPTIONS: tuple[ViCareSwitchEntityDescription, ...] = (
    ViCareSwitchEntityDescription(
        key="extended_heating",
        translation_key="extended_heating",
        value_getter=lambda api: api.getForcedLastFromScheduleActive(),
        value_setter=lambda api, enabled: (
            api.activateProgram(FORCED_LAST_FROM_SCHEDULE)
            if enabled
            else api.deactivateProgram(FORCED_LAST_FROM_SCHEDULE)
        ),
    ),
)


def _build_entities(
    device_list: list[ViCareDevice],
) -> tuple[list[ViCareSwitch], list[ViCareQuickmodeSwitch]]:
    """Create ViCare switch entities for a device."""
    coordinator_entities: list[ViCareSwitch] = []
    polling_entities: list[ViCareQuickmodeSwitch] = []
    for device in device_list:
        assert device.coordinator is not None
        coordinator_entities.extend(
            ViCareSwitch(device.coordinator, description, device, circuit)
            for circuit in get_circuits(device.api)
            for description in CIRCUIT_ENTITY_DESCRIPTIONS
            if is_supported(description.key, description.value_getter, circuit)
        )
        if not device.api.isVentilationDevice():
            continue
        available: list[str] = []
        with suppress(PyViCareNotSupportedFeatureError):
            available = device.api.getVentilationQuickmodes()
        polling_entities.extend(
            ViCareQuickmodeSwitch(quickmode, device)
            for quickmode in VentilationQuickmode
            if quickmode in available
        )
    return coordinator_entities, polling_entities


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ViCareConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the ViCare switch entities."""
    coordinator_entities, polling_entities = await hass.async_add_executor_job(
        _build_entities,
        config_entry.runtime_data.devices,
    )
    if coordinator_entities:
        async_add_entities(coordinator_entities)
    if polling_entities:
        # run update to have the current quickmode state on startup
        async_add_entities(polling_entities, True)


class ViCareSwitch(ViCareCoordinatorEntity, SwitchEntity):
    """Representation of a ViCare switch."""

    entity_description: ViCareSwitchEntityDescription

    def __init__(
        self,
        coordinator: ViCareCoordinator,
        description: ViCareSwitchEntityDescription,
        device: ViCareDevice,
        component: PyViCareHeatingDeviceComponent | None = None,
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, description.key, device, component)
        self.entity_description = description

    @property
    @override
    def available(self) -> bool:
        """Return True if entity is available."""
        return super().available and self._attr_is_on is not None

    @override
    def _read_value(self) -> None:
        """Read switch state from the ViCare API."""
        # Both context managers swallow read failures, so clear first rather
        # than republish the previous value.
        self._attr_is_on = None
        with self.vicare_api_handler(), suppress(PyViCareNotSupportedFeatureError):
            self._attr_is_on = self.entity_description.value_getter(self._api)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Switch the function on."""
        await self._async_set(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Switch the function off."""
        await self._async_set(False)

    async def _async_set(self, value: bool) -> None:
        try:
            await self.hass.async_add_executor_job(
                self.entity_description.value_setter, self._api, value
            )
        except PyViCareCommandError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="switch_not_changed",
                translation_placeholders={"entity": self.entity_id},
            ) from err
        self._attr_is_on = value
        self.async_write_ha_state()


class ViCareQuickmodeSwitch(ViCareEntity, SwitchEntity):
    """Representation of a ViCare ventilation quickmode."""

    _api: PyViCareVentilationDevice

    def __init__(
        self,
        quickmode: VentilationQuickmode,
        device: ViCareDevice,
    ) -> None:
        """Initialize the switch."""
        super().__init__(ENTITY_KEYS[quickmode], device)
        self._quickmode = quickmode
        self._attr_translation_key = ENTITY_KEYS[quickmode]

    def update(self) -> None:
        """Update state of the switch."""
        with self.vicare_api_handler(), suppress(PyViCareNotSupportedFeatureError):
            self._attr_is_on = self._api.getVentilationQuickmode(self._quickmode)

    @override
    def turn_on(self, **kwargs: Any) -> None:
        """Activate the quickmode."""
        try:
            self._api.activateVentilationQuickmode(self._quickmode)
        except PyViCareCommandError as err:
            # Any failed command lands here, but the one users hit is the
            # device refusing a second quickmode instead of switching over.
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="quickmode_not_activated",
                translation_placeholders={"quickmode": self._quickmode},
            ) from err

    @override
    def turn_off(self, **kwargs: Any) -> None:
        """Deactivate the quickmode."""
        self._api.deactivateVentilationQuickmode(self._quickmode)
