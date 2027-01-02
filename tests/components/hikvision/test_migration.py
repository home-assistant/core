"""Test moving Hikvision entries from a random ID to a stable one."""

from unittest.mock import MagicMock
import uuid

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
import requests

from homeassistant.components.hikvision.const import DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, STATE_OFF
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import TEST_USERNAME

FIRST_ID = "0f0c8d3e-5a55-4d0e-9a3a-1b6f6c1d2e01"
SECOND_ID = "9b2f7c11-3c9d-4b7a-8f25-7d1f3a4b5c02"
STABLE_ID = str(uuid.uuid5(uuid.NAMESPACE_URL, "serialNumber:sn1"))
OWN_RANDOM_LOOKING_ID = "5d3a9f40-7e21-4c86-b0d9-2a8e6f1c7b03"

MOTION = "binary_sensor.front_camera_motion"


@pytest.fixture
def mock_config_entry(mock_config_entry: MockConfigEntry) -> MockConfigEntry:
    """Return an entry made with a random ID."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=mock_config_entry.title,
        data=dict(mock_config_entry.data),
        unique_id=FIRST_ID,
    )


@pytest.fixture(autouse=True)
def mock_stable_id(mock_hikcamera: MagicMock) -> MagicMock:
    """Make the device answer with the stable ID pyHik derives."""
    camera = mock_hikcamera.return_value
    camera.get_id = STABLE_ID
    camera.id_source = "derived"
    # Not known to the setups that registered the devices below
    camera.mac_address = ""
    return camera


def _register(
    hass: HomeAssistant, entry: MockConfigEntry, device_id: str, channel: str = ""
) -> tuple[dr.DeviceEntry, er.RegistryEntry]:
    """Register a device and its motion sensor, as an earlier setup did."""
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"{device_id}{channel}")},
        name="Front Camera",
    )
    entity = er.async_get(hass).async_get_or_create(
        "binary_sensor",
        DOMAIN,
        f"{device_id}_Motion_{channel[1:] or 1}",
        config_entry=entry,
        device_id=device.id,
        suggested_object_id="front_camera_motion",
    )
    return device, entity


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up an entry that was added before."""
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_first_registered_is_kept(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the first device and entity are moved, and the later ones removed."""
    mock_config_entry.add_to_hass(hass)
    first_device, first_entity = _register(hass, mock_config_entry, FIRST_ID)
    device_registry.async_update_device(first_device.id, name_by_user="Porch")
    freezer.tick(60)
    second_device, second_entity = _register(hass, mock_config_entry, SECOND_ID)
    assert first_entity.entity_id == MOTION
    assert second_entity.entity_id == f"{MOTION}_2"

    await _setup(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.unique_id == STABLE_ID
    [device] = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert device.id == first_device.id
    assert device.identifiers == {(DOMAIN, STABLE_ID)}
    assert device.name_by_user == "Porch"
    assert device_registry.async_get(second_device.id) is None

    motion = entity_registry.async_get(MOTION)
    assert motion.id == first_entity.id
    assert motion.unique_id == f"{STABLE_ID}_Motion_1"
    assert motion.device_id == first_device.id
    assert entity_registry.async_get(f"{MOTION}_2") is None
    assert hass.states.get(MOTION).state == STATE_OFF


async def test_what_already_has_the_stable_id_is_kept(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the entity that works now is kept, next to an older one that does not.

    Setups since pyHik 0.5.1 already registered the stable ID. An entity only the
    older device has moves to the kept one. One under another kind of ID is left alone.
    """
    mock_config_entry.add_to_hass(hass)
    old_device, _ = _register(hass, mock_config_entry, FIRST_ID)
    line_crossing = entity_registry.async_get_or_create(
        "binary_sensor",
        DOMAIN,
        f"{FIRST_ID}_Line Crossing_1",
        config_entry=mock_config_entry,
        device_id=old_device.id,
    )
    freezer.tick(60)
    device, entity = _register(hass, mock_config_entry, STABLE_ID)
    unrelated = entity_registry.async_get_or_create(
        "binary_sensor",
        DOMAIN,
        "DS-2CD2142FWD-I20170124_Motion_1",
        config_entry=mock_config_entry,
        device_id=device.id,
    )

    await _setup(hass, mock_config_entry)

    assert device_registry.async_get(old_device.id) is None
    assert device_registry.async_get(device.id).identifiers == {(DOMAIN, STABLE_ID)}
    assert entity_registry.async_get(MOTION) is None
    assert entity_registry.async_get(entity.entity_id).id == entity.id
    assert hass.states.get(entity.entity_id).state == STATE_OFF
    moved = entity_registry.async_get(line_crossing.entity_id)
    assert moved.unique_id == f"{STABLE_ID}_Line Crossing_1"
    assert moved.device_id == device.id
    assert entity_registry.async_get(unrelated.entity_id) == unrelated


@pytest.mark.parametrize("amount_of_channels", [2])
@pytest.mark.usefixtures("mock_hik_nvr")
async def test_recorder_channels_are_moved(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test each channel of a recorder keeps its own device."""
    mock_config_entry.add_to_hass(hass)
    first = [
        _register(hass, mock_config_entry, FIRST_ID, channel)[0]
        for channel in ("", "_1", "_2")
    ]
    freezer.tick(60)
    _register(hass, mock_config_entry, SECOND_ID)
    _register(hass, mock_config_entry, SECOND_ID, "_1")

    await _setup(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    devices = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert {device.id: device.identifiers for device in devices} == {
        first[0].id: {(DOMAIN, STABLE_ID)},
        first[1].id: {(DOMAIN, f"{STABLE_ID}_1")},
        first[2].id: {(DOMAIN, f"{STABLE_ID}_2")},
    }
    assert device_registry.async_get(first[1].id).via_device_id == first[0].id
    assert not [
        entity
        for entity in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
        if not entity.unique_id.startswith(STABLE_ID)
    ]


async def test_setting_up_again_changes_nothing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the move happens once."""
    mock_config_entry.add_to_hass(hass)
    _register(hass, mock_config_entry, FIRST_ID)
    await _setup(hass, mock_config_entry)
    entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    devices = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert (
        er.async_entries_for_config_entry(entity_registry, mock_config_entry.entry_id)
        == entities
    )
    assert (
        dr.async_entries_for_config_entry(device_registry, mock_config_entry.entry_id)
        == devices
    )


@pytest.mark.parametrize(
    ("stored_id", "given_id", "id_source"),
    [
        # Still a random ID: it would be wrong again at the next connection
        (FIRST_ID, SECOND_ID, "random"),
        # The device's own ID, one that looks random
        (OWN_RANDOM_LOOKING_ID, OWN_RANDOM_LOOKING_ID, "device"),
        # An entry made with the stable ID, or with a device's own ID
        (STABLE_ID, STABLE_ID, "derived"),
        ("DS-2CD2142FWD-I20170124", STABLE_ID, "derived"),
        (FIRST_ID.upper(), STABLE_ID, "derived"),
        (None, STABLE_ID, "derived"),
    ],
)
async def test_other_entries_keep_their_id(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_stable_id: MagicMock,
    stored_id: str | None,
    given_id: str,
    id_source: str,
) -> None:
    """Test only an entry with a random ID is moved, and only to a derived one."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=stored_id)
    mock_stable_id.get_id = given_id
    mock_stable_id.id_source = id_source

    await _setup(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.unique_id == stored_id


@pytest.mark.parametrize("other_unique_id", [STABLE_ID, SECOND_ID])
async def test_device_added_twice_is_not_moved(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    other_unique_id: str,
) -> None:
    """Test nothing is moved while another entry has the stable ID or its entities."""
    other = MockConfigEntry(
        domain=DOMAIN, title="Same camera", unique_id=other_unique_id
    )
    other.add_to_hass(hass)
    _, other_entity = _register(hass, other, STABLE_ID)
    mock_config_entry.add_to_hass(hass)
    device, entity = _register(hass, mock_config_entry, FIRST_ID)

    await _setup(hass, mock_config_entry)

    assert mock_config_entry.unique_id == FIRST_ID
    assert "and Same camera are the same Hikvision device" in caplog.text
    assert device_registry.async_get(device.id).identifiers == {(DOMAIN, FIRST_ID)}
    assert entity_registry.async_get(entity.entity_id).unique_id == entity.unique_id
    assert entity_registry.async_get(other_entity.entity_id)


async def test_offline_device_is_moved_once_it_answers(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test an offline device delays the move, without harming the entry."""
    mock_config_entry.add_to_hass(hass)
    mock_hikcamera.side_effect = requests.exceptions.ConnectionError
    await _setup(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.unique_id == FIRST_ID

    mock_hikcamera.side_effect = None
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.unique_id == STABLE_ID


async def test_rejected_password_is_replaced_before_the_move(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_stable_id: MagicMock,
) -> None:
    """Test an entry with a random ID can be reauthenticated, and is then moved."""
    mock_config_entry.add_to_hass(hass)
    mock_stable_id.get_id = None
    mock_stable_id.id_source = None
    mock_stable_id.auth_failed = True
    await _setup(hass, mock_config_entry)
    [flow] = hass.config_entries.flow.async_progress()
    assert flow["context"]["source"] == SOURCE_REAUTH
    assert mock_config_entry.unique_id == FIRST_ID

    mock_stable_id.get_id = STABLE_ID
    mock_stable_id.id_source = "derived"
    mock_stable_id.auth_failed = False
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_PASSWORD] == "new-password"
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.unique_id == STABLE_ID


async def test_reauth_still_refuses_a_device_with_its_own_id(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_stable_id: MagicMock,
) -> None:
    """Test a device that reports its own ID is not taken for the entry's."""
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reauth_flow(hass)
    mock_stable_id.get_id = "DS-2CD2142FWD-I20170124"
    mock_stable_id.id_source = "device"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_device"
