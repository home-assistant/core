"""Sensor platform for the ecosmart integration."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from aioecosmart import Spot

from homeassistant.components.sensor import (
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import UNIT_CENTS_PER_KWH
from .coordinator import EcosmartConfigEntry
from .entity import EcosmartEntity

# Everything on screen comes from the coordinator, so entities never talk to
# the API themselves and need no update throttling.
PARALLEL_UPDATES = 0

# The Energy dashboard takes a price in dollars, so this one cannot be in cents.
UNIT_NZD_PER_KWH = "NZD/kWh"


@dataclass(frozen=True, kw_only=True)
class EcosmartSensorEntityDescription(SensorEntityDescription):
    """Describes an ecosmart price sensor."""

    value_fn: Callable[[Spot], float | None]


def _sell_price(spot: Spot) -> float | None:
    """Return what ecosmart pays for exported power: the spot price without GST."""
    if (price := spot.price_dollars_per_mwh) is None:
        return None
    return price / 1000


SENSORS: tuple[EcosmartSensorEntityDescription, ...] = (
    EcosmartSensorEntityDescription(
        key="spot_price",
        translation_key="spot_price",
        native_unit_of_measurement=UNIT_CENTS_PER_KWH,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda spot: spot.price_cents_per_kwh_incl_gst,
    ),
    EcosmartSensorEntityDescription(
        key="sell_price",
        translation_key="sell_price",
        native_unit_of_measurement=UNIT_NZD_PER_KWH,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=4,
        value_fn=_sell_price,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EcosmartConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the price sensors for every connection point on the key."""
    coordinator = entry.runtime_data
    async_add_entities(
        EcosmartSensor(coordinator, icp, description)
        for icp in coordinator.identity.allowed_icps
        for description in SENSORS
    )


class EcosmartSensor(EcosmartEntity, SensorEntity):
    """A price at one connection point right now.

    Unavailable whenever the last fetch failed, and also while the fetched
    price is stale: a price more than about fifteen minutes old must never be
    what tells a battery to charge.
    """

    entity_description: EcosmartSensorEntityDescription

    @property
    @override
    def available(self) -> bool:
        """Return True only while a fresh, priced observation is in hand."""
        return (
            super().available
            and not self.spot.is_stale
            and self.native_value is not None
        )

    @property
    @override
    def native_value(self) -> float | None:
        """Return the price this sensor describes."""
        return self.entity_description.value_fn(self.spot)
