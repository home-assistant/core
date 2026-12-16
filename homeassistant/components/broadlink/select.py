"""Support for Broadlink selects."""

from typing import Any, override

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import BROADLINK_DATA
from .device import BroadlinkDevice
from .entity import BroadlinkEntity

DAY_ID_TO_NAME = {
    1: "monday",
    2: "tuesday",
    3: "wednesday",
    4: "thursday",
    5: "friday",
    6: "saturday",
    7: "sunday",
}
DAY_NAME_TO_ID = {v: k for k, v in DAY_ID_TO_NAME.items()}

# What RF learning listens on, in MHz. Sweep lets the device search for the
# carrier while the button is held, which many remotes don't support.
RF_LEARN_SWEEP = "sweep"
RF_LEARN_FREQUENCIES: dict[str, float | None] = {
    RF_LEARN_SWEEP: None,
    "433_92": 433.92,
    "315": 315.0,
}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Broadlink select."""
    device = hass.data[BROADLINK_DATA].devices[config_entry.entry_id]
    if device.api.type == "HYS":
        async_add_entities([BroadlinkDayOfWeek(device)])
    elif device.api.type == "RM4PRO":
        async_add_entities([BroadlinkRfLearnFrequency(device)])


class BroadlinkDayOfWeek(BroadlinkEntity, SelectEntity):
    """Representation of a Broadlink day of week."""

    _attr_has_entity_name = True
    _attr_current_option: str | None = None
    _attr_options = list(DAY_NAME_TO_ID)
    _attr_translation_key = "day_of_week"

    def __init__(self, device: BroadlinkDevice) -> None:
        """Initialize the select."""
        super().__init__(device)

        self._attr_unique_id = f"{device.unique_id}-dayofweek"

    @override
    def _update_state(self, data: dict[str, Any]) -> None:
        """Update the state of the entity."""
        if data is None or "dayofweek" not in data:
            self._attr_current_option = None
        else:
            self._attr_current_option = DAY_ID_TO_NAME[data["dayofweek"]]

    @override
    async def async_select_option(self, option: str) -> None:
        """Change the selected option."""
        await self._device.async_request(
            self._device.api.set_time,
            hour=self._coordinator.data["hour"],
            minute=self._coordinator.data["min"],
            second=self._coordinator.data["sec"],
            day=DAY_NAME_TO_ID[option],
        )
        self._attr_current_option = option
        self.async_write_ha_state()


class BroadlinkRfLearnFrequency(BroadlinkEntity, SelectEntity, RestoreEntity):
    """The carrier a Broadlink remote listens on when learning an RF command."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = list(RF_LEARN_FREQUENCIES)
    _attr_current_option = RF_LEARN_SWEEP
    _attr_translation_key = "rf_learn_frequency"

    def __init__(self, device: BroadlinkDevice) -> None:
        """Initialize the select."""
        super().__init__(device)

        self._attr_unique_id = f"{device.unique_id}-rf_learn_frequency"

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the last chosen option."""
        await super().async_added_to_hass()
        if (
            last_state := await self.async_get_last_state()
        ) is not None and last_state.state in RF_LEARN_FREQUENCIES:
            self._attr_current_option = last_state.state
        self._device.rf_learn_frequency = RF_LEARN_FREQUENCIES[
            self._attr_current_option
        ]

    @override
    async def async_select_option(self, option: str) -> None:
        """Change the carrier RF learning listens on."""
        self._device.rf_learn_frequency = RF_LEARN_FREQUENCIES[option]
        self._attr_current_option = option
        self.async_write_ha_state()
