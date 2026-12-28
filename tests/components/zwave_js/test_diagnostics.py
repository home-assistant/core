"""Test the Z-Wave JS diagnostics."""

import copy
from typing import Any, cast
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import (
    get_diagnostics_for_config_entry,
    get_diagnostics_for_device,
)
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion
from zwave_js_server.const import CommandClass
from zwave_js_server.event import Event
from zwave_js_server.model.node import Node
from zwave_js_server.util.node import dump_node_state

from homeassistant.components.zwave_js.const import DOMAIN
from homeassistant.components.zwave_js.diagnostics import (
    REDACTED,
    ZwaveValueMatcher,
    async_get_device_diagnostics,
)
from homeassistant.components.zwave_js.helpers import (
    get_device_id,
    get_value_id_from_unique_id,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .common import PROPERTY_ULTRAVIOLET


async def test_config_entry_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    integration,
    config_entry_diagnostics,
    config_entry_diagnostics_redacted,
) -> None:
    """Test the config entry level diagnostics data dump."""
    with patch(
        "homeassistant.components.zwave_js.diagnostics.dump_msgs",
        return_value=config_entry_diagnostics,
    ):
        diagnostics = await get_diagnostics_for_config_entry(
            hass, hass_client, integration
        )
        assert diagnostics == config_entry_diagnostics_redacted


async def test_config_entry_diagnostics_redacts_secret_value(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    integration: MockConfigEntry,
    config_entry_diagnostics: list[dict[str, Any]],
    config_entry_diagnostics_redacted: dict[str, Any],
) -> None:
    """Test config entry diagnostics redact a secret value and nothing else in it."""
    # Mark the same value as secret in the server state and in the expected output
    values, expected_values = (
        messages[-1]["result"]["state"]["nodes"][1]["values"]
        for messages in (
            config_entry_diagnostics,
            config_entry_diagnostics_redacted["messages"],
        )
    )
    index = next(
        index
        for index, value in enumerate(values)
        if value["commandClass"] == CommandClass.BATTERY
        and value["property"] == "level"
    )
    values[index]["metadata"]["secret"] = True
    expected_values[index]["metadata"]["secret"] = True
    expected_values[index]["value"] = REDACTED

    with patch(
        "homeassistant.components.zwave_js.diagnostics.dump_msgs",
        return_value=config_entry_diagnostics,
    ):
        diagnostics = await get_diagnostics_for_config_entry(
            hass, hass_client, integration
        )

    assert diagnostics == config_entry_diagnostics_redacted


async def test_device_diagnostics(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    client,
    multisensor_6,
    integration,
    hass_client: ClientSessionGenerator,
    version_state,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the device level diagnostics data dump."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, multisensor_6), integration.entry_id
    )
    assert device

    # Create mock config entry for fake entity
    mock_config_entry = MockConfigEntry(domain="test_integration")
    mock_config_entry.add_to_hass(hass)

    # Add an entity entry to the device that is not part of this config entry
    entity_registry.async_get_or_create(
        "test",
        "test_integration",
        "test_unique_id",
        suggested_object_id="unrelated_entity",
        config_entry=mock_config_entry,
        device_id=device.id,
    )
    assert entity_registry.async_get("test.unrelated_entity")

    # Update a value and ensure it is reflected in the node state
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": multisensor_6.node_id,
            "args": {
                "commandClassName": "Multilevel Sensor",
                "commandClass": 49,
                "endpoint": 0,
                "property": PROPERTY_ULTRAVIOLET,
                "newValue": 1,
                "prevValue": 0,
                "propertyName": PROPERTY_ULTRAVIOLET,
            },
        },
    )
    multisensor_6.receive_event(event)

    diagnostics_data = await get_diagnostics_for_device(
        hass, hass_client, integration, device
    )
    assert diagnostics_data["versionInfo"] == {
        "driverVersion": version_state["driverVersion"],
        "serverVersion": version_state["serverVersion"],
        "minSchemaVersion": 0,
        "maxSchemaVersion": 0,
    }
    # Assert that we only have the entities that were discovered for this device
    # Entities that are created outside of discovery (e.g. node status sensor and
    # ping button) as well as helper entities created from other integrations should
    # not be in dump.
    assert diagnostics_data == snapshot

    assert any(
        entity_entry.entity_id == "test.unrelated_entity"
        for entity_entry in er.async_entries_for_device(entity_registry, device.id)
    )
    # Explicitly check that the entity that is not part of this config entry is not
    # in the dump.
    diagnostics_entities = cast(list[dict[str, Any]], diagnostics_data["entities"])
    assert not any(
        entity["entity_id"] == "test.unrelated_entity"
        for entity in diagnostics_entities
    )
    assert diagnostics_data["state"] == {
        **multisensor_6.data,
        "values": {
            value_id: val.data for value_id, val in multisensor_6.values.items()
        },
        "endpoints": {
            str(idx): endpoint.data for idx, endpoint in multisensor_6.endpoints.items()
        },
    }


async def test_device_diagnostics_error(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry, integration
) -> None:
    """Test the device diagnostics raises exception when an invalid device is used."""
    device = device_registry.async_get_or_create(
        config_entry_id=integration.entry_id, identifiers={("test", "test")}
    )
    with pytest.raises(ValueError):
        await async_get_device_diagnostics(hass, integration, device)


async def test_device_diagnostics_hardware_only_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    multisensor_6: Node,
    integration: MockConfigEntry,
) -> None:
    """Test device diagnostics of a device with only a hardware identifier raises."""
    # A leftover device that only has a hardware identifier.
    kept_device = device_registry.async_get_or_create(
        config_entry_id=integration.entry_id,
        identifiers={
            (DOMAIN, f"{get_device_id(client.driver, multisensor_6)[1]}-0:0:0")
        },
    )

    with pytest.raises(ValueError, match="can't be found"):
        await async_get_device_diagnostics(hass, integration, kept_device)


async def test_empty_zwave_value_matcher() -> None:
    """Test empty ZwaveValueMatcher is invalid."""
    with pytest.raises(ValueError):
        ZwaveValueMatcher()


async def test_device_diagnostics_missing_primary_value(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    client,
    multisensor_6,
    integration,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test that device diagnostics handles an entity with a missing primary value."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, multisensor_6), integration.entry_id
    )
    assert device

    entity_id = "sensor.multisensor_6_air_temperature"
    entry = entity_registry.async_get(entity_id)
    assert entry

    # check that the primary value for the entity exists in the diagnostics
    diagnostics_data = await get_diagnostics_for_device(
        hass, hass_client, integration, device
    )

    value = multisensor_6.values.get(get_value_id_from_unique_id(entry.unique_id))
    assert value

    diagnostics_entities = cast(list[dict[str, Any]], diagnostics_data["entities"])
    air_entity = next(x for x in diagnostics_entities if x["entity_id"] == entity_id)

    assert air_entity["value_id"] == value.value_id
    assert air_entity["primary_value"] == {
        "command_class": value.command_class,
        "command_class_name": value.command_class_name,
        "endpoint": value.endpoint,
        "property": value.property_,
        "property_name": value.property_name,
        "property_key": value.property_key,
        "property_key_name": value.property_key_name,
    }

    # make the entity's primary value go missing
    event = Event(
        type="value removed",
        data={
            "source": "node",
            "event": "value removed",
            "nodeId": multisensor_6.node_id,
            "args": {
                "commandClassName": value.command_class_name,
                "commandClass": value.command_class,
                "endpoint": value.endpoint,
                "property": value.property_,
                "prevValue": 0,
                "propertyName": value.property_name,
            },
        },
    )
    multisensor_6.receive_event(event)

    diagnostics_data = await get_diagnostics_for_device(
        hass, hass_client, integration, device
    )

    diagnostics_entities = cast(list[dict[str, Any]], diagnostics_data["entities"])
    air_entity = next(x for x in diagnostics_entities if x["entity_id"] == entity_id)

    assert air_entity["value_id"] == value.value_id
    assert air_entity["primary_value"] is None


async def test_device_diagnostics_secret_value(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    multisensor_6_state,
    integration,
    hass_client: ClientSessionGenerator,
    version_state,
) -> None:
    """Test that secret value in device level diagnostics gets redacted."""

    def _find_ultraviolet_val(data: dict) -> dict:
        """Find ultraviolet property value in data."""
        return next(
            val
            for val in (
                data["values"]
                if isinstance(data["values"], list)
                else data["values"].values()
            )
            if val["commandClass"] == CommandClass.SENSOR_MULTILEVEL
            and val["property"] == PROPERTY_ULTRAVIOLET
        )

    node_state = copy.deepcopy(multisensor_6_state)
    # Force a value to be secret so we can check if it gets redacted
    secret_value = _find_ultraviolet_val(node_state)
    secret_value["metadata"]["secret"] = True
    node = Node(client, node_state)
    client.driver.controller.nodes[node.node_id] = node
    client.driver.controller.emit("node added", {"node": node})
    await hass.async_block_till_done()
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, node), integration.entry_id
    )
    assert device

    diagnostics_data = await get_diagnostics_for_device(
        hass, hass_client, integration, device
    )
    diagnostics_node_state = cast(dict[str, Any], diagnostics_data["state"])
    test_value = _find_ultraviolet_val(diagnostics_node_state)
    assert test_value["value"] == REDACTED


async def test_device_diagnostics_keeps_node_data_unredacted(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    lock_schlage_be469: Node,
    integration: MockConfigEntry,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test device diagnostics redact only the download and leave the node as it was."""
    node = lock_schlage_be469
    node.data["location"] = "Front door"
    user_code = next(
        value
        for value in node.values.values()
        if value.command_class == CommandClass.USER_CODE
        and value.property_ == "userCode"
        and value.value
    )
    state_before = copy.deepcopy(dump_node_state(node))
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, node), integration.entry_id
    )
    assert device

    diagnostics_data = await get_diagnostics_for_device(
        hass, hass_client, integration, device
    )

    # The download must be redacted, or the comparison below proves nothing
    diagnostics_state = cast(dict[str, Any], diagnostics_data["state"])
    assert diagnostics_state["location"] == REDACTED
    assert diagnostics_state["values"][user_code.value_id]["value"] == REDACTED

    assert dump_node_state(node) == state_before


@pytest.mark.parametrize("platforms", [[Platform.SENSOR]])
async def test_device_diagnostics_includes_child_device_entities(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client,
    climate_heatit_z_trm3,
    integration,
    hass_client: ClientSessionGenerator,
) -> None:
    """Test device diagnostics includes entities on endpoint child devices.

    When a node has labeled, colliding endpoints, those entities live on endpoint child
    devices. They must still appear in the node device's diagnostics dump.
    """
    node_device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, climate_heatit_z_trm3), integration.entry_id
    )
    assert node_device

    diagnostics_data = await get_diagnostics_for_device(
        hass, hass_client, integration, node_device
    )

    diagnostics_entities = cast(list[dict[str, Any]], diagnostics_data["entities"])
    entity_ids = [e["entity_id"] for e in diagnostics_entities]
    # The air temperature sensors living on endpoint child devices appear in the dump.
    assert "sensor.floor_thermostat_room_sensor_air_temperature" in entity_ids
    assert "sensor.floor_thermostat_external_sensor_air_temperature" in entity_ids
    assert "sensor.floor_thermostat_floor_sensor_air_temperature" in entity_ids
