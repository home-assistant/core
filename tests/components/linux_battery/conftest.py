"""Fixtures for the Linux Battery integration tests."""

from collections.abc import Generator
from pathlib import Path
from unittest.mock import patch

from batinfo import Batteries
import pytest


@pytest.fixture
def power_supply_path(tmp_path: Path) -> Generator[Path]:
    """Point the integration at a fake sysfs power supply directory."""
    with (
        patch(
            "homeassistant.components.linux_battery.sensor.DEFAULT_PATH",
            str(tmp_path),
        ),
        patch(
            "homeassistant.components.linux_battery.sensor.Batteries",
            side_effect=lambda: Batteries(str(tmp_path)),
        ),
    ):
        yield tmp_path
