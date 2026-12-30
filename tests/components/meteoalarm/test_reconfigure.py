"""Tests for reconfiguring a MeteoAlarm entry."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from freezegun.api import FrozenDateTimeFactory
from meteoalarmapi import ServerError, WrongCountry
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.meteoalarm.const import (
    CONF_GEOCODES,
    CONF_PREVIOUS_PROVINCES,
    CONF_PROVINCE,
    CONF_PROVINCE_CONFIRMED,
    DOMAIN,
)
from homeassistant.components.meteoalarm.coordinator import (
    MIN_FETCH_INTERVAL,
    partial_province_issue_id,
)
from homeassistant.components.meteoalarm.services import MeteoAlarmService
from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.const import (
    CONF_COUNTRY,
    CONF_LANGUAGE,
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CommonServiceArgument,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult, FlowResultType
from homeassistant.helpers import entity_registry as er, issue_registry as ir

from .conftest import GEOCODES, LATITUDE, LONGITUDE

LOCATION_INPUT = {
    CONF_COUNTRY: "GB",
    CONF_LOCATION: {CONF_LATITUDE: LATITUDE, CONF_LONGITUDE: LONGITUDE},
    CONF_LANGUAGE: "en",
}
LOCATION_DATA = {
    CONF_COUNTRY: "united-kingdom",
    CONF_LANGUAGE: "en",
    CONF_LATITUDE: LATITUDE,
    CONF_LONGITUDE: LONGITUDE,
    CONF_GEOCODES: GEOCODES,
}
REGION_INPUT = {CONF_COUNTRY: "ES", CONF_PROVINCE: "Mallorca", CONF_LANGUAGE: "en"}


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _start(hass: HomeAssistant, entry: MockConfigEntry, step: str) -> FlowResult:
    """Start reconfiguring an entry and pick a step from the menu."""
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


async def _submit(
    hass: HomeAssistant, result: FlowResult, user_input: dict[str, Any]
) -> FlowResult:
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    await hass.async_block_till_done()
    return result


def _suggested(result: FlowResult) -> dict[str, Any]:
    """Return the form's suggested values."""
    return {
        str(field): (field.description or {}).get("suggested_value")
        for field in result["data_schema"].schema
    }


@pytest.mark.usefixtures("mock_update_geocodes")
async def test_region_to_location(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_meteoalert: MagicMock,
) -> None:
    """Test a partial region is changed to a location, keeping its sensor."""
    mock_meteoalert.return_value.partial = True
    mock_meteoalert.return_value.province_matched = False
    mock_meteoalert.return_value.partial_areas = ["Test province north"]
    await _setup(hass, mock_config_entry)
    entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    issue_id = partial_province_issue_id(mock_config_entry.entry_id)
    assert issue_registry.async_get_issue(DOMAIN, issue_id)
    mock_meteoalert.return_value.partial = False

    result = await _start(hass, mock_config_entry, "location")
    assert result["step_id"] == "location"
    assert _suggested(result) == {
        CONF_COUNTRY: "NL",
        CONF_LOCATION: {
            CONF_LATITUDE: hass.config.latitude,
            CONF_LONGITUDE: hass.config.longitude,
        },
        CONF_LANGUAGE: "en-GB",
    }
    result = await _submit(hass, result, LOCATION_INPUT)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data == LOCATION_DATA
    assert mock_config_entry.unique_id == "united-kingdom_57.8950_-5.1600_en"
    assert mock_config_entry.title == "MeteoAlarm 57.8950, -5.1600"
    assert mock_meteoalert.call_args.args == ("united-kingdom", None, "en")
    assert not issue_registry.async_get_issue(DOMAIN, issue_id)
    assert [
        entity.entity_id
        for entity in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
    ] == [entity.entity_id for entity in entities]


@pytest.mark.usefixtures("mock_meteoalert", "mock_update_geocodes")
async def test_location_to_region(
    hass: HomeAssistant, location_entry: MockConfigEntry
) -> None:
    """Test a location is changed to a region, keeping the title the user chose."""
    await _setup(hass, location_entry)

    result = await _start(hass, location_entry, "region")
    assert result["step_id"] == "region"
    assert _suggested(result) == {
        CONF_COUNTRY: "GB",
        CONF_PROVINCE: None,
        CONF_LANGUAGE: "en",
    }
    result = await _submit(hass, result, REGION_INPUT)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert location_entry.data == {
        CONF_COUNTRY: "spain",
        CONF_PROVINCE: "Mallorca",
        CONF_LANGUAGE: "en",
    }
    assert location_entry.unique_id == "spain_mallorca_en"
    assert location_entry.title == "MeteoAlarm Ullapool"


@pytest.mark.usefixtures("mock_meteoalert", "mock_setup_entry")
async def test_change_language_keeps_confirmed_region(hass: HomeAssistant) -> None:
    """Test the region's confirmation and earlier names are kept."""
    data = {
        CONF_COUNTRY: "spain",
        CONF_PROVINCE: "Mallorca",
        CONF_LANGUAGE: "es",
        CONF_PROVINCE_CONFIRMED: True,
        CONF_PREVIOUS_PROVINCES: ["Mallor"],
    }
    entry = MockConfigEntry(
        domain=DOMAIN, title="Mallorca", unique_id="spain_mallorca_es", data=data
    )
    entry.add_to_hass(hass)

    result = await _start(hass, entry, "region")
    assert _suggested(result) == {**REGION_INPUT, CONF_LANGUAGE: "es"}
    result = await _submit(hass, result, REGION_INPUT)

    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {**data, CONF_LANGUAGE: "en"}
    assert entry.unique_id == "spain_mallorca_en"


@pytest.mark.usefixtures("mock_meteoalert", "mock_setup_entry")
async def test_keeps_yaml_name(hass: HomeAssistant) -> None:
    """Test an imported entry keeps its YAML name, even if it's the region's name."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Rogaland",
        source=SOURCE_IMPORT,
        unique_id="norway_rogaland_en",
        data={
            CONF_COUNTRY: "norway",
            CONF_PROVINCE: "Rogaland",
            CONF_LANGUAGE: "en",
        },
    )
    entry.add_to_hass(hass)

    result = await _start(hass, entry, "region")
    result = await _submit(hass, result, REGION_INPUT)

    assert result["reason"] == "reconfigure_successful"
    assert entry.unique_id == "spain_mallorca_en"
    assert entry.title == "Rogaland"


@pytest.mark.usefixtures("mock_meteoalert", "mock_setup_entry")
async def test_same_location(
    hass: HomeAssistant,
    location_entry: MockConfigEntry,
    mock_update_geocodes: AsyncMock,
) -> None:
    """Test submitting the same location again works and reuses its areas."""
    location_entry.add_to_hass(hass)

    result = await _start(hass, location_entry, "location")
    assert _suggested(result) == LOCATION_INPUT
    result = await _submit(hass, result, LOCATION_INPUT)

    assert result["reason"] == "reconfigure_successful"
    assert location_entry.data == LOCATION_DATA
    assert mock_update_geocodes.call_args.args[1:] == (LATITUDE, LONGITUDE, GEOCODES)


@pytest.mark.usefixtures("mock_meteoalert", "mock_setup_entry", "mock_update_geocodes")
async def test_already_configured(
    hass: HomeAssistant,
    location_entry: MockConfigEntry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an entry can't be changed to a location another entry has."""
    location_entry.add_to_hass(hass)
    mock_config_entry.add_to_hass(hass)
    data = dict(mock_config_entry.data)

    result = await _start(hass, mock_config_entry, "location")
    result = await _submit(hass, result, LOCATION_INPUT)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data == data


@pytest.mark.usefixtures("mock_setup_entry", "mock_update_geocodes")
@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        (WrongCountry("404"), "invalid_country"),
        (ServerError("500"), "cannot_connect"),
    ],
)
@pytest.mark.parametrize(
    ("step", "user_input", "title"),
    [
        ("location", LOCATION_INPUT, "MeteoAlarm 57.8950, -5.1600"),
        ("region", REGION_INPUT, "Mallorca"),
    ],
)
async def test_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_meteoalert: MagicMock,
    step: str,
    user_input: dict[str, Any],
    title: str,
    side_effect: Exception,
    error: str,
) -> None:
    """Test the form shows an error, keeps what was entered, then recovers."""
    mock_config_entry.add_to_hass(hass)
    data = dict(mock_config_entry.data)
    mock_meteoalert.return_value.async_get_alert.side_effect = side_effect

    result = await _start(hass, mock_config_entry, step)
    result = await _submit(hass, result, user_input)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    assert _suggested(result) == user_input
    assert mock_config_entry.data == data

    mock_meteoalert.return_value.async_get_alert.side_effect = None
    result = await _submit(hass, result, user_input)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data != data
    assert mock_config_entry.title == title


@pytest.mark.usefixtures("mock_meteoalert", "mock_setup_entry")
async def test_outside_country(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_update_geocodes: AsyncMock,
) -> None:
    """Test a location outside the country can still be used."""
    mock_config_entry.add_to_hass(hass)
    geocodes = {
        **GEOCODES,
        "codes": ["DE413"],
        "countries": ["DE"],
        "covered_countries": ["DE", "GB"],
    }
    mock_update_geocodes.return_value = geocodes

    result = await _start(hass, mock_config_entry, "location")
    result = await _submit(hass, result, LOCATION_INPUT)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "outside_country"

    result = await _submit(hass, result, {"next_step_id": "add_anyway"})
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data == {**LOCATION_DATA, CONF_GEOCODES: geocodes}


def _get_warnings(hass: HomeAssistant, entry: MockConfigEntry) -> asyncio.Task[Any]:
    """Start the get_warnings action, which a reload doesn't cancel."""
    return hass.async_create_task(
        hass.services.async_call(
            DOMAIN,
            MeteoAlarmService.GET_WARNINGS,
            {CommonServiceArgument.CONFIG_ENTRY_ID: entry.entry_id},
            blocking=True,
            return_response=True,
        )
    )


async def test_running_update_does_not_confirm_new_region(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_meteoalert: MagicMock,
) -> None:
    """Test an update for the old region doesn't confirm the new one."""
    api = mock_meteoalert.return_value
    api.partial = True
    api.province_matched = False
    api.partial_areas = ["Mallorca north"]
    await _setup(hass, mock_config_entry)

    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_alerts() -> list[dict[str, Any]]:
        api.async_get_alerts.side_effect = None
        started.set()
        await release.wait()
        return []

    api.async_get_alerts.side_effect = slow_alerts
    freezer.tick(MIN_FETCH_INTERVAL)
    task = _get_warnings(hass, mock_config_entry)
    await started.wait()

    result = await _start(hass, mock_config_entry, "region")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], REGION_INPUT
    )
    assert result["reason"] == "reconfigure_successful"
    while api.async_get_alerts.call_count < 3:
        await asyncio.sleep(0)
    api.province_matched = True
    release.set()
    await task
    await hass.async_block_till_done()

    assert mock_config_entry.data == {
        CONF_COUNTRY: "spain",
        CONF_PROVINCE: "Mallorca",
        CONF_LANGUAGE: "en",
    }
    issue = issue_registry.async_get_issue(
        DOMAIN, partial_province_issue_id(mock_config_entry.entry_id)
    )
    assert issue
    assert issue.translation_placeholders == {"province": "Mallorca"}


@pytest.mark.usefixtures("mock_meteoalert")
async def test_running_update_does_not_replace_new_areas(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    location_entry: MockConfigEntry,
    mock_update_geocodes: AsyncMock,
) -> None:
    """Test an update for the old location doesn't store its areas for the new one."""
    await _setup(hass, location_entry)
    new_geocodes = {**GEOCODES, "latitude": 51.5, "longitude": -0.1}
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_geocodes(*args: Any, **kwargs: Any) -> dict[str, Any]:
        mock_update_geocodes.side_effect = None
        mock_update_geocodes.return_value = new_geocodes
        started.set()
        await release.wait()
        return {**GEOCODES, "version": "MeteoAlarm_Geocodes_2026_12_30.json"}

    mock_update_geocodes.side_effect = slow_geocodes
    freezer.tick(MIN_FETCH_INTERVAL)
    task = _get_warnings(hass, location_entry)
    await started.wait()

    result = await _start(hass, location_entry, "location")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {**LOCATION_INPUT, CONF_LOCATION: {CONF_LATITUDE: 51.5, CONF_LONGITUDE: -0.1}},
    )
    assert result["reason"] == "reconfigure_successful"
    release.set()
    await task
    await hass.async_block_till_done()

    assert location_entry.data == {
        **LOCATION_DATA,
        CONF_LATITUDE: 51.5,
        CONF_LONGITUDE: -0.1,
        CONF_GEOCODES: new_geocodes,
    }
