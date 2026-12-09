"""Test the National Weather Service (NWS) config flow."""

from http import HTTPStatus
from unittest.mock import AsyncMock, MagicMock, Mock

import aiohttp
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.nws.const import (
    CONF_LOCATION_ENTITY,
    CONF_STATION,
    DOMAIN,
)
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import (
    CONF_API_KEY,
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er


async def _select_menu_option(
    hass: HomeAssistant, flow_id: str, option: str
) -> ConfigFlowResult:
    """Select a menu option and return the resulting form."""
    return await hass.config_entries.flow.async_configure(
        flow_id, {"next_step_id": option}
    )


async def test_menu_shown(hass: HomeAssistant, mock_simple_nws_config) -> None:
    """Test that the initial step shows a menu."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["location", "entity"]


async def test_form_location(
    hass: HomeAssistant, mock_simple_nws_config, mock_setup_entry: AsyncMock
) -> None:
    """Test the specific location configuration path."""
    hass.config.latitude = 35
    hass.config.longitude = -90

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result2 = await _select_menu_option(hass, result["flow_id"], "location")
    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "location"
    assert result2["errors"] == {}

    result3 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "test", CONF_LOCATION: {CONF_LATITUDE: 35, CONF_LONGITUDE: -90}},
    )
    await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY
    assert result3["title"] == "ABC"
    assert result3["data"] == {
        CONF_API_KEY: "test",
        CONF_LOCATION: {CONF_LATITUDE: 35, CONF_LONGITUDE: -90},
        CONF_STATION: "ABC",
    }
    assert result3["result"].unique_id == "35.0_-90.0"
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        pytest.param(aiohttp.ClientError, "cannot_connect", id="connection error"),
        pytest.param(
            aiohttp.ClientResponseError(
                request_info=Mock(), history=Mock(), status=HTTPStatus.NOT_FOUND
            ),
            "invalid_point",
            id="invalid_point",
        ),
        pytest.param(
            aiohttp.ConnectionTimeoutError, "timeout_connect", id="timeout error"
        ),
        pytest.param(ValueError, "unknown", id="unknown error"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_location_errors(
    hass: HomeAssistant,
    mock_simple_nws_config: MagicMock,
    side_effect: Exception | type[Exception],
    error: str,
) -> None:
    """Test we handle errors in location path."""
    mock_instance = mock_simple_nws_config.return_value
    mock_instance.set_station.side_effect = side_effect

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    await _select_menu_option(hass, result["flow_id"], "location")

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "test", CONF_LOCATION: {CONF_LATITUDE: 35, CONF_LONGITUDE: -90}},
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": error}

    mock_instance.set_station.side_effect = None
    result3 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "test", CONF_LOCATION: {CONF_LATITUDE: 35, CONF_LONGITUDE: -90}},
    )
    assert result3["type"] is FlowResultType.CREATE_ENTRY


async def test_form_location_already_configured(
    hass: HomeAssistant, mock_simple_nws_config, mock_setup_entry: AsyncMock
) -> None:
    """Test we handle duplicate location entries."""

    MockConfigEntry(
        domain=DOMAIN,
        title="ABC",
        data={
            CONF_API_KEY: "test",
            CONF_LOCATION: {CONF_LATITUDE: 35, CONF_LONGITUDE: -90},
            CONF_STATION: "ABC",
        },
        unique_id="35.0_-90.0",
        version=2,
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    await _select_menu_option(hass, result["flow_id"], "location")

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "test", CONF_LOCATION: {CONF_LATITUDE: 35, CONF_LONGITUDE: -90}},
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "already_configured"
    assert len(mock_setup_entry.mock_calls) == 0


async def test_form_entity(
    hass: HomeAssistant,
    mock_simple_nws_config,
    entity_registry: er.EntityRegistry,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test the entity-based configuration path."""
    entry = entity_registry.async_get_or_create("person", "person", "test_user")
    entity_registry.async_get_or_create("person", "person", "other_user")
    hass.states.async_set(
        entry.entity_id,
        "home",
        {EntityStateAttribute.LATITUDE: 40.0, EntityStateAttribute.LONGITUDE: -80.0},
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    await _select_menu_option(hass, result["flow_id"], "entity")

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "test", CONF_LOCATION_ENTITY: entry.entity_id},
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "person.person_test_user"
    assert result2["data"] == {
        CONF_API_KEY: "test",
        CONF_LOCATION_ENTITY: entry.id,
    }
    assert result2["result"].unique_id is None
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("mock_simple_nws_config", "mock_setup_entry")
async def test_form_entity_no_coordinates(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entity path with entity that has no coordinates."""
    entry = entity_registry.async_get_or_create("person", "person", "no_gps")
    entity_registry.async_get_or_create("person", "person", "also_no_gps")
    hass.states.async_set(entry.entity_id, "unknown", {})

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    await _select_menu_option(hass, result["flow_id"], "entity")

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "test", CONF_LOCATION_ENTITY: entry.entity_id},
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "entity_no_coordinates"}

    hass.states.async_set(
        entry.entity_id,
        "home",
        {EntityStateAttribute.LATITUDE: 40.0, EntityStateAttribute.LONGITUDE: -80.0},
    )
    result3 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "test", CONF_LOCATION_ENTITY: entry.entity_id},
    )
    assert result3["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_simple_nws_config", "mock_setup_entry")
async def test_form_entity_non_numeric_coordinates(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entity path with entity that has non-numeric coordinates."""
    entry = entity_registry.async_get_or_create("person", "person", "bad_gps")
    entity_registry.async_get_or_create("person", "person", "other_user")
    hass.states.async_set(
        entry.entity_id,
        "home",
        {
            EntityStateAttribute.LATITUDE: "not_a_number",
            EntityStateAttribute.LONGITUDE: "also_not",
        },
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    await _select_menu_option(hass, result["flow_id"], "entity")

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "test", CONF_LOCATION_ENTITY: entry.entity_id},
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "entity_no_coordinates"}

    hass.states.async_set(
        entry.entity_id,
        "home",
        {EntityStateAttribute.LATITUDE: 40.0, EntityStateAttribute.LONGITUDE: -80.0},
    )
    result3 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "test", CONF_LOCATION_ENTITY: entry.entity_id},
    )
    assert result3["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_simple_nws_config", "mock_setup_entry")
async def test_form_entity_not_found(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test entity path with entity not in registry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    await _select_menu_option(hass, result["flow_id"], "entity")

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "test", CONF_LOCATION_ENTITY: "person.nonexistent"},
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "entity_not_found"}

    entry = entity_registry.async_get_or_create("person", "person", "test_user")
    hass.states.async_set(
        entry.entity_id,
        "home",
        {EntityStateAttribute.LATITUDE: 40.0, EntityStateAttribute.LONGITUDE: -80.0},
    )
    result3 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "test", CONF_LOCATION_ENTITY: entry.entity_id},
    )
    assert result3["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_simple_nws_config", "mock_setup_entry")
async def test_form_entity_disabled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entity path with disabled entity."""
    entry = entity_registry.async_get_or_create("person", "person", "disabled_user")
    entity_registry.async_get_or_create("person", "person", "other_user")
    entity_registry.async_update_entity(
        entry.entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    await _select_menu_option(hass, result["flow_id"], "entity")

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "test", CONF_LOCATION_ENTITY: entry.entity_id},
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "entity_disabled"}

    entity_registry.async_update_entity(entry.entity_id, disabled_by=None)
    hass.states.async_set(
        entry.entity_id,
        "home",
        {EntityStateAttribute.LATITUDE: 40.0, EntityStateAttribute.LONGITUDE: -80.0},
    )
    result3 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "test", CONF_LOCATION_ENTITY: entry.entity_id},
    )
    assert result3["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_entity_unknown_error(
    hass: HomeAssistant,
    mock_simple_nws_config: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test we handle unknown error in entity path."""
    mock_instance = mock_simple_nws_config.return_value
    mock_instance.set_station.side_effect = ValueError

    entry = entity_registry.async_get_or_create("person", "person", "test_user")
    entity_registry.async_get_or_create("person", "person", "other_user")
    hass.states.async_set(
        entry.entity_id,
        "home",
        {EntityStateAttribute.LATITUDE: 40.0, EntityStateAttribute.LONGITUDE: -80.0},
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    await _select_menu_option(hass, result["flow_id"], "entity")

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "test", CONF_LOCATION_ENTITY: entry.entity_id},
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "unknown"}

    mock_instance.set_station.side_effect = None
    result3 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "test", CONF_LOCATION_ENTITY: entry.entity_id},
    )
    assert result3["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        pytest.param(aiohttp.ClientError, "cannot_connect", id="connection error"),
        pytest.param(
            aiohttp.ClientResponseError(
                request_info=Mock(), history=Mock(), status=HTTPStatus.NOT_FOUND
            ),
            "invalid_point",
            id="invalid_point",
        ),
        pytest.param(
            aiohttp.ConnectionTimeoutError, "timeout_connect", id="timeout error"
        ),
        pytest.param(ValueError, "unknown", id="unknown error"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_entity_errors(
    hass: HomeAssistant,
    mock_simple_nws_config: MagicMock,
    entity_registry: er.EntityRegistry,
    side_effect: Exception | type[Exception],
    error: str,
) -> None:
    """Test we handle errors in entity path."""
    mock_instance = mock_simple_nws_config.return_value
    mock_instance.set_station.side_effect = side_effect

    entry = entity_registry.async_get_or_create("person", "person", "test_user")
    entity_registry.async_get_or_create("person", "person", "other_user")
    hass.states.async_set(
        entry.entity_id,
        "home",
        {EntityStateAttribute.LATITUDE: 40.0, EntityStateAttribute.LONGITUDE: -80.0},
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    await _select_menu_option(hass, result["flow_id"], "entity")

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "test", CONF_LOCATION_ENTITY: entry.entity_id},
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": error}

    mock_instance.set_station.side_effect = None
    result3 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "test", CONF_LOCATION_ENTITY: entry.entity_id},
    )
    assert result3["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_entity_already_configured(
    hass: HomeAssistant,
    mock_simple_nws_config,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test we handle duplicate entity-based entries."""
    entry = entity_registry.async_get_or_create("person", "person", "test_user")
    entity_registry.async_get_or_create("person", "person", "other_user")
    hass.states.async_set(
        entry.entity_id,
        "home",
        {EntityStateAttribute.LATITUDE: 40.0, EntityStateAttribute.LONGITUDE: -80.0},
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    await _select_menu_option(hass, result["flow_id"], "entity")

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "test", CONF_LOCATION_ENTITY: entry.entity_id},
    )
    await hass.async_block_till_done()

    # pylint: disable-next=home-assistant-tests-config-flow-unique-id
    assert result2["type"] is FlowResultType.CREATE_ENTRY

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    await _select_menu_option(hass, result["flow_id"], "entity")

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "test", CONF_LOCATION_ENTITY: entry.entity_id},
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_simple_nws_config", "mock_setup_entry")
async def test_reconfigure_location(hass: HomeAssistant) -> None:
    """Test reconfiguring an entry for a specific location."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        title="ABC",
        data={
            CONF_API_KEY: "test",
            CONF_LOCATION: {CONF_LATITUDE: 35, CONF_LONGITUDE: -90},
            CONF_STATION: "XYZ",
        },
        unique_id="35.0_-90.0",
        version=2,
    )
    config_entry.add_to_hass(hass)

    result = await config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "new_key"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data == {
        CONF_API_KEY: "new_key",
        CONF_LOCATION: {CONF_LATITUDE: 35, CONF_LONGITUDE: -90},
        CONF_STATION: "ABC",
    }


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        pytest.param(aiohttp.ClientError, "cannot_connect", id="cannot_connect"),
        pytest.param(ValueError, "unknown", id="unknown"),
        pytest.param(
            aiohttp.ClientResponseError(
                request_info=Mock(), history=Mock(), status=HTTPStatus.NOT_FOUND
            ),
            "invalid_point",
            id="invalid_point",
        ),
        pytest.param(
            aiohttp.ConnectionTimeoutError, "timeout_connect", id="timeout error"
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_location_errors(
    hass: HomeAssistant,
    mock_simple_nws_config: MagicMock,
    side_effect: Exception | type[Exception],
    error: str,
) -> None:
    """Test reconfiguring a location entry recovers from errors."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        title="ABC",
        data={
            CONF_API_KEY: "test",
            CONF_LOCATION: {CONF_LATITUDE: 35, CONF_LONGITUDE: -90},
            CONF_STATION: "ABC",
        },
        unique_id="35.0_-90.0",
        version=2,
    )
    config_entry.add_to_hass(hass)
    mock_instance = mock_simple_nws_config.return_value
    mock_instance.set_station.side_effect = side_effect

    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "new_key", CONF_STATION: "ABC"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": error}

    mock_instance.set_station.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "new_key", CONF_STATION: "ABC"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data[CONF_API_KEY] == "new_key"


@pytest.mark.usefixtures("mock_simple_nws_config", "mock_setup_entry")
async def test_reconfigure_entity(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test reconfiguring an entry that follows an entity."""
    old_entry = entity_registry.async_get_or_create("person", "person", "old_user")
    new_entry = entity_registry.async_get_or_create("person", "person", "new_user")
    hass.states.async_set(
        new_entry.entity_id,
        "home",
        {EntityStateAttribute.LATITUDE: 40.0, EntityStateAttribute.LONGITUDE: -80.0},
    )
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        title=old_entry.entity_id,
        data={CONF_API_KEY: "test", CONF_LOCATION_ENTITY: old_entry.id},
        version=2,
    )
    config_entry.add_to_hass(hass)

    result = await config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "new_key", CONF_LOCATION_ENTITY: new_entry.entity_id},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data == {
        CONF_API_KEY: "new_key",
        CONF_LOCATION_ENTITY: new_entry.id,
    }


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        pytest.param(aiohttp.ClientError, "cannot_connect", id="cannot_connect"),
        pytest.param(ValueError, "unknown", id="unknown"),
        pytest.param(
            aiohttp.ClientResponseError(
                request_info=Mock(), history=Mock(), status=HTTPStatus.NOT_FOUND
            ),
            "invalid_point",
            id="invalid_point",
        ),
        pytest.param(
            aiohttp.ConnectionTimeoutError, "timeout_connect", id="timeout error"
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_entity_errors(
    hass: HomeAssistant,
    mock_simple_nws_config: MagicMock,
    entity_registry: er.EntityRegistry,
    side_effect: type[Exception],
    error: str,
) -> None:
    """Test reconfiguring an entity entry recovers from errors."""
    entity_entry = entity_registry.async_get_or_create("person", "person", "user")
    hass.states.async_set(
        entity_entry.entity_id,
        "home",
        {EntityStateAttribute.LATITUDE: 40.0, EntityStateAttribute.LONGITUDE: -80.0},
    )
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        title=entity_entry.entity_id,
        data={CONF_API_KEY: "test", CONF_LOCATION_ENTITY: entity_entry.id},
        version=2,
    )
    config_entry.add_to_hass(hass)
    mock_instance = mock_simple_nws_config.return_value
    mock_instance.set_station.side_effect = side_effect

    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "new_key", CONF_LOCATION_ENTITY: entity_entry.entity_id},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": error}

    mock_instance.set_station.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "new_key", CONF_LOCATION_ENTITY: entity_entry.entity_id},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data[CONF_API_KEY] == "new_key"


@pytest.mark.usefixtures("mock_simple_nws_config", "mock_setup_entry")
async def test_reconfigure_entity_already_configured(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test reconfiguring to an entity another entry follows aborts."""
    own_entity = entity_registry.async_get_or_create("person", "person", "own")
    other_entity = entity_registry.async_get_or_create("person", "person", "other")
    hass.states.async_set(
        other_entity.entity_id,
        "home",
        {EntityStateAttribute.LATITUDE: 40.0, EntityStateAttribute.LONGITUDE: -80.0},
    )
    MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: "test", CONF_LOCATION_ENTITY: other_entity.id},
        version=2,
    ).add_to_hass(hass)
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: "test", CONF_LOCATION_ENTITY: own_entity.id},
        version=2,
    )
    config_entry.add_to_hass(hass)

    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "test", CONF_LOCATION_ENTITY: other_entity.entity_id},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert config_entry.data[CONF_LOCATION_ENTITY] == own_entity.id
