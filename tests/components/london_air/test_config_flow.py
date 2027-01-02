"""Test the London Air config flow."""

from unittest.mock import AsyncMock

from pylondonair import LondonAirConnectionError, LondonAirData
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.london_air.const import (
    CONF_LOCATIONS,
    CONFIG_ENTRY_VERSION,
    DOMAIN,
)
from homeassistant.config_entries import SOURCE_IMPORT, SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er


async def test_user_flow_success(
    hass: HomeAssistant,
    mock_london_air_client: AsyncMock,
    london_air_data: LondonAirData,
) -> None:
    """Test a successful user config flow."""
    mock_london_air_client.async_update.return_value = london_air_data
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_LOCATIONS: ["Merton", "Barnet"]},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "London Air"
    assert result["data"] == {}
    assert result["options"] == {CONF_LOCATIONS: ["Merton", "Barnet"]}


async def test_user_flow_cannot_connect(
    hass: HomeAssistant, mock_london_air_client: AsyncMock
) -> None:
    """Test the user flow aborts when the API cannot be reached."""
    mock_london_air_client.async_test_connection.side_effect = LondonAirConnectionError(
        "Request to London Air API failed"
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


async def test_user_flow_required(
    hass: HomeAssistant,
    mock_london_air_client: AsyncMock,
    london_air_data: LondonAirData,
) -> None:
    """Test the user flow when no locations are selected."""
    mock_london_air_client.async_update.return_value = london_air_data
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_LOCATIONS: []},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"][CONF_LOCATIONS] == "required"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_LOCATIONS: ["Merton"]},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_already_configured(
    hass: HomeAssistant,
    mock_london_air_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the user flow aborts when an entry already exists."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def test_import_success(
    hass: HomeAssistant,
    mock_london_air_client: AsyncMock,
    london_air_data: LondonAirData,
) -> None:
    """Test a successful YAML import."""
    mock_london_air_client.async_update.return_value = london_air_data
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={CONF_LOCATIONS: ["Merton"]},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "London Air"
    assert result["data"] == {}
    assert result["options"] == {CONF_LOCATIONS: ["Merton"]}


async def test_import_cannot_connect(
    hass: HomeAssistant, mock_london_air_client: AsyncMock
) -> None:
    """Test a YAML import that fails to connect."""
    mock_london_air_client.async_test_connection.side_effect = LondonAirConnectionError(
        "Request to London Air API failed"
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={CONF_LOCATIONS: ["Merton"]},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


async def test_import_already_configured(
    hass: HomeAssistant,
    mock_london_air_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a YAML import aborts when an entry already exists."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={CONF_LOCATIONS: ["Merton"]},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def test_reconfigure_success(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
) -> None:
    """Test a successful reconfigure flow."""
    result = await setup_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    suggested_values = {
        key.schema: key.description["suggested_value"]
        for key in result["data_schema"].schema
    }
    assert suggested_values == {CONF_LOCATIONS: ["Merton"]}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_LOCATIONS: ["Merton", "Barnet"]},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert setup_entry.options == {CONF_LOCATIONS: ["Merton", "Barnet"]}
    assert hass.states.get("sensor.barnet_air_quality") is not None
    assert hass.states.get("sensor.merton_air_quality") is not None


async def test_reconfigure_required(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
) -> None:
    """Test the reconfigure flow when no locations are selected."""
    result = await setup_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_LOCATIONS: []},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"][CONF_LOCATIONS] == "required"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_LOCATIONS: ["Barnet"]},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"


async def test_reconfigure_removes_dropped_location_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_london_air_client: AsyncMock,
    london_air_data: LondonAirData,
) -> None:
    """Test reconfigure removes the device and entity of a dropped location."""
    mock_london_air_client.async_update.return_value = london_air_data
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        options={CONF_LOCATIONS: ["Merton", "Barnet"]},
        title="London Air",
        version=CONFIG_ENTRY_VERSION,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    barnet_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "Barnet"), entry.entry_id
    )
    assert barnet_device is not None
    barnet_entities = er.async_entries_for_device(entity_registry, barnet_device.id)
    assert len(barnet_entities) == 1
    barnet_entity_id = barnet_entities[0].entity_id

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_LOCATIONS: ["Merton"]},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.options == {CONF_LOCATIONS: ["Merton"]}
    await hass.async_block_till_done()

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, "Barnet"), entry.entry_id
        )
        is None
    )
    assert entity_registry.async_get(barnet_entity_id) is None
    assert hass.states.get(barnet_entity_id) is None

    merton_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "Merton"), entry.entry_id
    )
    assert merton_device is not None
    assert len(er.async_entries_for_device(entity_registry, merton_device.id)) == 1


async def test_reconfigure_dropped_location_without_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_london_air_client: AsyncMock,
    london_air_data: LondonAirData,
) -> None:
    """Test reconfigure succeeds when the dropped location has no device."""
    mock_london_air_client.async_update.return_value = london_air_data
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        options={CONF_LOCATIONS: ["Merton", "Barnet"]},
        title="London Air",
        version=CONFIG_ENTRY_VERSION,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Simulate the dropped location's device no longer existing
    barnet_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "Barnet"), entry.entry_id
    )
    assert barnet_device is not None
    device_registry.async_remove_device(barnet_device.id)
    await hass.async_block_till_done()

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_LOCATIONS: ["Merton"]},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.options == {CONF_LOCATIONS: ["Merton"]}
    await hass.async_block_till_done()

    merton_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "Merton"), entry.entry_id
    )
    assert merton_device is not None
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, "Barnet"), entry.entry_id
        )
        is None
    )
