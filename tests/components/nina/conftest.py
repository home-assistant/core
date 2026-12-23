"""Test fixtures for NINA."""

from collections.abc import Generator
from copy import deepcopy
from datetime import datetime
from typing import Any
from unittest.mock import AsyncMock, patch

from pynina import Region, Warning
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    load_json_array_fixture,
    load_json_object_fixture,
)

from homeassistant.components.nina.const import DOMAIN
from homeassistant.core import HomeAssistant

from .const import (
    DUMMY_CONFIG_ENTRY,
    DUMMY_CONFIG_ENTRY_AREA_FILTERS_OPTIONS,
    DUMMY_CONFIG_ENTRY_DEFAULT_FILTERS_OPTIONS,
    DUMMY_CONFIG_ENTRY_MULTIPLE_REGIONS,
    DUMMY_CONFIG_ENTRY_OPTIONS,
)


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.nina.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_config_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Provide a common mock config entry."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        title="NINA",
        data=deepcopy(DUMMY_CONFIG_ENTRY),
        options=deepcopy(DUMMY_CONFIG_ENTRY_OPTIONS),
        version=2,
        minor_version=1,
    )

    config_entry.add_to_hass(hass)

    return config_entry


@pytest.fixture
def mock_config_entry_default_filter(hass: HomeAssistant) -> MockConfigEntry:
    """Provide a common mock config entry with no filters."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        title="NINA",
        data=deepcopy(DUMMY_CONFIG_ENTRY),
        options=deepcopy(DUMMY_CONFIG_ENTRY_DEFAULT_FILTERS_OPTIONS),
        version=2,
        minor_version=1,
    )

    config_entry.add_to_hass(hass)

    return config_entry


@pytest.fixture
def mock_config_entry_area_filter(hass: HomeAssistant) -> MockConfigEntry:
    """Provide a common mock config entry with an area filter."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        title="NINA",
        data=deepcopy(DUMMY_CONFIG_ENTRY),
        options=deepcopy(DUMMY_CONFIG_ENTRY_AREA_FILTERS_OPTIONS),
        version=2,
        minor_version=1,
    )

    config_entry.add_to_hass(hass)

    return config_entry


@pytest.fixture
def mock_config_entry_multiple_regions(hass: HomeAssistant) -> MockConfigEntry:
    """Provide a common mock config entry with multiple regions."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        title="NINA",
        data=deepcopy(DUMMY_CONFIG_ENTRY_MULTIPLE_REGIONS),
        options=deepcopy(DUMMY_CONFIG_ENTRY_DEFAULT_FILTERS_OPTIONS),
        version=2,
        minor_version=1,
    )

    config_entry.add_to_hass(hass)

    return config_entry


@pytest.fixture
def mock_nina_class(nina_region_codes: list[Region]) -> Generator[AsyncMock]:
    """Fixture to mock the NINA class."""
    with (
        patch(
            "homeassistant.components.nina.config_flow.Nina", autospec=True
        ) as mock_nina,
        patch("homeassistant.components.nina.coordinator.Nina", new=mock_nina),
    ):
        nina = mock_nina.return_value
        nina.get_all_regional_codes.return_value = nina_region_codes
        nina.update.return_value = {}

        yield nina


@pytest.fixture
def nina_region_codes() -> list[Region]:
    """Provide region codes."""
    raw_regions = load_json_object_fixture("regions.json", DOMAIN)

    return [Region(code=code, name=name) for name, code in raw_regions.items()]


def _build_warning(raw: dict[str, Any]) -> Warning:
    """Build a Warning with parsed timestamps."""
    parsed = {
        **raw,
        **{
            key: datetime.fromisoformat(raw[key]) if raw[key] else None
            for key in ("sent", "start", "expires")
        },
    }
    return Warning(**parsed)


@pytest.fixture
def nina_warnings() -> list[Warning]:
    """Provide sample warnings."""
    raw_data = load_json_array_fixture("warnings.json", DOMAIN)

    return [_build_warning(raw) for raw in raw_data]
