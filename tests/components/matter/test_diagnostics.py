"""Test the Matter diagnostics platform."""

from typing import Any
from unittest.mock import MagicMock

from matter_server.client.models.node import MatterNode
from matter_server.common.helpers.util import dataclass_from_dict
from matter_server.common.models import ServerDiagnostics
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_load_json_object_fixture,
    load_json_object_fixture,
)
from pytest_homeassistant.components.diagnostics import (
    get_diagnostics_for_config_entry,
    get_diagnostics_for_device,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.components.matter.const import DOMAIN
from homeassistant.components.matter.diagnostics import (
    SERVER_INFO_TO_REDACT,
    redact_matter_attributes,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr


@pytest.fixture(name="config_entry_diagnostics")
def config_entry_diagnostics_fixture() -> dict[str, Any]:
    """Fixture for config entry diagnostics."""
    return load_json_object_fixture("config_entry_diagnostics.json", DOMAIN)


@pytest.fixture(name="config_entry_diagnostics_redacted")
def config_entry_diagnostics_redacted_fixture() -> dict[str, Any]:
    """Fixture for redacted config entry diagnostics."""
    return load_json_object_fixture("config_entry_diagnostics_redacted.json", DOMAIN)


@pytest.fixture(name="device_diagnostics")
def device_diagnostics_fixture() -> dict[str, Any]:
    """Fixture for device diagnostics."""
    return load_json_object_fixture("nodes/device_diagnostics.json", DOMAIN)


@pytest.mark.parametrize(
    ("fixture", "redacted_paths"),
    [
        pytest.param(
            "device_diagnostics",
            {"0/40/6", "0/40/15", "0/40/18", "0/49/6", "0/51/0", "0/54/0"},
            id="wifi",
        ),
        pytest.param(
            "mock_fan",
            {"0/40/5", "0/40/6", "0/49/1", "0/49/6", "0/53/2", "0/53/3", "0/53/4"},
            id="thread",
        ),
        pytest.param(
            "mock_closure_covering_lift",
            {
                "0/40/6",
                "0/40/18",
                "0/49/1",
                "0/49/6",
                "0/51/0",
                "0/53/2",
                "0/53/3",
                "0/53/4",
                "0/53/5",
            },
            id="thread_mesh_local_prefix",
        ),
        pytest.param(
            "mock_composed_bridge",
            {
                "0/40/5",
                "0/40/6",
                "0/40/15",
                "0/40/18",
                "0/49/1",
                "0/51/0",
                "2/57/5",
                "2/57/15",
                "2/57/18",
            },
            id="composed_bridge",
        ),
        pytest.param(
            "mock_meter_identification",
            {"0/40/5", "0/40/6", "0/40/15", "0/40/18", "1/2822/1", "1/2822/2"},
            id="meter_identification",
        ),
        pytest.param(
            "mock_bridge_rooms",
            {
                "0/40/5",
                "0/40/6",
                "0/40/15",
                "0/40/18",
                *(
                    f"{endpoint}/57/{attribute}"
                    for endpoint in range(2, 9)
                    for attribute in (5, 15)
                ),
            },
            id="bridge",
        ),
    ],
)
async def test_matter_attribute_redact(
    hass: HomeAssistant, fixture: str, redacted_paths: set[str]
) -> None:
    """Test that only non-empty attributes identifying the user are redacted."""
    node_data = await async_load_json_object_fixture(
        hass, f"nodes/{fixture}.json", DOMAIN
    )

    redacted_node_data = redact_matter_attributes(node_data)

    assert {
        path
        for path, value in redacted_node_data["attributes"].items()
        if value == REDACTED
    } == redacted_paths
    assert {
        path: value
        for path, value in redacted_node_data["attributes"].items()
        if path not in redacted_paths
    } == {
        path: value
        for path, value in node_data["attributes"].items()
        if path not in redacted_paths
    }


async def test_config_entry_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    matter_client: MagicMock,
    integration: MockConfigEntry,
    config_entry_diagnostics: dict[str, Any],
    config_entry_diagnostics_redacted: dict[str, Any],
) -> None:
    """Test the config entry level diagnostics."""
    matter_client.get_diagnostics.return_value = dataclass_from_dict(
        ServerDiagnostics, config_entry_diagnostics
    )

    diagnostics = await get_diagnostics_for_config_entry(hass, hass_client, integration)

    assert diagnostics == config_entry_diagnostics_redacted


@pytest.mark.parametrize("node_fixture", ["device_diagnostics"])
async def test_device_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
    config_entry_diagnostics: dict[str, Any],
    device_diagnostics: dict[str, Any],
    matter_node: MatterNode,
) -> None:
    """Test the device diagnostics."""
    system_info_dict = config_entry_diagnostics["info"]
    device_diagnostics_redacted = {
        "server_info": async_redact_data(system_info_dict, SERVER_INFO_TO_REDACT),
        "node": redact_matter_attributes(device_diagnostics),
    }
    server_diagnostics_response = {
        "info": system_info_dict,
        "nodes": [device_diagnostics],
        "events": [],
    }
    server_diagnostics = dataclass_from_dict(
        ServerDiagnostics, server_diagnostics_response
    )
    matter_client.get_diagnostics.return_value = server_diagnostics
    config_entry = hass.config_entries.async_entries(DOMAIN)[0]
    device = dr.async_entries_for_config_entry(device_registry, config_entry.entry_id)[
        0
    ]
    assert device

    diagnostics = await get_diagnostics_for_device(
        hass, hass_client, config_entry, device
    )
    assert diagnostics == device_diagnostics_redacted
