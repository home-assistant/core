"""Test the Nina init file."""

from copy import deepcopy
from http import HTTPStatus
import logging
from typing import Any
from unittest.mock import AsyncMock

from pynina import ApiError, ApiResponseError, RegionUpdate, Warning
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.nina.const import (
    CONF_AREA_FILTER,
    CONF_FILTER_CORONA,
    CONF_FILTERS,
    CONF_HEADLINE_FILTER,
    CONF_MESSAGE_SLOTS,
    CONF_REGIONS,
    CONST_REGION_A_TO_D,
    DOMAIN,
    SCAN_INTERVAL,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.util.dt import utcnow

from . import setup_platform

ENTRY_DATA: dict[str, Any] = {
    CONST_REGION_A_TO_D: ["095760000000_0", "095760000000_1"],
    CONF_REGIONS: {"083350000000": "Aach, Stadt"},
}

ENTRY_OPTIONS: dict[str, Any] = {
    CONF_MESSAGE_SLOTS: 5,
    CONF_FILTERS: {
        CONF_HEADLINE_FILTER: ".*corona.*",
        CONF_AREA_FILTER: ".*",
    },
}


async def test_config_migration_from1_1(
    hass: HomeAssistant,
    mock_nina_class: AsyncMock,
    nina_warnings: list[Warning],
) -> None:
    """Test the migration to a new configuration layout."""
    old_entry_data: dict[str, Any] = {
        CONF_MESSAGE_SLOTS: 5,
        CONF_FILTER_CORONA: True,
        CONST_REGION_A_TO_D: ["095760000000_0", "095760000000_1"],
        CONF_REGIONS: {"083350000000": "Aach, Stadt"},
    }

    old_conf_entry: MockConfigEntry = MockConfigEntry(
        domain=DOMAIN, title="NINA", data=old_entry_data, version=1
    )

    old_conf_entry.add_to_hass(hass)

    await setup_platform(hass, old_conf_entry, mock_nina_class, nina_warnings)

    assert dict(old_conf_entry.data) == ENTRY_DATA
    assert dict(old_conf_entry.options) == ENTRY_OPTIONS
    assert old_conf_entry.state is ConfigEntryState.LOADED
    assert old_conf_entry.version == 2
    assert old_conf_entry.minor_version == 1


async def test_config_migration_from1_2(
    hass: HomeAssistant,
    mock_nina_class: AsyncMock,
    nina_warnings: list[Warning],
) -> None:
    """Test the migration to a new configuration layout with sections."""
    old_entry_data: dict[str, Any] = {
        CONF_MESSAGE_SLOTS: 5,
        CONF_HEADLINE_FILTER: ".*corona.*",
        CONF_AREA_FILTER: ".*",
        CONST_REGION_A_TO_D: ["095760000000_0", "095760000000_1"],
        CONF_REGIONS: {"083350000000": "Aach, Stadt"},
    }

    old_conf_entry: MockConfigEntry = MockConfigEntry(
        domain=DOMAIN, title="NINA", data=old_entry_data, version=1, minor_version=2
    )

    old_conf_entry.add_to_hass(hass)

    await setup_platform(hass, old_conf_entry, mock_nina_class, nina_warnings)

    assert dict(old_conf_entry.data) == ENTRY_DATA
    assert dict(old_conf_entry.options) == ENTRY_OPTIONS
    assert old_conf_entry.state is ConfigEntryState.LOADED
    assert old_conf_entry.version == 2
    assert old_conf_entry.minor_version == 1


async def test_config_migration_from1_3(
    hass: HomeAssistant,
    mock_nina_class: AsyncMock,
    nina_warnings: list[Warning],
) -> None:
    """Test the migration to a new configuration layout with split data and options."""

    old_entry_data: dict[str, Any] = {
        CONF_MESSAGE_SLOTS: 5,
        CONF_REGIONS: {"083350000000": "Aach, Stadt"},
        CONST_REGION_A_TO_D: ["095760000000_0", "095760000000_1"],
        CONF_FILTERS: {
            CONF_HEADLINE_FILTER: ".*corona.*",
            CONF_AREA_FILTER: ".*",
        },
    }

    old_conf_entry: MockConfigEntry = MockConfigEntry(
        domain=DOMAIN, title="NINA", data=old_entry_data, version=1, minor_version=3
    )

    old_conf_entry.add_to_hass(hass)

    await setup_platform(hass, old_conf_entry, mock_nina_class, nina_warnings)

    assert dict(old_conf_entry.data) == ENTRY_DATA
    assert dict(old_conf_entry.options) == ENTRY_OPTIONS
    assert old_conf_entry.state is ConfigEntryState.LOADED
    assert old_conf_entry.version == 2
    assert old_conf_entry.minor_version == 1


async def test_config_migration_downgrade(
    hass: HomeAssistant,
    mock_nina_class: AsyncMock,
    nina_warnings: list[Warning],
) -> None:
    """Test the migration to an old version."""

    conf_entry: MockConfigEntry = MockConfigEntry(
        domain=DOMAIN, title="NINA", data=ENTRY_DATA, version=3
    )

    conf_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(conf_entry.entry_id)
    await hass.async_block_till_done()

    assert dict(conf_entry.data) == ENTRY_DATA
    assert conf_entry.state is ConfigEntryState.MIGRATION_ERROR


async def test_sensors_connection_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nina_class: AsyncMock,
    nina_warnings: list[Warning],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the creation and values of the NINA sensors with no connected."""
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.nina")
    mock_nina_class.update.return_value = {
        region: RegionUpdate(error=ApiError("Could not connect to Api"))
        for region in mock_config_entry.data[CONF_REGIONS]
    }

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.reason == "Error fetching data from the NINA API"
    assert mock_config_entry.error_reason_translation_domain == DOMAIN
    assert mock_config_entry.error_reason_translation_key == "update_failed"
    assert not any(
        "Could not fetch region" in record.getMessage()
        for record in caplog.records
        if record.name == "homeassistant.components.nina"
    )


async def test_warning_errors_do_not_fail_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nina_class: AsyncMock,
    nina_warnings: list[Warning],
) -> None:
    """Test warning detail errors do not fail the update."""
    mock_nina_class.update.return_value = {
        "095760000000": RegionUpdate(
            warnings=deepcopy(nina_warnings),
            warning_errors={"missing-warning": ApiError("detail failed")},
        )
    }

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    state = hass.states.get("binary_sensor.aach_warning_1")
    assert state is not None
    assert state.state == STATE_ON


async def test_warning_errors_logged_once(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nina_class: AsyncMock,
    nina_warnings: list[Warning],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test persistent warning detail errors only log a warning once."""
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.nina")
    mock_nina_class.update.return_value = {
        "095760000000": RegionUpdate(
            warnings=deepcopy(nina_warnings),
            warning_errors={"missing-warning": ApiError("detail failed")},
        )
    }

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    async_fire_time_changed(hass, utcnow() + SCAN_INTERVAL)
    await hass.async_block_till_done()

    records = [
        record
        for record in caplog.records
        if record.name == "homeassistant.components.nina"
        and "missing-warning" in record.getMessage()
    ]
    assert [record.levelno for record in records] == [
        logging.WARNING,
        logging.DEBUG,
    ]


async def test_region_not_found_does_not_fail_update(
    hass: HomeAssistant,
    mock_config_entry_multiple_regions: MockConfigEntry,
    mock_nina_class: AsyncMock,
    nina_warnings: list[Warning],
) -> None:
    """Test a missing region endpoint does not fail the whole update."""
    mock_nina_class.update.return_value = {
        "083350000000": RegionUpdate(warnings=deepcopy(nina_warnings)),
        "010590000000": RegionUpdate(error=ApiResponseError(HTTPStatus.NOT_FOUND)),
    }

    await hass.config_entries.async_setup(mock_config_entry_multiple_regions.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry_multiple_regions.state is ConfigEntryState.LOADED
    state = hass.states.get("binary_sensor.aach_stadt_warning_1")
    assert state is not None
    assert state.state == STATE_ON
    state = hass.states.get("binary_sensor.test_stadt_warning_1")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def test_region_not_found_logged_once(
    hass: HomeAssistant,
    mock_config_entry_multiple_regions: MockConfigEntry,
    mock_nina_class: AsyncMock,
    nina_warnings: list[Warning],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test persistent region errors only log an info message once."""
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.nina")
    mock_nina_class.update.return_value = {
        "083350000000": RegionUpdate(warnings=deepcopy(nina_warnings)),
        "010590000000": RegionUpdate(error=ApiResponseError(HTTPStatus.NOT_FOUND)),
    }

    await hass.config_entries.async_setup(mock_config_entry_multiple_regions.entry_id)
    await hass.async_block_till_done()

    async_fire_time_changed(hass, utcnow() + SCAN_INTERVAL)
    await hass.async_block_till_done()

    records = [
        record
        for record in caplog.records
        if record.name == "homeassistant.components.nina"
        and "Could not fetch region 010590000000" in record.getMessage()
    ]
    assert [record.levelno for record in records] == [
        logging.INFO,
        logging.DEBUG,
    ]


async def test_single_region_not_found_sets_up(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nina_class: AsyncMock,
) -> None:
    """Test an entry with only a missing region endpoint still sets up."""
    mock_nina_class.update.return_value = {
        "095760000000": RegionUpdate(error=ApiResponseError(HTTPStatus.NOT_FOUND)),
    }

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    state = hass.states.get("binary_sensor.aach_warning_1")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    "region_error",
    [
        pytest.param(ApiResponseError(HTTPStatus.NOT_FOUND), id="not-found"),
        pytest.param(ApiError("Could not connect to Api"), id="connection-error"),
    ],
)
async def test_region_recovers_after_error(
    hass: HomeAssistant,
    mock_config_entry_multiple_regions: MockConfigEntry,
    mock_nina_class: AsyncMock,
    nina_warnings: list[Warning],
    caplog: pytest.LogCaptureFixture,
    region_error: ApiError,
) -> None:
    """Test a region failure during polling and its recovery."""
    caplog.set_level(logging.INFO, logger="homeassistant.components.nina")
    mock_nina_class.update.return_value = {
        region: RegionUpdate(warnings=deepcopy(nina_warnings))
        for region in mock_config_entry_multiple_regions.data[CONF_REGIONS]
    }

    await hass.config_entries.async_setup(mock_config_entry_multiple_regions.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("binary_sensor.aach_stadt_warning_1")
    assert state is not None
    assert state.state == STATE_ON
    state = hass.states.get("binary_sensor.test_stadt_warning_1")
    assert state is not None
    assert state.state == STATE_ON

    mock_nina_class.update.return_value = {
        "083350000000": RegionUpdate(warnings=[]),
        "010590000000": RegionUpdate(error=region_error),
    }
    async_fire_time_changed(hass, utcnow() + SCAN_INTERVAL)
    await hass.async_block_till_done()

    state = hass.states.get("binary_sensor.aach_stadt_warning_1")
    assert state is not None
    assert state.state == STATE_OFF
    state = hass.states.get("binary_sensor.test_stadt_warning_1")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    mock_nina_class.update.return_value = {
        region: RegionUpdate(warnings=deepcopy(nina_warnings))
        for region in mock_config_entry_multiple_regions.data[CONF_REGIONS]
    }
    async_fire_time_changed(hass, utcnow() + SCAN_INTERVAL * 2)
    await hass.async_block_till_done()

    state = hass.states.get("binary_sensor.aach_stadt_warning_1")
    assert state is not None
    assert state.state == STATE_ON
    state = hass.states.get("binary_sensor.test_stadt_warning_1")
    assert state is not None
    assert state.state == STATE_ON

    async_fire_time_changed(hass, utcnow() + SCAN_INTERVAL * 3)
    await hass.async_block_till_done()

    records = [
        record
        for record in caplog.records
        if record.name == "homeassistant.components.nina"
        and "Region 010590000000 is available again" in record.getMessage()
    ]
    assert [record.levelno for record in records] == [logging.INFO]
