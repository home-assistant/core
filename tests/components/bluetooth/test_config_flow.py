"""Test the bluetooth config flow."""

from typing import Any
from unittest.mock import patch

import attr
from bluetooth_adapters import DEFAULT_ADDRESS, AdapterDetails
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import (
    FakeRemoteScanner,
    MockBleakClient,
    _get_manager,
)
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant import config_entries
from homeassistant.components.bluetooth import HaBluetoothConnector
from homeassistant.components.bluetooth.const import (
    CONF_ADAPTER,
    CONF_DETAILS,
    CONF_MODE,
    CONF_PASSIVE,
    CONF_SOURCE_CONFIG_ENTRY_ID,
    CONF_SOURCE_DEVICE_ID,
    CONF_SOURCE_DOMAIN,
    CONF_SOURCE_MODEL,
    DOMAIN,
)
from homeassistant.const import CONF_SOURCE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import area_registry as ar, device_registry as dr
from homeassistant.setup import async_setup_component


@pytest.mark.usefixtures(
    "macos_adapter", "mock_bleak_scanner_start", "mock_bluetooth_adapters"
)
async def test_options_flow_disabled_not_setup(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test options are disabled if the integration has not been setup."""
    await async_setup_component(hass, "config", {})
    entry = MockConfigEntry(
        domain=DOMAIN, data={}, options={}, unique_id=DEFAULT_ADDRESS
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    ws_client = await hass_ws_client(hass)

    await ws_client.send_json(
        {
            "id": 5,
            "type": "config_entries/get",
            "domain": "bluetooth",
        }
    )
    response = await ws_client.receive_json()
    assert response["result"][0]["supports_options"] is False
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("macos_adapter")
async def test_async_step_user_macos(hass: HomeAssistant) -> None:
    """Test setting up manually with one adapter on MacOS."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "single_adapter"
    with (
        patch("homeassistant.components.bluetooth.async_setup", return_value=True),
        patch(
            "homeassistant.components.bluetooth.async_setup_entry", return_value=None
        ) as mock_setup_entry,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={}
        )
    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "Apple Unknown MacOS Model (Core Bluetooth)"
    assert result2["data"] == {}
    assert result2["result"].unique_id == DEFAULT_ADDRESS
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("one_adapter")
async def test_async_step_user_linux_one_adapter(hass: HomeAssistant) -> None:
    """Test setting up manually with one adapter on Linux."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "single_adapter"
    assert result["description_placeholders"] == {
        "name": "hci0 (00:00:00:00:00:01)",
        "model": "Bluetooth Adapter 5.0 (cc01:aa01)",
        "manufacturer": "ACME",
    }
    with (
        patch("homeassistant.components.bluetooth.async_setup", return_value=True),
        patch(
            "homeassistant.components.bluetooth.async_setup_entry", return_value=None
        ) as mock_setup_entry,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={}
        )
    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "ACME Bluetooth Adapter 5.0 (00:00:00:00:00:01)"
    assert result2["data"] == {}
    assert result2["result"].unique_id == "00:00:00:00:00:01"
    assert len(mock_setup_entry.mock_calls) == 1


async def test_async_step_user_linux_crashed_adapter(
    hass: HomeAssistant, crashed_adapter: None
) -> None:
    """Test setting up manually with one crashed adapter on Linux."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_adapters"


@pytest.mark.usefixtures("two_adapters")
async def test_async_step_user_linux_two_adapters(hass: HomeAssistant) -> None:
    """Test setting up manually with two adapters on Linux."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "multiple_adapters"
    assert result["data_schema"].schema["adapter"].container == {
        "hci0": "hci0 (00:00:00:00:00:01) ACME Bluetooth Adapter 5.0 (cc01:aa01)",
        "hci1": "hci1 (00:00:00:00:00:02) ACME Bluetooth Adapter 5.0 (cc01:aa01)",
    }
    with (
        patch("homeassistant.components.bluetooth.async_setup", return_value=True),
        patch(
            "homeassistant.components.bluetooth.async_setup_entry", return_value=None
        ) as mock_setup_entry,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_ADAPTER: "hci1"}
        )
    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "ACME Bluetooth Adapter 5.0 (00:00:00:00:00:02)"
    assert result2["data"] == {}
    assert result2["result"].unique_id == "00:00:00:00:00:02"
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("macos_adapter")
async def test_async_step_user_only_allows_one(hass: HomeAssistant) -> None:
    """Test setting up manually with an existing entry."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DEFAULT_ADDRESS)
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_adapters"


async def test_async_step_integration_discovery(hass: HomeAssistant) -> None:
    """Test setting up from integration discovery."""

    details = AdapterDetails(
        address="00:00:00:00:00:01",
        sw_version="1.23.5",
        hw_version="1.2.3",
        manufacturer="ACME",
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_INTEGRATION_DISCOVERY},
        data={CONF_ADAPTER: "hci0", CONF_DETAILS: details},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["description_placeholders"] == {
        "name": "hci0 (00:00:00:00:00:01)",
        "model": "Unknown",
        "manufacturer": "ACME",
    }
    assert result["step_id"] == "single_adapter"
    with (
        patch("homeassistant.components.bluetooth.async_setup", return_value=True),
        patch(
            "homeassistant.components.bluetooth.async_setup_entry", return_value=None
        ) as mock_setup_entry,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={}
        )
    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "ACME Unknown (00:00:00:00:00:01)"
    assert result2["data"] == {}
    assert result2["result"].unique_id == "00:00:00:00:00:01"
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("one_adapter")
async def test_async_step_integration_discovery_during_onboarding_one_adapter(
    hass: HomeAssistant,
) -> None:
    """Test setting up from integration discovery during onboarding."""
    details = AdapterDetails(
        address="00:00:00:00:00:01",
        sw_version="1.23.5",
        hw_version="1.2.3",
        manufacturer="ACME",
    )

    with (
        patch("homeassistant.components.bluetooth.async_setup", return_value=True),
        patch(
            "homeassistant.components.bluetooth.async_setup_entry", return_value=None
        ) as mock_setup_entry,
        patch(
            "homeassistant.components.onboarding.async_is_onboarded",
            return_value=False,
        ) as mock_onboarding,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_INTEGRATION_DISCOVERY},
            data={CONF_ADAPTER: "hci0", CONF_DETAILS: details},
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "ACME Unknown (00:00:00:00:00:01)"
    assert result["data"] == {}
    assert result["result"].unique_id == "00:00:00:00:00:01"
    assert len(mock_setup_entry.mock_calls) == 1
    assert len(mock_onboarding.mock_calls) == 1


@pytest.mark.usefixtures("two_adapters")
async def test_async_step_integration_discovery_during_onboarding_two_adapters(
    hass: HomeAssistant,
) -> None:
    """Test setting up from integration discovery during onboarding."""
    details1 = AdapterDetails(
        address="00:00:00:00:00:01",
        sw_version="1.23.5",
        hw_version="1.2.3",
        manufacturer="ACME",
    )
    details2 = AdapterDetails(
        address="00:00:00:00:00:02",
        sw_version="1.23.5",
        hw_version="1.2.3",
        manufacturer="ACME",
    )

    with (
        patch("homeassistant.components.bluetooth.async_setup", return_value=True),
        patch(
            "homeassistant.components.bluetooth.async_setup_entry", return_value=None
        ) as mock_setup_entry,
        patch(
            "homeassistant.components.onboarding.async_is_onboarded",
            return_value=False,
        ) as mock_onboarding,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_INTEGRATION_DISCOVERY},
            data={CONF_ADAPTER: "hci0", CONF_DETAILS: details1},
        )
        result2 = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_INTEGRATION_DISCOVERY},
            data={CONF_ADAPTER: "hci1", CONF_DETAILS: details2},
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "ACME Unknown (00:00:00:00:00:01)"
    assert result["data"] == {}
    assert result["result"].unique_id == "00:00:00:00:00:01"

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "ACME Unknown (00:00:00:00:00:02)"
    assert result2["data"] == {}

    assert len(mock_setup_entry.mock_calls) == 2
    assert len(mock_onboarding.mock_calls) == 2


@pytest.mark.usefixtures("macos_adapter")
async def test_async_step_integration_discovery_during_onboarding(
    hass: HomeAssistant,
) -> None:
    """Test setting up from integration discovery during onboarding."""
    details = AdapterDetails(
        address=DEFAULT_ADDRESS,
        sw_version="1.23.5",
        hw_version="1.2.3",
        manufacturer="ACME",
    )

    with (
        patch("homeassistant.components.bluetooth.async_setup", return_value=True),
        patch(
            "homeassistant.components.bluetooth.async_setup_entry", return_value=None
        ) as mock_setup_entry,
        patch(
            "homeassistant.components.onboarding.async_is_onboarded",
            return_value=False,
        ) as mock_onboarding,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_INTEGRATION_DISCOVERY},
            data={CONF_ADAPTER: "Core Bluetooth", CONF_DETAILS: details},
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "ACME Unknown (Core Bluetooth)"
    assert result["data"] == {}
    assert result["result"].unique_id == DEFAULT_ADDRESS
    assert len(mock_setup_entry.mock_calls) == 1
    assert len(mock_onboarding.mock_calls) == 1


async def test_async_step_integration_discovery_already_exists(
    hass: HomeAssistant,
) -> None:
    """Test setting up from integration discovery when an entry already exists."""
    details = AdapterDetails(
        address="00:00:00:00:00:01",
        sw_version="1.23.5",
        hw_version="1.2.3",
        manufacturer="ACME",
    )

    entry = MockConfigEntry(domain=DOMAIN, unique_id="00:00:00:00:00:01")
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_INTEGRATION_DISCOVERY},
        data={CONF_ADAPTER: "hci0", CONF_DETAILS: details},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize("mode", ["auto", "active", "passive"])
@pytest.mark.usefixtures(
    "one_adapter", "mock_bleak_scanner_start", "mock_bluetooth_adapters"
)
async def test_options_flow_linux(hass: HomeAssistant, mode: str) -> None:
    """Test options on Linux."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        options={},
        unique_id="00:00:00:00:00:01",
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert result["errors"] is None

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={CONF_MODE: mode},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_MODE] == mode
    assert result["data"][CONF_PASSIVE] is (mode == "passive")
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("options", "expected_default"),
    [
        ({}, "auto"),
        ({CONF_PASSIVE: True}, "passive"),
        ({CONF_PASSIVE: False}, "active"),
        ({CONF_MODE: "passive"}, "passive"),
    ],
    ids=["fresh", "legacy_passive_true", "legacy_passive_false", "explicit_mode"],
)
@pytest.mark.usefixtures(
    "one_adapter", "mock_bleak_scanner_start", "mock_bluetooth_adapters"
)
async def test_options_flow_default_reflects_existing_options(
    hass: HomeAssistant, options: dict[str, Any], expected_default: str
) -> None:
    """Options form preselects the current mode, including legacy CONF_PASSIVE."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        options=options,
        unique_id="00:00:00:00:00:01",
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    schema = result["data_schema"].schema
    mode_key = next(k for k in schema if k == CONF_MODE)
    assert mode_key.default() == expected_default
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures(
    "macos_adapter", "mock_bleak_scanner_start", "mock_bluetooth_adapters"
)
async def test_options_flow_disabled_macos(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test options are disabled on MacOS."""
    await async_setup_component(hass, "config", {})
    entry = MockConfigEntry(
        domain=DOMAIN, data={}, options={}, unique_id=DEFAULT_ADDRESS
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    ws_client = await hass_ws_client(hass)

    await ws_client.send_json(
        {
            "id": 5,
            "type": "config_entries/get",
            "domain": "bluetooth",
        }
    )
    response = await ws_client.receive_json()
    assert response["result"][0]["supports_options"] is False
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures(
    "one_adapter", "mock_bleak_scanner_start", "mock_bluetooth_adapters"
)
async def test_options_flow_enabled_linux(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test options are enabled on Linux."""
    await async_setup_component(hass, "config", {})
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        options={},
        unique_id="00:00:00:00:00:01",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    ws_client = await hass_ws_client(hass)

    await ws_client.send_json(
        {
            "id": 5,
            "type": "config_entries/get",
            "domain": "bluetooth",
        }
    )
    response = await ws_client.receive_json()
    assert response["result"][0]["supports_options"] is True
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures(
    "one_adapter", "mock_bleak_scanner_start", "mock_bluetooth_adapters"
)
async def test_options_flow_remote_adapter(hass: HomeAssistant) -> None:
    """Test options are not available for remote adapters."""
    source_entry = MockConfigEntry(
        domain="test",
    )
    source_entry.add_to_hass(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_SOURCE: "BB:BB:BB:BB:BB:BB",
            CONF_SOURCE_DOMAIN: "test",
            CONF_SOURCE_MODEL: "test",
            CONF_SOURCE_CONFIG_ENTRY_ID: source_entry.entry_id,
        },
        options={},
        unique_id="BB:BB:BB:BB:BB:BB",
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "remote_adapters_not_supported"
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures(
    "one_adapter", "mock_bleak_scanner_start", "mock_bluetooth_adapters"
)
async def test_options_flow_local_no_passive_support(hass: HomeAssistant) -> None:
    """Test options are not available for local adapters without passive support."""
    source_entry = MockConfigEntry(
        domain="test",
    )
    source_entry.add_to_hass(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        options={},
        unique_id="BB:BB:BB:BB:BB:BB",
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    _get_manager()._adapters["hci0"]["passive_scan"] = False

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "local_adapters_no_passive_support"
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("one_adapter")
async def test_async_step_user_linux_adapter_replace_ignored(
    hass: HomeAssistant,
) -> None:
    """Test we can replace an ignored adapter from user flow."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="00:00:00:00:00:01",
        source=config_entries.SOURCE_IGNORE,
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "single_adapter"
    with (
        patch("homeassistant.components.bluetooth.async_setup", return_value=True),
        patch(
            "homeassistant.components.bluetooth.async_setup_entry", return_value=None
        ) as mock_setup_entry,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={}
        )
    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "ACME Bluetooth Adapter 5.0 (00:00:00:00:00:01)"
    assert result2["data"] == {}
    assert result2["result"].unique_id == "00:00:00:00:00:01"
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("enable_bluetooth")
async def test_async_step_integration_discovery_remote_adapter(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    area_registry: ar.AreaRegistry,
) -> None:
    """Test remote adapter configuration via integration discovery."""
    entry = MockConfigEntry(domain="test")
    entry.add_to_hass(hass)
    connector = (
        HaBluetoothConnector(MockBleakClient, "mock_bleak_client", lambda: False),
    )
    scanner = FakeRemoteScanner("esp32", "esp32", connector, True)
    manager = _get_manager()
    area_entry = area_registry.async_get_or_create("test")
    cancel_scanner = manager.async_register_scanner(scanner)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={("test", "BB:BB:BB:BB:BB:BB")},
        suggested_area=area_entry.id,
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_INTEGRATION_DISCOVERY},
        data={
            CONF_SOURCE: scanner.source,
            CONF_SOURCE_DOMAIN: "test",
            CONF_SOURCE_MODEL: "test",
            CONF_SOURCE_CONFIG_ENTRY_ID: entry.entry_id,
            CONF_SOURCE_DEVICE_ID: device_entry.id,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "esp32"
    assert result["data"] == {
        CONF_SOURCE: scanner.source,
        CONF_SOURCE_DOMAIN: "test",
        CONF_SOURCE_MODEL: "test",
        CONF_SOURCE_CONFIG_ENTRY_ID: entry.entry_id,
        CONF_SOURCE_DEVICE_ID: device_entry.id,
    }
    assert result["result"].unique_id == "esp32"
    await hass.async_block_till_done()

    new_entry_id: str = result["result"].entry_id
    new_entry = hass.config_entries.async_get_entry(new_entry_id)
    assert new_entry is not None
    assert new_entry.state is config_entries.ConfigEntryState.LOADED

    ble_device_entry = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_BLUETOOTH, scanner.source), new_entry.entry_id
    )
    assert ble_device_entry is not None
    assert ble_device_entry.via_device_id == device_entry.id
    assert ble_device_entry.area_id == area_entry.id

    await hass.config_entries.async_unload(new_entry.entry_id)
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    cancel_scanner()
    await hass.async_block_till_done()


@pytest.mark.usefixtures("enable_bluetooth")
async def test_async_step_integration_discovery_remote_adapter_composite_source(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a remote adapter whose stored source device was split since."""
    entry = MockConfigEntry(domain="test")
    entry.add_to_hass(hass)
    other_entry = MockConfigEntry(domain="other")
    other_entry.add_to_hass(hass)
    connector = (
        HaBluetoothConnector(MockBleakClient, "mock_bleak_client", lambda: False),
    )
    scanner = FakeRemoteScanner("esp32", "esp32", connector, True)
    manager = _get_manager()
    cancel_scanner = manager.async_register_scanner(scanner)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={("test", "BB:BB:BB:BB:BB:BB")},
    )
    other_device_entry = device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id,
        identifiers={("other", "BB:BB:BB:BB:BB:BB")},
    )
    # Simulate a device split: both devices carry the pre-migration composite id
    composite_device_id = "composite00000000000000000000ab"
    device_registry._devices[device_entry.id] = attr.evolve(
        device_entry, composite_device_id=composite_device_id
    )
    device_registry._devices[other_device_entry.id] = attr.evolve(
        other_device_entry, composite_device_id=composite_device_id
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_INTEGRATION_DISCOVERY},
        data={
            CONF_SOURCE: scanner.source,
            CONF_SOURCE_DOMAIN: "test",
            CONF_SOURCE_MODEL: "test",
            CONF_SOURCE_CONFIG_ENTRY_ID: entry.entry_id,
            CONF_SOURCE_DEVICE_ID: composite_device_id,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "esp32"
    await hass.async_block_till_done()

    new_entry = result["result"]
    ble_device_entry = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_BLUETOOTH, scanner.source), new_entry.entry_id
    )
    assert ble_device_entry is not None
    assert ble_device_entry.via_device_id == device_entry.id
    assert "pre-migration composite device" not in caplog.text

    await hass.config_entries.async_unload(new_entry.entry_id)
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    cancel_scanner()
    await hass.async_block_till_done()


@pytest.mark.usefixtures("enable_bluetooth")
async def test_async_step_integration_discovery_remote_adapter_child_source(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    area_registry: ar.AreaRegistry,
) -> None:
    """Test remote adapter whose source is a child device.

    A child device can't be a via device, so the scanner is linked to the child's
    parent, while still inheriting the source's (inherited) effective area.
    """
    entry = MockConfigEntry(domain="test")
    entry.add_to_hass(hass)
    connector = (
        HaBluetoothConnector(MockBleakClient, "mock_bleak_client", lambda: False),
    )
    scanner = FakeRemoteScanner("esp32", "esp32", connector, True)
    manager = _get_manager()
    area_entry = area_registry.async_get_or_create("test")
    cancel_scanner = manager.async_register_scanner(scanner)
    parent_device_entry = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={("test", "BB:BB:BB:BB:BB:BB")},
        suggested_area=area_entry.id,
    )
    child_device_entry = device_registry.async_get_or_create_child(
        config_entry_id=entry.entry_id,
        identifiers={("test", "BB:BB:BB:BB:BB:BB-child")},
        parent_device_id=parent_device_entry.id,
        name="child",
    )
    # The child inherits its parent's area rather than owning one.
    assert child_device_entry.area_id is None

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_INTEGRATION_DISCOVERY},
        data={
            CONF_SOURCE: scanner.source,
            CONF_SOURCE_DOMAIN: "test",
            CONF_SOURCE_MODEL: "test",
            CONF_SOURCE_CONFIG_ENTRY_ID: entry.entry_id,
            CONF_SOURCE_DEVICE_ID: child_device_entry.id,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "esp32"
    await hass.async_block_till_done()

    new_entry_id: str = result["result"].entry_id
    new_entry = hass.config_entries.async_get_entry(new_entry_id)
    assert new_entry is not None
    assert new_entry.state is config_entries.ConfigEntryState.LOADED

    ble_device_entry = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_BLUETOOTH, scanner.source), new_entry.entry_id
    )
    assert ble_device_entry is not None
    # A child device can't be a via device, so the parent is used instead.
    assert ble_device_entry.via_device_id == parent_device_entry.id
    # The scanner still inherits the source child's effective (parent) area.
    assert ble_device_entry.area_id == area_entry.id

    await hass.config_entries.async_unload(new_entry.entry_id)
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    cancel_scanner()
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("entry_device_id", "source_device_id"),
    [
        pytest.param(None, None, id="no_device"),
        pytest.param("device", "device", id="same_device"),
        pytest.param("device", None, id="no_new_device"),
        pytest.param(None, "device", id="no_entry_device"),
    ],
)
@pytest.mark.usefixtures("enable_bluetooth")
async def test_async_step_integration_discovery_remote_adapter_mac_fix(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    area_registry: ar.AreaRegistry,
    entry_device_id: str | None,
    source_device_id: str | None,
) -> None:
    """Test remote adapter corrects mac address via integration discovery."""
    entry = MockConfigEntry(domain="test")
    entry.add_to_hass(hass)
    bluetooth_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_SOURCE: "AA:BB:CC:DD:EE:FF",
            CONF_SOURCE_DOMAIN: "test",
            CONF_SOURCE_MODEL: "test",
            CONF_SOURCE_CONFIG_ENTRY_ID: entry.entry_id,
            CONF_SOURCE_DEVICE_ID: entry_device_id,
        },
    )
    bluetooth_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_INTEGRATION_DISCOVERY},
        data={
            CONF_SOURCE: "AA:AA:AA:AA:AA:AA",
            CONF_SOURCE_DOMAIN: "test",
            CONF_SOURCE_MODEL: "test",
            CONF_SOURCE_CONFIG_ENTRY_ID: entry.entry_id,
            CONF_SOURCE_DEVICE_ID: source_device_id,
        },
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert bluetooth_entry.unique_id == "AA:AA:AA:AA:AA:AA"
    assert bluetooth_entry.data[CONF_SOURCE] == "AA:AA:AA:AA:AA:AA"


@pytest.mark.parametrize(
    "discovered_device",
    [pytest.param("live", id="live"), pytest.param("composite", id="composite")],
)
@pytest.mark.usefixtures("enable_bluetooth")
async def test_async_step_integration_discovery_remote_adapter_mac_fix_composite_source(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    discovered_device: str,
) -> None:
    """Test a mac address fix of a remote adapter whose source device was split."""
    entry = MockConfigEntry(domain="test")
    entry.add_to_hass(hass)
    other_entry = MockConfigEntry(domain="other")
    other_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={("test", "BB:BB:BB:BB:BB:BB")},
    )
    other_device_entry = device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id,
        identifiers={("other", "BB:BB:BB:BB:BB:BB")},
    )
    composite_device_id = "composite00000000000000000000ab"
    device_registry._devices[device_entry.id] = attr.evolve(
        device_entry, composite_device_id=composite_device_id
    )
    device_registry._devices[other_device_entry.id] = attr.evolve(
        other_device_entry, composite_device_id=composite_device_id
    )
    bluetooth_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="AA:BB:CC:DD:EE:FF",
        data={
            CONF_SOURCE: "AA:BB:CC:DD:EE:FF",
            CONF_SOURCE_DOMAIN: "test",
            CONF_SOURCE_MODEL: "test",
            CONF_SOURCE_CONFIG_ENTRY_ID: entry.entry_id,
            CONF_SOURCE_DEVICE_ID: composite_device_id,
        },
    )
    bluetooth_entry.add_to_hass(hass)
    connector = (
        HaBluetoothConnector(MockBleakClient, "mock_bleak_client", lambda: False),
    )
    scanner = FakeRemoteScanner("AA:AA:AA:AA:AA:AA", "esp32", connector, True)
    cancel_scanner = _get_manager().async_register_scanner(scanner)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_INTEGRATION_DISCOVERY},
        data={
            CONF_SOURCE: scanner.source,
            CONF_SOURCE_DOMAIN: "test",
            CONF_SOURCE_MODEL: "test",
            CONF_SOURCE_CONFIG_ENTRY_ID: entry.entry_id,
            CONF_SOURCE_DEVICE_ID: {
                "live": device_entry.id,
                "composite": composite_device_id,
            }[discovered_device],
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert bluetooth_entry.unique_id == "AA:AA:AA:AA:AA:AA"
    await hass.async_block_till_done()
    cancel_scanner()
    await hass.async_block_till_done()


@pytest.mark.usefixtures("enable_bluetooth")
async def test_async_step_integration_discovery_remote_adapter_same_source_entry(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test remote adapters of different devices of one config entry."""
    entry = MockConfigEntry(domain="test")
    entry.add_to_hass(hass)
    first_device, second_device = (
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={("test", identifier)}
        )
        for identifier in ("first", "second")
    )
    bluetooth_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="AA:BB:CC:DD:EE:FF",
        data={
            CONF_SOURCE: "AA:BB:CC:DD:EE:FF",
            CONF_SOURCE_DOMAIN: "test",
            CONF_SOURCE_MODEL: "test",
            CONF_SOURCE_CONFIG_ENTRY_ID: entry.entry_id,
            CONF_SOURCE_DEVICE_ID: first_device.id,
        },
    )
    bluetooth_entry.add_to_hass(hass)
    connector = (
        HaBluetoothConnector(MockBleakClient, "mock_bleak_client", lambda: False),
    )
    scanner = FakeRemoteScanner("AA:AA:AA:AA:AA:AA", "second", connector, True)
    cancel_scanner = _get_manager().async_register_scanner(scanner)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_INTEGRATION_DISCOVERY},
        data={
            CONF_SOURCE: scanner.source,
            CONF_SOURCE_DOMAIN: "test",
            CONF_SOURCE_MODEL: "test",
            CONF_SOURCE_CONFIG_ENTRY_ID: entry.entry_id,
            CONF_SOURCE_DEVICE_ID: second_device.id,
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "AA:AA:AA:AA:AA:AA"
    assert result["result"].data[CONF_SOURCE_DEVICE_ID] == second_device.id
    assert bluetooth_entry.unique_id == "AA:BB:CC:DD:EE:FF"
    assert bluetooth_entry.data[CONF_SOURCE_DEVICE_ID] == first_device.id

    await hass.config_entries.async_unload(result["result"].entry_id)
    await hass.async_block_till_done()
    cancel_scanner()
    await hass.async_block_till_done()
