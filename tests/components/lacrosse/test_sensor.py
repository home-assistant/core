"""Tests for the LaCrosse sensor platform."""

from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from serial import SerialException
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.lacrosse.const import (
    CONF_SENSOR_NAME,
    DOMAIN,
    sensor_device_key,
)
from homeassistant.components.lacrosse.sensor import TYPES, sensor_entity_key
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
        pytest.param(tuple(TYPES), id="all-types"),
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
    assert len(entities) == len(TYPES)
    assert {entity.original_name for entity in entities} == {
        "Temperature",
        "Humidity",
        "Battery",
    }
    sensor_key = next(iter(entry.data["sensors"]))
    assert CONF_SENSOR_NAME not in entry.data["sensors"][sensor_key]
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, sensor_device_key(entry.entry_id, sensor_key)), entry.entry_id
    )
    assert device is not None
    assert device.name == "Outdoor"
    for sensor_type in sensor_types:
        entity_id = f"sensor.outdoor_{sensor_type}"
        assert (
            entity_registry.async_get_entity_id(
                "sensor", DOMAIN, f"{entry.entry_id}_outdoor_{sensor_type}"
            )
            == entity_id
        )
        entity = entity_registry.async_get(entity_id)
        assert entity is not None
        assert entity.disabled_by is None
        assert hass.states.get(entity_id) is not None

    for sensor_type in set(TYPES) - set(sensor_types):
        entity_id = entity_registry.async_get_entity_id(
            "sensor",
            DOMAIN,
            f"{entry.entry_id}_{sensor_entity_key(sensor_key, sensor_type)}",
        )
        assert entity_id is not None
        entity = entity_registry.async_get(entity_id)
        assert entity is not None
        assert entity.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        assert hass.states.get(entity_id) is None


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
        (DOMAIN, sensor_device_key(entry.entry_id, sensor_key)), entry.entry_id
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
    for sensor_type in ("temperature", "humidity"):
        entity_id = f"sensor.garden_{sensor_type}"
        entity = entity_registry.async_get(entity_id)
        assert entity is not None
        assert entity.unique_id == f"{entry.entry_id}_garden_{sensor_type}"
        assert entity.disabled_by is None
        assert hass.states.get(entity_id) is not None

    first_key = next(
        key for key, sensor in entry.data["sensors"].items() if sensor["id"] == 1
    )
    generated_id = entity_registry.async_get_entity_id(
        "sensor",
        DOMAIN,
        f"{entry.entry_id}_{sensor_entity_key(first_key, 'humidity')}",
    )
    assert generated_id is not None
    assert generated_id != "sensor.garden_humidity"
    assert (
        entity_registry.async_get(generated_id).disabled_by
        is er.RegistryEntryDisabler.INTEGRATION
    )


@pytest.mark.usefixtures("mock_lacrosse")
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
    entries = []
    for device, sensor_type in zip(
        ("/dev/ttyUSB0", "/dev/ttyUSB1"), sensor_types, strict=True
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_IMPORT},
            data={
                "device": device,
                "baud": 57600,
                "sensors": {
                    f"garden_{sensor_type}": {
                        "id": 1,
                        "type": sensor_type,
                        "name": "Garden",
                    }
                },
            },
        )
        await hass.async_block_till_done()
        entries.append(result["result"])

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
        f"{entries[0].entry_id}_{sensor_entity_key(sensor_key, sensor_types[1])}",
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
            f"{entries[0].entry_id}_{sensor_entity_key(sensor_key, sensor_types[1])}",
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
