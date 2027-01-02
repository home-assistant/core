"""Tests for the LaCrosse sensor platform."""

from threading import Event
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from serialx import SerialException
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.lacrosse.const import CONF_SENSOR_NAME, DOMAIN
from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er, icon, issue_registry as ir
from homeassistant.helpers.device_registry import DeviceRegistry
from homeassistant.setup import async_setup_component

from .conftest import ENTRY_DATA


async def test_battery_icons(hass: HomeAssistant) -> None:
    """Test the battery icon mappings are available to the frontend."""
    icons = await icon.async_get_icons(hass, "entity", integrations=[DOMAIN])
    assert icons[DOMAIN]["sensor"]["battery"] == {
        "default": "mdi:battery-unknown",
        "state": {"low": "mdi:battery-alert", "ok": "mdi:battery"},
    }


@pytest.mark.usefixtures("mock_lacrosse")
@pytest.mark.parametrize(
    "sensor_types",
    [
        pytest.param(("temperature",), id="temperature-only"),
        pytest.param(("humidity",), id="humidity-only"),
        pytest.param(("battery",), id="battery-only"),
        pytest.param(("temperature", "humidity"), id="temperature-humidity"),
        pytest.param(("temperature", "battery"), id="temperature-battery"),
        pytest.param(("humidity", "battery"), id="humidity-battery"),
        pytest.param(("battery", "humidity", "temperature"), id="all-types"),
    ],
)
async def test_import_creates_all_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: DeviceRegistry,
    sensor_types: tuple[str, ...],
) -> None:
    """Test YAML imports create every supported measurement."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={
            "device": "/dev/ttyUSB0",
            "baud": 57600,
            "sensors": {
                f"outdoor_{sensor_type}": {
                    "id": 1,
                    "type": sensor_type,
                    "name": "Outdoor",
                    "expire_after": 60,
                }
                for sensor_type in sensor_types
            },
        },
    )
    await hass.async_block_till_done()

    entry = result["result"]
    entities = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    assert len(entities) == 3
    assert {entity.original_name for entity in entities} == {
        "Temperature",
        "Humidity",
        "Battery",
    }
    sensor_key = next(iter(entry.data["sensors"]))
    assert CONF_SENSOR_NAME not in entry.data["sensors"][sensor_key]
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{entry.entry_id}_{sensor_key}"), entry.entry_id
    )
    assert device is not None
    assert device.name == "Outdoor"
    legacy_entities = {
        "battery": ("sensor.outdoor_battery", f"{entry.entry_id}_outdoor_battery"),
        "humidity": ("sensor.outdoor_humidity", f"{entry.entry_id}_outdoor_humidity"),
        "temperature": (
            "sensor.outdoor_temperature",
            f"{entry.entry_id}_outdoor_temperature",
        ),
    }
    for sensor_type in sensor_types:
        entity_id, unique_id = legacy_entities[sensor_type]
        assert (
            entity_registry.async_get_entity_id("sensor", DOMAIN, unique_id)
            == entity_id
        )
        entity = entity_registry.async_get(entity_id)
        assert entity is not None
        assert entity.disabled_by is None
        assert hass.states.get(entity_id) is not None

    generated_unique_ids = {
        "battery": f"{entry.entry_id}_{sensor_key}_battery",
        "humidity": f"{entry.entry_id}_{sensor_key}_humidity",
        "temperature": f"{entry.entry_id}_{sensor_key}_temperature",
    }
    for sensor_type in {"battery", "humidity", "temperature"} - set(sensor_types):
        entity_id = entity_registry.async_get_entity_id(
            "sensor",
            DOMAIN,
            generated_unique_ids[sensor_type],
        )
        assert entity_id is not None
        entity = entity_registry.async_get(entity_id)
        assert entity is not None
        assert entity.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        assert hass.states.get(entity_id) is None


@pytest.mark.usefixtures("mock_usb_serial_by_id")
@pytest.mark.parametrize(
    ("slow_device", "fast_device"),
    [
        pytest.param("/dev/ttyUSB0", "/dev/ttyUSB1", id="first-receiver-slow"),
        pytest.param("/dev/ttyUSB1", "/dev/ttyUSB0", id="second-receiver-slow"),
    ],
)
async def test_yaml_import_prioritizes_all_receivers(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_lacrosse: MagicMock,
    slow_device: str,
    fast_device: str,
) -> None:
    """Test configured entities take priority over generated disabled entities."""
    receivers = {"/dev/ttyUSB0": MagicMock(), "/dev/ttyUSB1": MagicMock()}
    fast_opened = Event()

    def wait_for_fast_receiver() -> None:
        assert fast_opened.wait(timeout=5)

    receivers[slow_device].open.side_effect = wait_for_fast_receiver
    receivers[fast_device].open.side_effect = fast_opened.set
    mock_lacrosse.side_effect = lambda device, baud: receivers[device]
    assert await async_setup_component(
        hass,
        "sensor",
        {
            "sensor": [
                {
                    "platform": DOMAIN,
                    "device": "/dev/ttyUSB0",
                    "sensors": {
                        "test_temperature": {
                            "id": 1,
                            "type": "temperature",
                            "name": "Test",
                        },
                        "test_humidity": {
                            "id": 1,
                            "type": "humidity",
                            "name": "Test",
                        },
                    },
                },
                {
                    "platform": DOMAIN,
                    "device": "/dev/ttyUSB1",
                    "sensors": {
                        "test_battery": {
                            "id": 2,
                            "type": "battery",
                            "name": "Other",
                        }
                    },
                },
            ]
        },
    )
    await hass.async_block_till_done()

    entity = entity_registry.async_get("sensor.test_battery")
    assert entity is not None
    assert entity.disabled_by is None
    generated = entity_registry.async_get("sensor.test_battery_2")
    assert generated is not None
    assert generated.disabled_by is er.RegistryEntryDisabler.INTEGRATION


@pytest.mark.usefixtures("mock_usb_serial_by_id")
async def test_yaml_import_with_existing_receiver(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_lacrosse: MagicMock,
) -> None:
    """Test a preexisting entry waits for new YAML receivers."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        unique_id="/dev/ttyUSB0",
        data={
            "device": "/dev/ttyUSB0",
            "baud": 57600,
            "sensors": {
                "stable": {
                    "id": 1,
                    CONF_SENSOR_NAME: "Test",
                    "_legacy_configured_types": ["temperature"],
                    "_legacy_entity_keys": {"temperature": ["test_temperature"]},
                }
            },
        },
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(
        hass,
        "sensor",
        {
            "sensor": [
                {
                    "platform": DOMAIN,
                    "device": "/dev/ttyUSB0",
                    "sensors": {
                        "test_temperature": {
                            "id": 1,
                            "type": "temperature",
                            "name": "Test",
                        }
                    },
                },
                {
                    "platform": DOMAIN,
                    "device": "/dev/ttyUSB1",
                    "sensors": {
                        "test_battery": {"id": 2, "type": "battery", "name": "Other"}
                    },
                },
            ]
        },
    )
    await hass.async_block_till_done()

    entity = entity_registry.async_get("sensor.test_battery")
    assert entity is not None
    assert entity.disabled_by is None
    generated = entity_registry.async_get("sensor.test_battery_2")
    assert generated is not None
    assert generated.unique_id == f"{entry.entry_id}_stable_battery"
    assert generated.disabled_by is er.RegistryEntryDisabler.INTEGRATION


@pytest.mark.usefixtures("mock_usb_serial_by_id")
async def test_yaml_import_reserves_ids_for_failed_receiver(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_lacrosse: MagicMock,
) -> None:
    """Test a failed receiver's IDs remain available for a later import."""
    receivers = {"/dev/ttyUSB0": MagicMock(), "/dev/ttyUSB1": MagicMock()}
    receivers["/dev/ttyUSB1"].open.side_effect = SerialException("unavailable")
    mock_lacrosse.side_effect = lambda device, baud: receivers[device]
    later_sensors = {
        "test_battery": {"id": 2, "type": "battery", "name": "Other"},
        "test_battery_2": {"id": 3, "type": "battery", "name": "Another"},
    }
    assert await async_setup_component(
        hass,
        "sensor",
        {
            "sensor": [
                {
                    "platform": DOMAIN,
                    "device": "/dev/ttyUSB0",
                    "sensors": {
                        "test_temperature": {
                            "id": 1,
                            "type": "temperature",
                            "name": "Test",
                        }
                    },
                },
                {
                    "platform": DOMAIN,
                    "device": "/dev/ttyUSB1",
                    "sensors": later_sensors,
                },
            ]
        },
    )
    await hass.async_block_till_done()

    assert entity_registry.async_get("sensor.test_battery") is None
    assert entity_registry.async_get("sensor.test_battery_2") is None
    generated = entity_registry.async_get("sensor.test_battery_3")
    assert generated is not None
    assert generated.disabled_by is er.RegistryEntryDisabler.INTEGRATION

    entity_registry.async_update_entity(
        "sensor.test_battery_3", new_entity_id="sensor.renamed_battery"
    )
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    reloaded = entity_registry.async_get("sensor.renamed_battery")
    assert reloaded is not None
    assert reloaded.unique_id == generated.unique_id
    assert reloaded.disabled_by is er.RegistryEntryDisabler.INTEGRATION

    receivers["/dev/ttyUSB1"].open.side_effect = None
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={"device": "/dev/ttyUSB1", "baud": 57600, "sensors": later_sensors},
    )
    await hass.async_block_till_done()

    for entity_id, unique_id in (
        ("sensor.test_battery", f"{result['result'].entry_id}_test_battery"),
        ("sensor.test_battery_2", f"{result['result'].entry_id}_test_battery_2"),
    ):
        entity = entity_registry.async_get(entity_id)
        assert entity is not None
        assert entity.unique_id == unique_id
        assert entity.disabled_by is None
    assert entity_registry.async_get("sensor.renamed_battery") == reloaded


@pytest.mark.usefixtures("mock_lacrosse")
async def test_import_sensor_uses_default_name_when_yaml_name_is_missing(
    hass: HomeAssistant,
    device_registry: DeviceRegistry,
) -> None:
    """Test imported sensors without a YAML name use the generated device name."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={
            "device": "/dev/ttyUSB0",
            "baud": 57600,
            "sensors": {"outdoor": {"id": 1, "type": "temperature"}},
        },
    )
    await hass.async_block_till_done()

    entry = result["result"]
    sensor_key = next(iter(entry.data["sensors"]))
    assert CONF_SENSOR_NAME not in entry.data["sensors"][sensor_key]
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{entry.entry_id}_{sensor_key}"), entry.entry_id
    )
    assert device is not None
    assert device.name == "LaCrosse sensor 1"


@pytest.mark.usefixtures("mock_lacrosse")
async def test_import_reserves_legacy_entity_ids(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test generated measurements do not claim another sensor's legacy ID."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={
            "device": "/dev/ttyUSB0",
            "baud": 57600,
            "sensors": {
                "garden_temperature": {
                    "id": 1,
                    "type": "temperature",
                    "name": "Garden",
                },
                "garden_humidity": {
                    "id": 2,
                    "type": "humidity",
                    "name": "Garden",
                },
            },
        },
    )
    await hass.async_block_till_done()

    entry = result["result"]
    for entity_id, unique_id in (
        ("sensor.garden_temperature", f"{entry.entry_id}_garden_temperature"),
        ("sensor.garden_humidity", f"{entry.entry_id}_garden_humidity"),
    ):
        entity = entity_registry.async_get(entity_id)
        assert entity is not None
        assert entity.unique_id == unique_id
        assert entity.disabled_by is None
        assert hass.states.get(entity_id) is not None

    first_key = next(
        key for key, sensor in entry.data["sensors"].items() if sensor["id"] == 1
    )
    generated_id = entity_registry.async_get_entity_id(
        "sensor",
        DOMAIN,
        f"{entry.entry_id}_{first_key}_humidity",
    )
    assert generated_id is not None
    assert generated_id != "sensor.garden_humidity"
    assert (
        entity_registry.async_get(generated_id).disabled_by
        is er.RegistryEntryDisabler.INTEGRATION
    )


@pytest.mark.usefixtures("mock_lacrosse", "mock_usb_serial_by_id")
@pytest.mark.parametrize(
    "sensor_types",
    [
        pytest.param(("temperature", "humidity"), id="temperature-first"),
        pytest.param(("humidity", "temperature"), id="humidity-first"),
    ],
)
async def test_import_reserves_legacy_entity_ids_across_receivers(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    sensor_types: tuple[str, str],
) -> None:
    """Test generated measurements do not claim a later receiver's legacy ID."""
    assert await async_setup_component(
        hass,
        "sensor",
        {
            "sensor": [
                {
                    "platform": DOMAIN,
                    "device": device,
                    "sensors": {
                        f"garden_{sensor_type}": {
                            "id": 1,
                            "type": sensor_type,
                            "name": "Garden",
                        }
                    },
                }
                for device, sensor_type in zip(
                    ("/dev/ttyUSB0", "/dev/ttyUSB1"), sensor_types, strict=True
                )
            ]
        },
    )
    await hass.async_block_till_done()
    entries_by_device = {
        entry.data["device"]: entry
        for entry in hass.config_entries.async_entries(DOMAIN)
    }
    entries = [entries_by_device["/dev/ttyUSB0"], entries_by_device["/dev/ttyUSB1"]]

    for entry, sensor_type in zip(entries, sensor_types, strict=True):
        entity_id = f"sensor.garden_{sensor_type}"
        entity = entity_registry.async_get(entity_id)
        assert entity is not None
        assert entity.unique_id == f"{entry.entry_id}_garden_{sensor_type}"
        assert entity.disabled_by is None
        assert hass.states.get(entity_id) is not None

    sensor_key = next(iter(entries[0].data["sensors"]))
    generated_id = entity_registry.async_get_entity_id(
        "sensor",
        DOMAIN,
        f"{entries[0].entry_id}_{sensor_key}_{sensor_types[1]}",
    )
    assert generated_id is not None
    assert generated_id != f"sensor.garden_{sensor_types[1]}"
    assert (
        entity_registry.async_get(generated_id).disabled_by
        is er.RegistryEntryDisabler.INTEGRATION
    )

    entity_registry.async_update_entity(generated_id, new_entity_id="sensor.renamed")
    assert await hass.config_entries.async_reload(entries[0].entry_id)
    await hass.async_block_till_done()
    assert (
        entity_registry.async_get_entity_id(
            "sensor",
            DOMAIN,
            f"{entries[0].entry_id}_{sensor_key}_{sensor_types[1]}",
        )
        == "sensor.renamed"
    )
    for entry, sensor_type in zip(entries, sensor_types, strict=True):
        assert (
            entity_registry.async_get_entity_id(
                "sensor", DOMAIN, f"{entry.entry_id}_garden_{sensor_type}"
            )
            == f"sensor.garden_{sensor_type}"
        )


@pytest.mark.usefixtures("mock_lacrosse")
async def test_yaml_import(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test a successful YAML import creates only the deprecation issue."""
    assert await async_setup_component(
        hass, "sensor", {"sensor": {"platform": DOMAIN, "sensors": {}}}
    )
    await hass.async_block_till_done()

    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )
    assert not issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_cannot_connect_/dev/ttyUSB0"
    )


@pytest.mark.usefixtures("mock_lacrosse", "mock_usb_serial_by_id")
async def test_yaml_import_after_integration_setup(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test YAML can be imported after the integration has already set up."""
    assert await async_setup_component(hass, DOMAIN, {})
    assert await async_setup_component(
        hass,
        "sensor",
        {
            "sensor": {
                "platform": DOMAIN,
                "sensors": {"outdoor": {"id": 1, "type": "temperature"}},
            }
        },
    )
    await hass.async_block_till_done()

    entity = entity_registry.async_get("sensor.outdoor")
    assert entity is not None
    assert entity.disabled_by is None


@pytest.mark.usefixtures("mock_lacrosse", "mock_usb_serial_by_id")
async def test_yaml_import_with_invalid_and_other_platforms(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test valid imports proceed when other YAML platforms are invalid or unrelated."""
    config = {
        "sensor": [
            {"platform": "time_date", "display_options": ["date"]},
            {"platform": DOMAIN, "device": "/dev/ttyUSB1", "sensors": "invalid"},
            {
                "platform": DOMAIN,
                "device": "/dev/ttyUSB0",
                "sensors": {"outdoor": {"id": 1, "type": "temperature"}},
            },
        ]
    }
    assert await async_setup_component(hass, DOMAIN, config)
    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert entity_registry.async_get("sensor.outdoor") is not None
    assert hass.states.get("sensor.date") is not None
    assert (
        "Invalid config for 'sensor' from integration 'lacrosse': "
        "expected dictionary for dictionary value 'sensors'"
    ) in caplog.text


@pytest.mark.usefixtures("mock_lacrosse", "mock_setup_entry")
async def test_yaml_import_already_configured(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    config_entry: MockConfigEntry,
) -> None:
    """Test an existing receiver still creates only the deprecation issue."""
    assert await async_setup_component(
        hass, "sensor", {"sensor": {"platform": DOMAIN, "sensors": {}}}
    )
    await hass.async_block_till_done()

    assert hass.config_entries.async_entries(DOMAIN) == [config_entry]
    assert issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )
    assert not issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_cannot_connect_/dev/ttyUSB0"
    )


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("config", "device"),
    [
        pytest.param({}, "/dev/ttyUSB0", id="default-device"),
        pytest.param({"device": "/dev/ttyUSB1"}, "/dev/ttyUSB1", id="explicit-device"),
    ],
)
@pytest.mark.parametrize(
    "exception",
    [
        pytest.param(SerialException, id="cannot-connect"),
        pytest.param(RuntimeError, id="unexpected-error"),
    ],
)
async def test_yaml_import_failure(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    config: dict[str, str],
    device: str,
    exception: type[Exception],
) -> None:
    """Test a failed import creates only a failure issue using the YAML path."""
    with (
        patch(
            "homeassistant.components.lacrosse.config_flow.usb.get_serial_by_id",
            return_value="/dev/serial/by-id/receiver",
        ),
        patch(
            "homeassistant.components.lacrosse.config_flow.pylacrosse.LaCrosse",
            side_effect=exception("unavailable"),
        ),
    ):
        assert await async_setup_component(
            hass, "sensor", {"sensor": {"platform": DOMAIN, "sensors": {}, **config}}
        )
        await hass.async_block_till_done()

    assert not hass.config_entries.async_entries(DOMAIN)
    assert not issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )
    issue = issue_registry.async_get_issue(
        DOMAIN, f"deprecated_yaml_import_issue_cannot_connect_{device}"
    )
    assert issue is not None
    assert [
        entry
        for entry in issue_registry.issues.values()
        if entry.issue_domain == DOMAIN
    ] == [issue]
    assert issue.translation_key == "deprecated_yaml_import_issue_cannot_connect"
    assert issue.translation_placeholders == {
        "device": device,
        "integration_title": "LaCrosse",
    }


async def test_yaml_import_already_in_progress(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test an overlapping import does not create an issue."""
    with patch.object(
        hass.config_entries.flow,
        "async_init",
        return_value={"type": FlowResultType.ABORT, "reason": "already_in_progress"},
    ):
        assert await async_setup_component(
            hass, "sensor", {"sensor": {"platform": DOMAIN, "sensors": {}}}
        )
        await hass.async_block_till_done()

    assert not issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )
    assert not issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_cannot_connect_/dev/ttyUSB0"
    )


@pytest.mark.usefixtures("mock_setup_entry")
async def test_yaml_import_multiple_failures(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test failed imports for different receivers create separate issues."""
    with patch(
        "homeassistant.components.lacrosse.config_flow.pylacrosse.LaCrosse",
        side_effect=SerialException("unavailable"),
    ):
        assert await async_setup_component(
            hass,
            "sensor",
            {
                "sensor": [
                    {"platform": DOMAIN, "device": "/dev/ttyUSB0", "sensors": {}},
                    {"platform": DOMAIN, "device": "/dev/ttyUSB1", "sensors": {}},
                ]
            },
        )
        await hass.async_block_till_done()

    assert not issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )
    assert issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_cannot_connect_/dev/ttyUSB0"
    )
    assert issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_cannot_connect_/dev/ttyUSB1"
    )


@pytest.mark.usefixtures("mock_setup_entry")
async def test_yaml_import_mixed_outcomes(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test a successful receiver and a failed receiver retain their own issues."""
    receivers = {"/dev/ttyUSB0": MagicMock(), "/dev/ttyUSB1": MagicMock()}
    receivers["/dev/ttyUSB1"].open.side_effect = SerialException("unavailable")
    with (
        patch(
            "homeassistant.components.lacrosse.config_flow.usb.get_serial_by_id",
            side_effect=lambda device: device,
        ),
        patch(
            "homeassistant.components.lacrosse.config_flow.pylacrosse.LaCrosse",
            side_effect=lambda device, baud: receivers[device],
        ),
    ):
        assert await async_setup_component(
            hass,
            "sensor",
            {
                "sensor": [
                    {"platform": DOMAIN, "device": "/dev/ttyUSB0", "sensors": {}},
                    {"platform": DOMAIN, "device": "/dev/ttyUSB1", "sensors": {}},
                ]
            },
        )
        await hass.async_block_till_done()

    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )
    assert issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_cannot_connect_/dev/ttyUSB1"
    )
    assert not issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_cannot_connect_/dev/ttyUSB0"
    )


async def test_sensor_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: DeviceRegistry,
    snapshot: SnapshotAssertion,
    mock_sensors: dict[str, dict[str, str | int]],
) -> None:
    """Test receiver readings update the configured sensor entities."""
    assert await async_setup_component(hass, "homeassistant", {})
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={**ENTRY_DATA, "sensors": mock_sensors},
        entry_id="test",
    )
    config_entry.add_to_hass(hass)
    receiver = MagicMock()
    with patch(
        "homeassistant.components.lacrosse.pylacrosse.LaCrosse",
        return_value=receiver,
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        register_callback = receiver.register_all.call_args.args[0]
        register_callback(
            MagicMock(
                sensorid=1,
                temperature=21.5,
                humidity=54,
                low_battery=False,
                new_battery=True,
            ),
            None,
        )
        register_callback(
            MagicMock(
                sensorid=2,
                temperature=18.0,
                humidity=33,
                low_battery=True,
                new_battery=False,
            ),
            None,
        )
        await hass.async_block_till_done()

        entities = er.async_entries_for_config_entry(
            entity_registry, config_entry.entry_id
        )
        await hass.services.async_call(
            "homeassistant",
            "update_entity",
            {ATTR_ENTITY_ID: [entity.entity_id for entity in entities]},
            blocking=True,
        )

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)
    for key in mock_sensors:
        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, f"{config_entry.entry_id}_{key}"), config_entry.entry_id
        )
        assert device == snapshot(name=f"{key}-device")
