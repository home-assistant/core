"""Test the Nina config flow."""

from copy import deepcopy
from typing import Any
from unittest.mock import AsyncMock

from pynina import ApiError, RegionUpdate, Warning
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.nina.const import (
    CONF_AREA_FILTER,
    CONF_FILTERS,
    CONF_HEADLINE_FILTER,
    CONF_MESSAGE_SLOTS,
    CONF_REGIONS,
    CONST_REGION_A_TO_D,
    CONST_REGION_E_TO_H,
    CONST_REGION_I_TO_L,
    CONST_REGION_M_TO_Q,
    CONST_REGION_R_TO_U,
    CONST_REGION_V_TO_Z,
    DEFAULT_AREA_FILTER,
    DEFAULT_HEADLINE_FILTER,
    DOMAIN,
    SENSOR_SUFFIXES,
)
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import setup_platform
from .const import DUMMY_USER_INPUT

EXPECTED_REGIONS: dict[str, str] = {
    "010560000000": "Raa-Besenbek (Pinneberg - Schleswig-Holstein)",
    "010590000000": (
        "Maasbüll (Schleswig-Flensburg - Schleswig-Holstein) + Rabel"
        " (Schleswig-Flensburg - Schleswig-Holstein)"
    ),
    "010610000000": (
        "Vaale (Steinburg - Schleswig-Holstein) + Vaalermoor"
        " (Steinburg - Schleswig-Holstein)"
    ),
    "032510000000": "Maasen (Diepholz - Niedersachsen)",
    "055660000000": "Ibbenbüren, Stadt (Steinfurt - Nordrhein-Westfalen)",
    "083370000000": "Ibach (Waldshut - Baden-Württemberg)",
    "095760000000": ("Allersberg, M (Roth - Bayern) + Büchenbach (Roth - Bayern)"),
    "146260000000": "Ebersbach-Neugersdorf, Stadt (Görlitz - Sachsen)",
    "160650000000": "Ebeleben, Stadt (Kyffhäuserkreis - Thüringen)",
}


def assert_dummy_entry_created(result: dict[str, Any]) -> None:
    """Asserts that an entry from DUMMY_USER_INPUT is created."""
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "NINA"
    assert result["data"] == DUMMY_USER_INPUT | {CONF_REGIONS: EXPECTED_REGIONS}
    assert result["options"] == {
        CONF_MESSAGE_SLOTS: 5,
        CONF_FILTERS: {
            CONF_HEADLINE_FILTER: "/(?!)/",
            CONF_AREA_FILTER: ".*",
        },
    }
    assert result["version"] == 2
    assert result["minor_version"] == 1


async def test_step_user_connection_error(
    hass: HomeAssistant, mock_nina_class: AsyncMock
) -> None:
    """Test starting a flow by user but no connection."""
    mock_nina_class.get_all_regional_codes.side_effect = ApiError(
        "Could not connect to Api"
    )

    result: dict[str, Any] = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_fetch"


async def test_step_user_unexpected_exception(
    hass: HomeAssistant, mock_nina_class: AsyncMock
) -> None:
    """Test starting a flow by user but with an unexpected exception."""
    mock_nina_class.get_all_regional_codes.side_effect = Exception("DUMMY")

    result: dict[str, Any] = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unknown"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_step_user(hass: HomeAssistant, mock_nina_class: AsyncMock) -> None:
    """Test starting a flow by user with valid values."""
    result: dict[str, Any] = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=deepcopy(DUMMY_USER_INPUT),
    )

    assert_dummy_entry_created(result)


async def test_step_user_no_selection(
    hass: HomeAssistant, mock_nina_class: AsyncMock
) -> None:
    """Test starting a flow by user with no selection."""
    result: dict[str, Any] = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "no_selection"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=deepcopy(DUMMY_USER_INPUT),
    )

    assert_dummy_entry_created(result)


async def test_step_user_already_configured(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_nina_class: AsyncMock
) -> None:
    """Test starting a flow by user, but it was already configured."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_options_flow_init(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nina_class: AsyncMock,
    nina_warnings: list[Warning],
) -> None:
    """Test config flow options."""
    await setup_platform(hass, mock_config_entry, mock_nina_class, nina_warnings)

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_MESSAGE_SLOTS: 3,
            CONF_FILTERS: {
                CONF_HEADLINE_FILTER: ".*corona.*",
                CONF_AREA_FILTER: ".*test.*",
            },
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_MESSAGE_SLOTS: 3,
        CONF_FILTERS: {
            CONF_HEADLINE_FILTER: ".*corona.*",
            CONF_AREA_FILTER: ".*test.*",
        },
    }


async def test_options_flow_no_filters_values(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nina_class: AsyncMock,
    nina_warnings: list[Warning],
) -> None:
    """Test config flow options to set the default filters if no user input."""

    await setup_platform(hass, mock_config_entry, mock_nina_class, nina_warnings)

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_MESSAGE_SLOTS: 3,
            CONF_FILTERS: {
                CONF_HEADLINE_FILTER: " ",
                CONF_AREA_FILTER: "",
            },
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_MESSAGE_SLOTS: 3,
        CONF_FILTERS: {
            CONF_HEADLINE_FILTER: DEFAULT_HEADLINE_FILTER,
            CONF_AREA_FILTER: DEFAULT_AREA_FILTER,
        },
    }


async def test_options_flow_entity_removal(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_nina_class: AsyncMock,
    nina_warnings: list[Warning],
) -> None:
    """Test if old entities are removed when reducing slots."""
    await setup_platform(hass, mock_config_entry, mock_nina_class, nina_warnings)

    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )

    entities_per_slot = len(SENSOR_SUFFIXES) + 1

    assert (
        len(entries)
        == mock_config_entry.options.get(CONF_MESSAGE_SLOTS) * entities_per_slot
    )

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)

    new_slot_count = 2

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_MESSAGE_SLOTS: new_slot_count,
            CONF_FILTERS: {
                CONF_HEADLINE_FILTER: ".*corona.*",
                CONF_AREA_FILTER: ".*",
            },
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_MESSAGE_SLOTS: new_slot_count,
        CONF_FILTERS: {
            CONF_HEADLINE_FILTER: ".*corona.*",
            CONF_AREA_FILTER: ".*",
        },
    }

    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )

    assert len(entries) == new_slot_count * entities_per_slot


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_flow_connection_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nina_class: AsyncMock,
    nina_warnings: list[Warning],
) -> None:
    """Test reconfigure flow but no connection."""
    mock_nina_class.get_all_regional_codes.side_effect = ApiError(
        "Could not connect to Api"
    )

    await setup_platform(hass, mock_config_entry, mock_nina_class, nina_warnings)

    result = await mock_config_entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_fetch"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_flow_unexpected_exception(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nina_class: AsyncMock,
    nina_warnings: list[Warning],
) -> None:
    """Test reconfigure flow but with an unexpected exception."""
    mock_nina_class.get_all_regional_codes.side_effect = Exception("DUMMY")

    await setup_platform(hass, mock_config_entry, mock_nina_class, nina_warnings)

    result = await mock_config_entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unknown"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_flow_no_selection(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nina_class: AsyncMock,
    nina_warnings: list[Warning],
) -> None:
    """Test reconfigure flow with no selection."""
    await setup_platform(hass, mock_config_entry, mock_nina_class, nina_warnings)

    result = await mock_config_entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONST_REGION_A_TO_D: [],
            CONST_REGION_E_TO_H: [],
            CONST_REGION_I_TO_L: [],
            CONST_REGION_M_TO_Q: [],
            CONST_REGION_R_TO_U: [],
            CONST_REGION_V_TO_Z: [],
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": "no_selection"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=deepcopy(DUMMY_USER_INPUT),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    assert mock_config_entry.data == DUMMY_USER_INPUT | {
        CONF_REGIONS: EXPECTED_REGIONS,
    }
    assert mock_config_entry.options == {
        CONF_MESSAGE_SLOTS: 5,
        CONF_FILTERS: {
            CONF_HEADLINE_FILTER: ".*corona.*",
            CONF_AREA_FILTER: ".*",
        },
    }


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_flow_init(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nina_class: AsyncMock,
    nina_warnings: list[Warning],
) -> None:
    """Test reconfigure flow initialization."""
    await setup_platform(hass, mock_config_entry, mock_nina_class, nina_warnings)

    result = await mock_config_entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONST_REGION_A_TO_D: ["095760000000_0"],
            CONST_REGION_E_TO_H: [],
            CONST_REGION_I_TO_L: [],
            CONST_REGION_M_TO_Q: [],
            CONST_REGION_R_TO_U: [],
            CONST_REGION_V_TO_Z: [],
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    assert dict(mock_config_entry.data) == {
        CONST_REGION_A_TO_D: ["095760000000_0"],
        CONST_REGION_E_TO_H: [],
        CONST_REGION_I_TO_L: [],
        CONST_REGION_M_TO_Q: [],
        CONST_REGION_R_TO_U: [],
        CONST_REGION_V_TO_Z: [],
        CONF_REGIONS: {"095760000000": "Allersberg, M (Roth - Bayern)"},
    }


async def test_reconfigure_flow_device_removal(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry_multiple_regions: MockConfigEntry,
    mock_nina_class: AsyncMock,
    nina_warnings: list[Warning],
) -> None:
    """Test if old devices are removed."""
    await setup_platform(
        hass, mock_config_entry_multiple_regions, mock_nina_class, nina_warnings
    )

    old_devices = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry_multiple_regions.entry_id
    )

    assert len(old_devices) == len(
        mock_config_entry_multiple_regions.data.get(CONF_REGIONS, [])
    )

    result = await mock_config_entry_multiple_regions.start_reconfigure_flow(hass)

    mock_nina_class.update.return_value = {
        "095760000000": RegionUpdate(warnings=deepcopy(nina_warnings))
    }

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONST_REGION_A_TO_D: ["095760000000_0"],
            CONST_REGION_E_TO_H: [],
            CONST_REGION_I_TO_L: [],
            CONST_REGION_M_TO_Q: [],
            CONST_REGION_R_TO_U: [],
            CONST_REGION_V_TO_Z: [],
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    await hass.async_block_till_done()

    devices = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry_multiple_regions.entry_id
    )

    assert len(devices) == 1
    assert devices[0].identifiers == {(DOMAIN, "095760000000")}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_step_user_multiple_regions_same_code(
    hass: HomeAssistant, mock_nina_class: AsyncMock
) -> None:
    """Test selecting three regions with the same code plus an additional region."""
    result: dict[str, Any] = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONST_REGION_A_TO_D: [
                "095760000000",
                "095760000000_15",
                "095760000000_0",
                "072350000000_63",
            ],
            CONST_REGION_E_TO_H: [],
            CONST_REGION_I_TO_L: [],
            CONST_REGION_M_TO_Q: [],
            CONST_REGION_R_TO_U: [],
            CONST_REGION_V_TO_Z: [],
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "NINA"
    assert result["data"][CONF_REGIONS] == {
        "095760000000": (
            "Abenberg, St (Roth - Bayern) + Abenberger Wald (Roth - Bayern) +"
            " Allersberg, M (Roth - Bayern)"
        ),
        "072350000000": "Aach (Trier-Saarburg - Rheinland-Pfalz)",
    }
