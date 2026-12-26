"""Tests for the Modbus config flow."""

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.modbus.const import (
    CONF_DATA_TYPE,
    CONF_DEVICE_ADDRESS,
    CONF_ENTITY_PLATFORM,
    CONF_TITLE,
    DATA_MODBUS_HUBS,
    DOMAIN,
    SUBENTRY_TYPE_DEVICE,
    TCP,
)
from homeassistant.components.modbus.schemas import CONFIG_SCHEMA
from homeassistant.components.modbus.services import ModbusService
from homeassistant.config_entries import (
    SOURCE_IMPORT,
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    FlowType,
)
from homeassistant.const import (
    CONF_ADDRESS,
    CONF_DELAY,
    CONF_ENTITIES,
    CONF_HOST,
    CONF_NAME,
    CONF_PORT,
    CONF_SENSORS,
    CONF_TIMEOUT,
    CONF_TYPE,
    STATE_UNAVAILABLE,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util


async def test_user_flow_adds_connection_and_sensor(
    hass: HomeAssistant, mock_pymodbus: AsyncMock
) -> None:
    """A user can configure a connection and its first sensor from the UI."""
    with patch("homeassistant.components.modbus.async_setup_entry", return_value=None):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        assert result["type"] is FlowResultType.MENU

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": TCP}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == TCP

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.10", CONF_PORT: 502}
        )

        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["title"] == "tcp 192.0.2.10:502"
        assert result["data"] == {
            "name": "tcp 192.0.2.10:502",
            "type": TCP,
            CONF_HOST: "192.0.2.10",
            CONF_PORT: 502,
            "timeout": 3,
            "delay": 0,
        }

        next_flow_type, next_flow_id = result["next_flow"]
        assert next_flow_type is FlowType.CONFIG_SUBENTRIES_FLOW
        result = await hass.config_entries.subentries.async_configure(
            next_flow_id, {CONF_TITLE: "Boiler"}
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"next_step_id": "sensor"}
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            {
                CONF_TITLE: "Supply temperature",
                CONF_ADDRESS: 100,
                CONF_DEVICE_ADDRESS: 1,
            },
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"next_step_id": "finish"}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Boiler"
    entity = result["data"][CONF_ENTITIES][0]
    assert entity[CONF_ENTITY_PLATFORM] == "sensor"
    assert entity[CONF_DATA_TYPE] == "int16"


async def test_yaml_is_imported_and_creates_deprecation_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_pymodbus: AsyncMock,
) -> None:
    """YAML creates a config entry and an actionable deprecation repair."""
    config = {
        DOMAIN: {
            "name": "yaml_hub",
            "type": TCP,
            CONF_HOST: "192.0.2.11",
            CONF_PORT: 502,
            CONF_SENSORS: [{CONF_NAME: "Temperature", CONF_ADDRESS: 0}],
        }
    }

    assert await async_setup_component(hass, DOMAIN, config)
    await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].source == SOURCE_IMPORT
    assert entries[0].data[CONF_NAME] == "yaml_hub"
    issue = issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )
    assert issue is not None
    assert issue.breaks_in_ha_version == "2027.7.0"


async def _async_poll(hass: HomeAssistant) -> None:
    """Run the first update of the entities."""
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1))
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_config_entry_lifecycle(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_pymodbus: AsyncMock,
) -> None:
    """Adding a device reloads the entry and unloading closes the hub."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_NAME: "hub",
            CONF_TYPE: TCP,
            CONF_HOST: "192.0.2.10",
            CONF_PORT: 502,
            CONF_TIMEOUT: 3,
            CONF_DELAY: 0,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_DEVICE), context={"source": SOURCE_USER}
    )
    for user_input in (
        {CONF_TITLE: "Boiler"},
        {"next_step_id": "sensor"},
        {CONF_TITLE: "Supply temperature", CONF_ADDRESS: 100},
        {"next_step_id": "finish"},
    ):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input
        )
    await hass.async_block_till_done()
    await _async_poll(hass)

    [registry_entry] = er.async_entries_for_config_entry(
        entity_registry, entry.entry_id
    )
    assert hass.states.get(registry_entry.entity_id).state == "0"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(registry_entry.entity_id).state == STATE_UNAVAILABLE
    assert "hub" not in hass.data[DATA_MODBUS_HUBS]
    mock_pymodbus.close.assert_called()


async def test_imported_hub_works_without_yaml(
    hass: HomeAssistant, mock_pymodbus: AsyncMock
) -> None:
    """An imported entry takes over once the YAML is removed."""
    data = CONFIG_SCHEMA(
        {
            DOMAIN: {
                CONF_NAME: "yaml_hub",
                CONF_TYPE: TCP,
                CONF_HOST: "192.0.2.11",
                CONF_PORT: 502,
                CONF_SENSORS: [{CONF_NAME: "Temperature", CONF_ADDRESS: 0}],
            }
        }
    )[DOMAIN][0]
    entry = MockConfigEntry(domain=DOMAIN, source=SOURCE_IMPORT, data=data)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await _async_poll(hass)

    assert hass.states.get("sensor.temperature").state == "0"


async def test_yaml_managed_hub_rejects_devices(
    hass: HomeAssistant, mock_pymodbus: AsyncMock
) -> None:
    """Devices cannot be added while YAML owns the hub."""
    config = {
        DOMAIN: {
            CONF_NAME: "yaml_hub",
            CONF_TYPE: TCP,
            CONF_HOST: "192.0.2.11",
            CONF_PORT: 502,
            CONF_SENSORS: [{CONF_NAME: "Temperature", CONF_ADDRESS: 0}],
        }
    }
    assert await async_setup_component(hass, DOMAIN, config)
    await hass.async_block_till_done()
    [entry] = hass.config_entries.async_entries(DOMAIN)

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_DEVICE), context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "yaml_managed"


def _raw_config(address: int) -> dict:
    """Return a YAML config with one sensor."""
    return {
        DOMAIN: {
            CONF_NAME: "yaml_hub",
            CONF_TYPE: TCP,
            CONF_HOST: "192.0.2.11",
            CONF_PORT: 502,
            CONF_SENSORS: [{CONF_NAME: "Temperature", CONF_ADDRESS: address}],
        }
    }


def _yaml_config(address: int) -> dict:
    """Return the validated YAML config."""
    return CONFIG_SCHEMA(_raw_config(address))


async def test_reload_syncs_imported_entry(
    hass: HomeAssistant, mock_pymodbus: AsyncMock
) -> None:
    """A YAML reload updates the imported entry."""
    assert await async_setup_component(hass, DOMAIN, _raw_config(0))
    await hass.async_block_till_done()

    with patch(
        "homeassistant.components.modbus.services.async_integration_yaml_config",
        return_value=_yaml_config(5),
    ):
        await hass.services.async_call(DOMAIN, ModbusService.RELOAD, blocking=True)
        await hass.async_block_till_done()

    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert entry.data[CONF_SENSORS][0][CONF_ADDRESS] == 5


async def test_reload_keeps_config_entry_hubs(
    hass: HomeAssistant, mock_pymodbus: AsyncMock
) -> None:
    """A YAML reload does not drop the hubs of config entries."""
    data = _yaml_config(0)[DOMAIN][0]
    entry = MockConfigEntry(domain=DOMAIN, data=data)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    with patch(
        "homeassistant.components.modbus.services.async_integration_yaml_config",
        return_value={},
    ):
        await hass.services.async_call(DOMAIN, ModbusService.RELOAD, blocking=True)
        await hass.async_block_till_done()

    assert "yaml_hub" in hass.data[DATA_MODBUS_HUBS]
    assert hass.states.get("sensor.temperature")


async def test_user_flow_cannot_connect(
    hass: HomeAssistant, mock_pymodbus: AsyncMock
) -> None:
    """The flow recovers once the device is reachable."""
    mock_pymodbus.connect.return_value = False
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    for user_input in ({"next_step_id": TCP}, {CONF_HOST: "192.0.2.10"}):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )

    assert result["errors"] == {"base": "cannot_connect"}

    mock_pymodbus.connect.return_value = True
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "192.0.2.10"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_edit_entity(hass: HomeAssistant) -> None:
    """Editing an entity keeps its unique ID."""
    entity = {
        CONF_ENTITY_PLATFORM: "sensor",
        CONF_NAME: "Temperature",
        CONF_ADDRESS: 1,
        "unique_id": "abc",
    }
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "hub"},
        subentries_data=[
            {
                "data": {CONF_ENTITIES: [entity]},
                "subentry_type": SUBENTRY_TYPE_DEVICE,
                "title": "Boiler",
                "unique_id": None,
            }
        ],
    )
    entry.add_to_hass(hass)
    [subentry_id] = entry.subentries

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_DEVICE),
        context={"source": SOURCE_RECONFIGURE, "subentry_id": subentry_id},
    )
    for user_input in (
        {"next_step_id": "edit"},
        {CONF_ENTITIES: "0"},
        {CONF_TITLE: "Temperature", CONF_ADDRESS: 7},
        {"next_step_id": "finish"},
    ):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input
        )

    assert result["reason"] == "reconfigure_successful"
    [saved] = entry.subentries[subentry_id].data[CONF_ENTITIES]
    assert saved[CONF_ADDRESS] == 7
    assert saved["unique_id"] == "abc"


async def test_reload_does_not_restore_removed_hub(
    hass: HomeAssistant, mock_pymodbus: AsyncMock
) -> None:
    """A hub removed during the reload is not registered again."""
    entry = MockConfigEntry(domain=DOMAIN, data=_yaml_config(0)[DOMAIN][0])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    async def _remove_entry(*args: object) -> None:
        await hass.config_entries.async_remove(entry.entry_id)

    other = CONFIG_SCHEMA(
        {
            DOMAIN: {
                **_raw_config(0)[DOMAIN],
                CONF_NAME: "other",
                CONF_HOST: "192.0.2.12",
            }
        }
    )
    with (
        patch(
            "homeassistant.components.modbus.services.async_integration_yaml_config",
            return_value=other,
        ),
        patch(
            "homeassistant.components.modbus.services.async_import_yaml_hubs",
            side_effect=_remove_entry,
        ),
    ):
        await hass.services.async_call(DOMAIN, ModbusService.RELOAD, blocking=True)
        await hass.async_block_till_done()

    assert set(hass.data[DATA_MODBUS_HUBS]) == {"other"}


async def test_reload_rejects_hub_of_entry_in_setup(
    hass: HomeAssistant, mock_pymodbus: AsyncMock
) -> None:
    """A YAML hub cannot take the endpoint of an entry still setting up."""
    assert await async_setup_component(hass, DOMAIN, {})
    entry = MockConfigEntry(domain=DOMAIN, data=_yaml_config(0)[DOMAIN][0])
    entry.add_to_hass(hass)
    forwarding = asyncio.Event()
    release = asyncio.Event()

    async def _forward(*args: object) -> None:
        forwarding.set()
        await release.wait()

    other = CONFIG_SCHEMA({DOMAIN: {**_raw_config(0)[DOMAIN], CONF_NAME: "other"}})
    with patch.object(
        hass.config_entries, "async_forward_entry_setups", side_effect=_forward
    ):
        setup = hass.async_create_task(hass.config_entries.async_setup(entry.entry_id))
        await forwarding.wait()
        with patch(
            "homeassistant.components.modbus.services.async_integration_yaml_config",
            return_value=other,
        ):
            await hass.services.async_call(DOMAIN, ModbusService.RELOAD, blocking=True)

        assert set(hass.data[DATA_MODBUS_HUBS]) == {"yaml_hub"}
        release.set()
        assert await setup
