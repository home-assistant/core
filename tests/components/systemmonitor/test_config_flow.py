"""Test the System Monitor config flow."""

from unittest.mock import AsyncMock, Mock

from psutil._ntuples import sdiskpart
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_capture_events

from homeassistant import config_entries
from homeassistant.components.systemmonitor.const import CONF_PROCESS, DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er


async def test_form(hass: HomeAssistant, mock_setup_entry: AsyncMock) -> None:
    """Test we get the form."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["step_id"] == "user"
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"] == {}

    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_already_configured(hass: HomeAssistant) -> None:
    """Test abort when already configured."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        source=config_entries.SOURCE_USER,
        options={},
    )
    config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def test_add_and_remove_processes(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test adding and removing process sensors."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        source=config_entries.SOURCE_USER,
        data={},
        options={},
        entry_id="1",
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_PROCESS: ["systemd"],
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        "binary_sensor": {
            CONF_PROCESS: ["systemd"],
        }
    }

    # Add another
    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_PROCESS: ["systemd", "octave-cli"],
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        "binary_sensor": {
            CONF_PROCESS: ["systemd", "octave-cli"],
        },
    }

    assert (
        entity_registry.async_get("binary_sensor.system_monitor_process_systemd")
        is not None
    )
    assert (
        entity_registry.async_get("binary_sensor.system_monitor_process_octave_cli")
        is not None
    )

    # Remove one
    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_PROCESS: ["systemd"],
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        "binary_sensor": {
            CONF_PROCESS: ["systemd"],
        },
    }

    # Remove last
    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_PROCESS: [],
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        "binary_sensor": {CONF_PROCESS: []},
    }

    assert (
        entity_registry.async_get("binary_sensor.systemmonitor_process_systemd") is None
    )
    assert (
        entity_registry.async_get("binary_sensor.systemmonitor_process_octave_cli")
        is None
    )


async def test_remove_legacy_resources(
    hass: HomeAssistant,
    mock_added_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test removing resources imported from YAML."""
    not_mounted = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, "disk_use_percent_home_notexist"
    )
    mounted = entity_registry.async_get_entity_id("sensor", DOMAIN, "disk_use_percent")
    assert not_mounted
    assert mounted

    result = await hass.config_entries.options.async_init(
        mock_added_config_entry.entry_id
    )
    assert "legacy" in result["data_schema"].schema

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_PROCESS: ["python3", "pip"],
            "legacy": {
                "resources": [
                    "disk_use_percent_/",
                    "disk_use_percent_/home/notexist/",
                    "network_out_eth0",
                ]
            },
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["resources"] == [
        "disk_use_percent_/",
        "disk_use_percent_/home/notexist/",
        "network_out_eth0",
    ]
    assert entity_registry.async_get(not_mounted)

    result = await hass.config_entries.options.async_init(
        mock_added_config_entry.entry_id
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_PROCESS: ["python3", "pip"],
            "legacy": {"resources": ["disk_use_percent_/", "network_out_eth0"]},
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["resources"] == ["disk_use_percent_/", "network_out_eth0"]
    # The disk that is not mounted is only created from the resource
    assert entity_registry.async_get(not_mounted) is None
    assert entity_registry.async_get(mounted)

    result = await hass.config_entries.options.async_init(
        mock_added_config_entry.entry_id
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={CONF_PROCESS: ["python3", "pip"], "legacy": {"resources": []}},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert "resources" not in result["data"]
    assert entity_registry.async_get(mounted)

    result = await hass.config_entries.options.async_init(
        mock_added_config_entry.entry_id
    )
    assert "legacy" not in result["data_schema"].schema


@pytest.mark.usefixtures("mock_os")
async def test_remove_legacy_resources_keeps_mounted_disks(
    hass: HomeAssistant,
    mock_psutil: Mock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test removing resources of mounted disks keeps their entities."""
    mock_psutil.disk_partitions.return_value.append(
        sdiskpart("test3", "/media/my_disk", "ext4", "")
    )
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        options={
            "binary_sensor": {"process": []},
            "resources": [
                "disk_use_percent_/media/my_disk",
                "disk_use_percent_/media/share/",
            ],
        },
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert entity_registry.async_get_entity_id(
        "sensor", DOMAIN, "disk_use_percent_media_my_disk"
    )
    assert entity_registry.async_get_entity_id(
        "sensor", DOMAIN, "disk_use_percent_media_share"
    )
    events = async_capture_events(hass, er.EVENT_ENTITY_REGISTRY_UPDATED)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={CONF_PROCESS: [], "legacy": {"resources": []}},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert not [event for event in events if event.data["action"] == "remove"]


@pytest.mark.usefixtures("mock_os", "mock_psutil")
async def test_remove_legacy_resources_keeps_shared_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test removing a resource keeps the entity it shares with a kept resource."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        options={
            "binary_sensor": {"process": []},
            "resources": [
                "disk_use_percent_/media/frigate",
                "disk_use_percent_/media/FRIGATE",
            ],
        },
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert entity_registry.async_get_entity_id(
        "sensor", DOMAIN, "disk_use_percent_media_frigate"
    )
    events = async_capture_events(hass, er.EVENT_ENTITY_REGISTRY_UPDATED)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_PROCESS: [],
            "legacy": {"resources": ["disk_use_percent_/media/frigate"]},
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert not [event for event in events if event.data["action"] == "remove"]


async def test_remove_legacy_resources_not_loaded(
    hass: HomeAssistant,
    mock_added_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test disks can only be removed while the entry is loaded."""
    resources = mock_added_config_entry.options["resources"]
    not_mounted = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, "disk_use_percent_home_notexist"
    )
    assert not_mounted
    await hass.config_entries.async_unload(mock_added_config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(
        mock_added_config_entry.entry_id
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_PROCESS: ["python3", "pip"],
            "legacy": {"resources": ["disk_use_percent_/", "network_out_eth0"]},
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "disk_removal_not_loaded"}
    assert mock_added_config_entry.options["resources"] == resources
    # Without the coordinator it is not known if the disk is mounted
    assert entity_registry.async_get(not_mounted)

    # Resources that are not disks have no entity of their own to remove
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_PROCESS: ["python3", "pip"],
            "legacy": {
                "resources": ["disk_use_percent_/", "disk_use_percent_/home/notexist/"]
            },
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["resources"] == [
        "disk_use_percent_/",
        "disk_use_percent_/home/notexist/",
    ]
