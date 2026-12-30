"""Define test fixtures for RainMachine."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    load_json_array_fixture,
    load_json_object_fixture,
)

from homeassistant.components.rainmachine.const import DOMAIN
from homeassistant.const import CONF_IP_ADDRESS, CONF_PASSWORD, CONF_PORT, CONF_SSL
from homeassistant.core import HomeAssistant


@pytest.fixture(name="client")
def client_fixture(controller: AsyncMock, controller_mac: str) -> AsyncMock:
    """Define a regenmaschine client."""
    return AsyncMock(load_local=AsyncMock(), controllers={controller_mac: controller})


@pytest.fixture(name="config")
def config_fixture() -> dict[str, Any]:
    """Define a config entry data fixture."""
    return {
        CONF_IP_ADDRESS: "192.168.1.100",
        CONF_PASSWORD: "password",
        CONF_PORT: 8080,
        CONF_SSL: True,
    }


@pytest.fixture(name="config_entry_version")
def config_entry_version_fixture() -> int:
    """Define a config entry version fixture."""
    return 2


@pytest.fixture(name="config_entry")
def config_entry_fixture(
    hass: HomeAssistant,
    config: dict[str, Any],
    controller_mac: str,
    config_entry_version: int,
) -> MockConfigEntry:
    """Define a config entry fixture."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=controller_mac,
        data=config,
        entry_id="81bd010ed0a63b705f6da8407cb26d4b",
        version=config_entry_version,
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture(name="controller")
def controller_fixture(
    controller_mac,
    data_api_versions,
    data_diagnostics_current,
    data_machine_firmare_update_status,
    data_programs,
    data_provision_settings,
    data_restrictions_current,
    data_restrictions_universal,
    data_zones,
):
    """Define a regenmaschine controller."""
    controller = AsyncMock()
    controller.api_version = "4.5.0"
    controller.hardware_version = "3"
    controller.name = "12345"
    controller.mac = controller_mac
    controller.software_version = "4.0.925"

    controller.api.versions.return_value = data_api_versions
    controller.diagnostics.current.return_value = data_diagnostics_current
    controller.machine.get_firmware_update_status.return_value = (
        data_machine_firmare_update_status
    )
    controller.programs.all.return_value = data_programs
    controller.provisioning.settings.return_value = data_provision_settings
    controller.restrictions.current.return_value = data_restrictions_current
    controller.restrictions.universal.return_value = data_restrictions_universal
    controller.watering.queue.return_value = []
    controller.zones.all.return_value = data_zones

    return controller


@pytest.fixture(name="controller_mac")
def controller_mac_fixture() -> str:
    """Define a controller MAC address."""
    return "aa:bb:cc:dd:ee:ff"


@pytest.fixture(name="data_api_versions", scope="package")
def data_api_versions_fixture():
    """Define API version data."""
    return load_json_object_fixture("api_versions_data.json", "rainmachine")


@pytest.fixture(name="data_diagnostics_current", scope="package")
def data_diagnostics_current_fixture():
    """Define current diagnostics data."""
    return load_json_object_fixture("diagnostics_current_data.json", "rainmachine")


@pytest.fixture(name="data_machine_firmare_update_status", scope="package")
def data_machine_firmare_update_status_fixture():
    """Define machine firmware update status data."""
    return load_json_object_fixture(
        "machine_firmware_update_status_data.json", "rainmachine"
    )


@pytest.fixture(name="data_programs", scope="package")
def data_programs_fixture():
    """Define program data."""
    raw_data = load_json_array_fixture("programs_data.json", "rainmachine")
    # This replicate the process from `regenmaschine` to convert list to dict
    return {program["uid"]: program for program in raw_data}


@pytest.fixture(name="data_provision_settings", scope="package")
def data_provision_settings_fixture():
    """Define provisioning settings data."""
    return load_json_object_fixture("provision_settings_data.json", "rainmachine")


@pytest.fixture(name="data_restrictions_current", scope="package")
def data_restrictions_current_fixture():
    """Define current restrictions settings data."""
    return load_json_object_fixture("restrictions_current_data.json", "rainmachine")


@pytest.fixture(name="data_restrictions_universal", scope="package")
def data_restrictions_universal_fixture():
    """Define universal restrictions settings data."""
    return load_json_object_fixture("restrictions_universal_data.json", "rainmachine")


@pytest.fixture(name="data_zones", scope="package")
def data_zones_fixture():
    """Define zone data."""
    raw_data = load_json_array_fixture("zones_data.json", "rainmachine")
    # This replicate the process from `regenmaschine` to convert list to dict
    zone_details = load_json_array_fixture("zones_details.json", "rainmachine")

    zones: dict[int, dict[str, Any]] = {}
    for zone in raw_data:
        [extra] = [z for z in zone_details if z["uid"] == zone["uid"]]
        zones[zone["uid"]] = {**zone, **extra}

    return zones


@pytest.fixture(name="patch_rainmachine")
def patch_rainmachine_fixture(client: AsyncMock) -> Generator[None]:
    """Patch the RainMachine library."""
    with (
        patch("homeassistant.components.rainmachine.Client", return_value=client),
        patch(
            "homeassistant.components.rainmachine.config_flow.Client",
            return_value=client,
        ),
        patch(
            "homeassistant.components.rainmachine.PLATFORMS",
            [],
        ),
    ):
        yield


@pytest.fixture(name="setup_rainmachine")
async def setup_rainmachine_fixture(
    hass: HomeAssistant, config_entry: MockConfigEntry, patch_rainmachine: None
) -> None:
    """Define a fixture to set up RainMachine."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
