"""Constants for the geo_location component."""

from enum import StrEnum
from typing import Final

DOMAIN: Final = "geo_location"


class GeolocationEntityStateAttribute(StrEnum):
    """State attributes for geolocation entities."""

    SOURCE = "source"
