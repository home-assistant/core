"""Tests for the Vallox integration setup."""

import asyncio
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    load_json_object_fixture,
)
from syrupy.assertion import SnapshotAssertion
from vallox_websocket_api import MetricData, ValloxApiException

from homeassistant.components.vallox.const import DOMAIN
from homeassistant.components.vallox.coordinator import SCAN_INTERVAL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_NAME, STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import (
    METRICS_OTHER_UNIT,
    OTHER_HOST,
    OTHER_UUID,
    TEST_HOST,
    TEST_NAME,
    TEST_UUID,
    setup_integration,
)


def add_devices(
    device_registry: dr.DeviceRegistry, config_entry: MockConfigEntry, uuids: list[str]
) -> None:
    """Add the devices of units that the config entry was set up with before."""
    for uuid in uuids:
        device_registry.async_get_or_create(
            config_entry_id=config_entry.entry_id, identifiers={(DOMAIN, uuid)}
        )


def get_device_uuids(
    device_registry: dr.DeviceRegistry, config_entry: MockConfigEntry
) -> set[str]:
    """Return the UUIDs of the devices of a config entry."""
    return {
        uuid
        for device in dr.async_entries_for_config_entry(
            device_registry, config_entry.entry_id
        )
        for _, uuid in device.identifiers
    }


@pytest.mark.usefixtures("init_integration")
async def test_device(
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the device of the unit."""
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_UUID), mock_config_entry.entry_id
    )

    assert device == snapshot


@pytest.mark.usefixtures("init_integration")
async def test_load_unload_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test loading and unloading the config entry."""
    assert mock_config_entry.state is ConfigEntryState.LOADED

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


async def test_setup_unit_offline(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_vallox_client: AsyncMock,
) -> None:
    """Test that setup is retried when the unit cannot be reached."""
    mock_vallox_client.fetch_metric_data.side_effect = ValloxApiException(
        "Unit offline"
    )

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_legacy_entry_takes_unique_id_from_device(
    hass: HomeAssistant,
    mock_legacy_config_entry: MockConfigEntry,
    mock_vallox_client: AsyncMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that a legacy entry can be reconfigured if its unit has a new address."""
    mock_legacy_config_entry.add_to_hass(hass)
    add_devices(device_registry, mock_legacy_config_entry, [TEST_UUID])
    # A device of another integration does not make the unit of the entry unclear.
    helper_entry = MockConfigEntry(domain="other_domain")
    helper_entry.add_to_hass(hass)
    add_devices(device_registry, helper_entry, [TEST_UUID])
    mock_vallox_client.fetch_metric_data.side_effect = ValloxApiException(
        "Unit offline"
    )

    await hass.config_entries.async_setup(mock_legacy_config_entry.entry_id)

    assert mock_legacy_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_legacy_config_entry.unique_id == TEST_UUID

    mock_vallox_client.fetch_metric_data.side_effect = None
    result = await mock_legacy_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: OTHER_HOST}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_legacy_config_entry.state is ConfigEntryState.LOADED
    assert mock_legacy_config_entry.data[CONF_HOST] == OTHER_HOST


@pytest.mark.usefixtures("mock_vallox_client")
@pytest.mark.parametrize(
    "uuids",
    [
        pytest.param([TEST_UUID], id="same_unit"),
        pytest.param([], id="no_device"),
        pytest.param([OTHER_UUID, TEST_UUID], id="replaced_unit"),
    ],
)
async def test_legacy_entry_gets_unique_id(
    hass: HomeAssistant,
    mock_legacy_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    uuids: list[str],
) -> None:
    """Test that a legacy entry gets the unique ID and only keeps its unit's device."""
    mock_legacy_config_entry.add_to_hass(hass)
    add_devices(device_registry, mock_legacy_config_entry, uuids)

    await hass.config_entries.async_setup(mock_legacy_config_entry.entry_id)

    assert mock_legacy_config_entry.state is ConfigEntryState.LOADED
    assert mock_legacy_config_entry.unique_id == TEST_UUID
    assert get_device_uuids(device_registry, mock_legacy_config_entry) == {TEST_UUID}


@pytest.mark.usefixtures("mock_vallox_client")
async def test_legacy_entry_entities(
    hass: HomeAssistant,
    mock_legacy_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that a legacy entry only loses the entities of a replaced unit."""
    mock_legacy_config_entry.add_to_hass(hass)
    add_devices(device_registry, mock_legacy_config_entry, [OTHER_UUID, TEST_UUID])
    for uuid, object_id in ((OTHER_UUID, "replaced_fan"), (TEST_UUID, "my_fan")):
        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, uuid), mock_legacy_config_entry.entry_id
        )
        entity_registry.async_get_or_create(
            Platform.FAN,
            DOMAIN,
            uuid,
            suggested_object_id=object_id,
            config_entry=mock_legacy_config_entry,
            device_id=device.id,
        )
    entity_registry.async_update_entity("fan.my_fan", name="My fan")

    await hass.config_entries.async_setup(mock_legacy_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get("fan.replaced_fan") is None
    assert entity_registry.async_get("fan.my_fan").name == "My fan"
    assert hass.states.get("fan.my_fan")


@pytest.mark.parametrize(
    "uuids",
    [
        pytest.param([], id="no_device"),
        pytest.param([OTHER_UUID, TEST_UUID], id="replaced_unit"),
    ],
)
async def test_legacy_entry_unit_offline(
    hass: HomeAssistant,
    mock_legacy_config_entry: MockConfigEntry,
    mock_vallox_client: AsyncMock,
    device_registry: dr.DeviceRegistry,
    uuids: list[str],
) -> None:
    """Test that a legacy entry without a clear device waits for the unit."""
    mock_legacy_config_entry.add_to_hass(hass)
    add_devices(device_registry, mock_legacy_config_entry, uuids)
    mock_vallox_client.fetch_metric_data.side_effect = ValloxApiException(
        "Unit offline"
    )

    await hass.config_entries.async_setup(mock_legacy_config_entry.entry_id)

    assert mock_legacy_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_legacy_config_entry.unique_id is None
    assert get_device_uuids(device_registry, mock_legacy_config_entry) == set(uuids)


async def test_legacy_entries_of_moved_unit(
    hass: HomeAssistant,
    mock_legacy_config_entry: MockConfigEntry,
    mock_vallox_client: AsyncMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that the entry with the current address gets the unique ID.

    The unit got a new address, and the user added it again.
    """
    mock_legacy_config_entry.add_to_hass(hass)
    new_entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_HOST: OTHER_HOST, CONF_NAME: TEST_NAME}
    )
    new_entry.add_to_hass(hass)
    add_devices(device_registry, mock_legacy_config_entry, [TEST_UUID])
    add_devices(device_registry, new_entry, [TEST_UUID])

    mock_vallox_client.fetch_metric_data.side_effect = [
        ValloxApiException("Unit offline"),
        mock_vallox_client.fetch_metric_data.return_value,
    ]
    # Also sets up new_entry, because the integration is not set up yet.
    await hass.config_entries.async_setup(mock_legacy_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_legacy_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_legacy_config_entry.unique_id is None
    assert new_entry.state is ConfigEntryState.LOADED
    assert new_entry.unique_id == TEST_UUID


async def test_legacy_entry_unit_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_vallox_client: AsyncMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that a legacy entry does not take the unique ID of another entry.

    The unit was added again while the legacy entry was disabled, but never set up.
    """
    mock_config_entry.add_to_hass(hass)
    legacy_entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_HOST: OTHER_HOST, CONF_NAME: TEST_NAME}
    )
    legacy_entry.add_to_hass(hass)
    add_devices(device_registry, legacy_entry, [TEST_UUID])
    mock_vallox_client.fetch_metric_data.side_effect = ValloxApiException(
        "Unit offline"
    )

    await hass.config_entries.async_setup(legacy_entry.entry_id)

    assert legacy_entry.state is ConfigEntryState.SETUP_RETRY
    assert legacy_entry.unique_id is None


async def test_legacy_entries_of_same_unit(
    hass: HomeAssistant,
    mock_legacy_config_entry: MockConfigEntry,
    mock_vallox_client: AsyncMock,
) -> None:
    """Test that only one of two entries that reach the same unit is set up."""
    mock_legacy_config_entry.add_to_hass(hass)
    duplicate_entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_HOST: OTHER_HOST, CONF_NAME: TEST_NAME}
    )
    duplicate_entry.add_to_hass(hass)
    metric_data = mock_vallox_client.fetch_metric_data.return_value

    async def fetch_metric_data() -> MetricData:
        # Let both entries wait for the unit at the same time.
        await asyncio.sleep(0)
        return metric_data

    mock_vallox_client.fetch_metric_data.side_effect = fetch_metric_data
    # Also sets up duplicate_entry, because the integration is not set up yet.
    await hass.config_entries.async_setup(mock_legacy_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_legacy_config_entry.state is ConfigEntryState.LOADED
    assert mock_legacy_config_entry.unique_id == TEST_UUID
    assert duplicate_entry.state is ConfigEntryState.SETUP_ERROR
    assert duplicate_entry.error_reason_translation_key == "duplicate_entry"
    assert duplicate_entry.error_reason_translation_placeholders == {"host": TEST_HOST}
    assert duplicate_entry.unique_id is None


@pytest.mark.usefixtures("mock_vallox_client")
@pytest.mark.parametrize("metrics", [METRICS_OTHER_UNIT])
@pytest.mark.parametrize(
    ("config_entry_fixture", "uuids", "unique_id", "translation_key"),
    [
        pytest.param(
            "mock_config_entry", [TEST_UUID], TEST_UUID, "different_unit", id="entry"
        ),
        pytest.param(
            "mock_legacy_config_entry",
            [TEST_UUID],
            TEST_UUID,
            "different_unit",
            id="legacy_entry",
        ),
        pytest.param(
            "mock_legacy_config_entry",
            ["replaced", TEST_UUID],
            None,
            "unknown_unit",
            id="legacy_entry_with_replaced_unit",
        ),
    ],
)
async def test_setup_different_unit(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    request: pytest.FixtureRequest,
    config_entry_fixture: str,
    uuids: list[str],
    unique_id: str | None,
    translation_key: str,
) -> None:
    """Test that an entry is not set up with a different unit, and keeps its devices."""
    config_entry: MockConfigEntry = request.getfixturevalue(config_entry_fixture)
    config_entry.add_to_hass(hass)
    add_devices(device_registry, config_entry, uuids)

    await hass.config_entries.async_setup(config_entry.entry_id)

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert config_entry.error_reason_translation_key == translation_key
    assert config_entry.error_reason_translation_placeholders == {"host": TEST_HOST}
    assert config_entry.unique_id == unique_id
    assert get_device_uuids(device_registry, config_entry) == set(uuids)


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
@pytest.mark.parametrize(
    "fetch_result",
    [
        pytest.param(ValloxApiException("Unit offline"), id="offline"),
        pytest.param(
            MetricData(
                load_json_object_fixture("metrics.json", DOMAIN) | METRICS_OTHER_UNIT
            ),
            id="different_unit",
        ),
    ],
)
async def test_unit_unavailable_after_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_vallox_client: AsyncMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    fetch_result: MetricData | ValloxApiException,
) -> None:
    """Test that entities are unavailable if the unit is offline or a different one."""
    entity_ids = [
        entry.entity_id
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
    ]

    mock_vallox_client.fetch_metric_data.side_effect = [fetch_result]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert {hass.states.get(entity_id).state for entity_id in entity_ids} == {
        STATE_UNAVAILABLE
    }

    mock_vallox_client.fetch_metric_data.side_effect = None
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert STATE_UNAVAILABLE not in {
        hass.states.get(entity_id).state for entity_id in entity_ids
    }
