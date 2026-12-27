"""Tests for the Vallox integration setup."""

from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion
from vallox_websocket_api import ValloxApiException

from homeassistant.components.vallox.const import DOMAIN, STATE_SCAN_INTERVAL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_NAME, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import OTHER_HOST, OTHER_UUID, TEST_HOST, TEST_NAME, TEST_UUID, setup_integration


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


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("devices", "unique_id"),
    [
        pytest.param([({(DOMAIN, TEST_UUID)}, TEST_HOST)], TEST_UUID, id="one_device"),
        pytest.param(
            [({(DOMAIN, TEST_UUID), ("other_domain", "1234")}, TEST_HOST)],
            TEST_UUID,
            id="identifier_of_other_integration",
        ),
        pytest.param(
            [({(DOMAIN, OTHER_UUID)}, OTHER_HOST), ({(DOMAIN, TEST_UUID)}, TEST_HOST)],
            TEST_UUID,
            id="unit_replaced_at_new_host",
        ),
        pytest.param(
            [({(DOMAIN, OTHER_UUID)}, TEST_HOST), ({(DOMAIN, TEST_UUID)}, TEST_HOST)],
            TEST_UUID,
            id="unit_replaced_at_same_host",
        ),
        pytest.param(
            [({(DOMAIN, TEST_UUID)}, TEST_HOST), ({(DOMAIN, OTHER_UUID)}, OTHER_HOST)],
            TEST_UUID,
            id="back_to_first_unit",
        ),
        pytest.param([], None, id="no_device"),
    ],
)
async def test_migrate_entry_without_unique_id(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    devices: list[tuple[set[tuple[str, str]], str]],
    unique_id: str | None,
) -> None:
    """Test that an old entry takes its unique ID from its current device."""
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_HOST: TEST_HOST, CONF_NAME: TEST_NAME}
    )
    entry.add_to_hass(hass)
    for identifiers, host in devices:
        freezer.tick()
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers=identifiers,
            configuration_url=f"http://{host}",
        )

    await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.minor_version == 2
    assert entry.unique_id == unique_id


@pytest.mark.usefixtures("mock_setup_entry")
async def test_migrate_entry_unit_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that an old entry does not take the unique ID of another entry."""
    mock_config_entry.add_to_hass(hass)
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_HOST: OTHER_HOST, CONF_NAME: "Vallox 2"}
    )
    entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, TEST_UUID)}
    )

    await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.minor_version == 2
    assert entry.unique_id is None
    assert mock_config_entry.unique_id == TEST_UUID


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


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_unit_offline_after_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_vallox_client: AsyncMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that the entities become unavailable while the unit is offline."""
    entity_ids = [
        entry.entity_id
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
    ]

    mock_vallox_client.fetch_metric_data.side_effect = ValloxApiException(
        "Unit offline"
    )
    freezer.tick(STATE_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert {hass.states.get(entity_id).state for entity_id in entity_ids} == {
        STATE_UNAVAILABLE
    }

    mock_vallox_client.fetch_metric_data.side_effect = None
    freezer.tick(STATE_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert STATE_UNAVAILABLE not in {
        hass.states.get(entity_id).state for entity_id in entity_ids
    }
