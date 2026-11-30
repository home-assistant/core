"""Test GPSD sensor entities."""

from homeassistant.components.gpsd.sensor import SENSOR_TYPES


def test_elevation_sensor_description() -> None:
    """Test the elevation sensor description."""
    elevation_sensor = next(
        description
        for description in SENSOR_TYPES
        if description.translation_key == "elevation"
    )
    assert elevation_sensor.key == "elevation"
    