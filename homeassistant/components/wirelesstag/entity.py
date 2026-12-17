"""Support for Wireless Sensor Tags."""

import logging
from typing import Any, override

from wirelesstagpy import SensorTag

from homeassistant.const import (
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    UnitOfElectricPotential,
)
from homeassistant.helpers.entity import Entity

from . import WirelessTagPlatform

_LOGGER = logging.getLogger(__name__)


class WirelessTagBaseSensor(Entity):
    """Base class for HA implementation for Wireless Sensor Tag."""

    def __init__(self, api: WirelessTagPlatform, tag: SensorTag) -> None:
        """Initialize a base sensor for Wireless Sensor Tag platform."""
        self._api = api
        self._tag = tag
        self._uuid = self._tag.uuid
        self.tag_id = self._tag.tag_id
        self.tag_manager_mac = self._tag.tag_manager_mac
        self._attr_name = self._tag.name
        self._state = None
        self._tag_missing = False

    @property
    def principal_value(self):
        """Return base value.

        Subclasses need override based on type of sensor.
        """
        return 0

    def updated_state_value(self):
        """Return formatted value.

        The default implementation formats principal value.
        """
        return self.decorate_value(self.principal_value)

    def decorate_value(self, value):
        """Decorate input value to be well presented for end user."""
        return f"{value:.1f}"

    @property
    @override
    def available(self) -> bool:
        """Return True if entity is available."""
        return not self._tag_missing and self._tag.is_alive

    def update(self) -> None:
        """Update state."""
        if not self.should_poll:
            return

        updated_tags = self._api.load_tags()
        if (updated_tag := updated_tags.get(self._uuid)) is None:
            # A tag can be removed from the account, so this is not an error.
            _LOGGER.debug('Unable to update tag: "%s"', self.name)
            self._tag_missing = True
            self._state = None
            return

        self._apply_tag(updated_tag)

    def _apply_tag(self, tag: SensorTag) -> None:
        """Adopt a freshly received tag and refresh the state from it."""
        self._tag_missing = False
        self._tag = tag
        self._state = self.updated_state_value()

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        return {
            "battery_level": int(self._tag.battery_remaining * 100),
            "voltage": f"{self._tag.battery_volts:.2f}{UnitOfElectricPotential.VOLT}",
            "signal_strength": (
                f"{self._tag.signal_strength}{SIGNAL_STRENGTH_DECIBELS_MILLIWATT}"
            ),
            "out_of_range": not self._tag.is_in_range,
            # Percentage of the maximum power of the tag receiver
            "power_consumption": f"{self._tag.power_consumption:.2f}{PERCENTAGE}",
        }
