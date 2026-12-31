"""Tests for the HomeKit IID manager."""

from typing import Any
from unittest.mock import patch
from uuid import UUID

from pytest_homeassistant.common import MockConfigEntry, async_load_json_object_fixture

from homeassistant.components.homekit.const import DOMAIN
from homeassistant.components.homekit.iidmanager import (
    AccessoryIIDStorage,
    get_iid_storage_filename_for_entry_id,
)
from homeassistant.core import HomeAssistant
from homeassistant.util.uuid import random_uuid_hex


async def test_iid_generation_and_restore(
    hass: HomeAssistant, iid_storage, hass_storage: dict[str, Any]
) -> None:
    """Test generating iids and restoring them from storage."""
    entry = MockConfigEntry(domain=DOMAIN)

    iid_storage = AccessoryIIDStorage(hass, entry)
    await iid_storage.async_initialize()

    random_service_uuid = UUID(random_uuid_hex())
    random_characteristic_uuid = UUID(random_uuid_hex())

    iid1 = iid_storage.get_or_allocate_iid(
        1, random_service_uuid, None, random_characteristic_uuid, None
    )
    iid2 = iid_storage.get_or_allocate_iid(
        1, random_service_uuid, None, random_characteristic_uuid, None
    )
    assert iid1 == iid2

    service_only_iid1 = iid_storage.get_or_allocate_iid(
        1, random_service_uuid, None, None, None
    )
    service_only_iid2 = iid_storage.get_or_allocate_iid(
        1, random_service_uuid, None, None, None
    )
    assert service_only_iid1 == service_only_iid2
    assert service_only_iid1 != iid1

    service_only_iid_with_unique_id1 = iid_storage.get_or_allocate_iid(
        1, random_service_uuid, "any", None, None
    )
    service_only_iid_with_unique_id2 = iid_storage.get_or_allocate_iid(
        1, random_service_uuid, "any", None, None
    )
    assert service_only_iid_with_unique_id1 == service_only_iid_with_unique_id2
    assert service_only_iid_with_unique_id1 != service_only_iid1

    unique_char_iid1 = iid_storage.get_or_allocate_iid(
        1, random_service_uuid, None, random_characteristic_uuid, "any"
    )
    unique_char_iid2 = iid_storage.get_or_allocate_iid(
        1, random_service_uuid, None, random_characteristic_uuid, "any"
    )
    assert unique_char_iid1 == unique_char_iid2
    assert unique_char_iid1 != iid1

    unique_service_unique_char_iid1 = iid_storage.get_or_allocate_iid(
        1, random_service_uuid, "any", random_characteristic_uuid, "any"
    )
    unique_service_unique_char_iid2 = iid_storage.get_or_allocate_iid(
        1, random_service_uuid, "any", random_characteristic_uuid, "any"
    )
    assert unique_service_unique_char_iid1 == unique_service_unique_char_iid2
    assert unique_service_unique_char_iid1 != iid1

    unique_service_unique_char_new_aid_iid1 = iid_storage.get_or_allocate_iid(
        2, random_service_uuid, "any", random_characteristic_uuid, "any"
    )
    unique_service_unique_char_new_aid_iid2 = iid_storage.get_or_allocate_iid(
        2, random_service_uuid, "any", random_characteristic_uuid, "any"
    )
    assert (
        unique_service_unique_char_new_aid_iid1
        == unique_service_unique_char_new_aid_iid2
    )
    await iid_storage.async_save()

    iid_storage2 = AccessoryIIDStorage(hass, entry)
    await iid_storage2.async_initialize()
    iid3 = iid_storage2.get_or_allocate_iid(
        1, random_service_uuid, None, random_characteristic_uuid, None
    )
    assert iid3 == iid1


async def test_iid_storage_filename(
    hass: HomeAssistant, iid_storage, hass_storage: dict[str, Any]
) -> None:
    """Test iid storage uses the expected filename."""
    entry = MockConfigEntry(domain=DOMAIN)

    iid_storage = AccessoryIIDStorage(hass, entry)
    await iid_storage.async_initialize()
    assert iid_storage.store.path.endswith(
        get_iid_storage_filename_for_entry_id(entry.entry_id)
    )


async def test_iid_migration_to_v2(
    hass: HomeAssistant, iid_storage, hass_storage: dict[str, Any]
) -> None:
    """Test iid storage migration."""
    v1_iids = await async_load_json_object_fixture(hass, "iids_v1", DOMAIN)
    v2_iids = await async_load_json_object_fixture(hass, "iids_v2", DOMAIN)
    hass_storage["homekit.v1.iids"] = v1_iids
    hass_storage["homekit.v2.iids"] = v2_iids

    iid_storage_v2 = AccessoryIIDStorage(
        hass, MockConfigEntry(domain=DOMAIN, entry_id="v1")
    )
    await iid_storage_v2.async_initialize()

    iid_storage_v1 = AccessoryIIDStorage(
        hass, MockConfigEntry(domain=DOMAIN, entry_id="v2")
    )
    await iid_storage_v1.async_initialize()

    assert iid_storage_v1.allocations == iid_storage_v2.allocations
    assert iid_storage_v1.allocated_iids == iid_storage_v2.allocated_iids

    assert len(iid_storage_v2.allocations) == 12

    for allocations in iid_storage_v2.allocations.values():
        assert allocations["3E___"] == 1


async def test_iid_migration_to_v2_with_underscore(
    hass: HomeAssistant, iid_storage, hass_storage: dict[str, Any]
) -> None:
    """Test iid storage migration with underscore."""
    v1_iids = await async_load_json_object_fixture(
        hass, "iids_v1_with_underscore", DOMAIN
    )
    v2_iids = await async_load_json_object_fixture(
        hass, "iids_v2_with_underscore", DOMAIN
    )
    hass_storage["homekit.v1_with_underscore.iids"] = v1_iids
    hass_storage["homekit.v2_with_underscore.iids"] = v2_iids

    iid_storage_v2 = AccessoryIIDStorage(
        hass, MockConfigEntry(domain=DOMAIN, entry_id="v1_with_underscore")
    )
    await iid_storage_v2.async_initialize()

    iid_storage_v1 = AccessoryIIDStorage(
        hass, MockConfigEntry(domain=DOMAIN, entry_id="v2_with_underscore")
    )
    await iid_storage_v1.async_initialize()

    assert iid_storage_v1.allocations == iid_storage_v2.allocations
    assert iid_storage_v1.allocated_iids == iid_storage_v2.allocated_iids

    assert len(iid_storage_v2.allocations) == 2

    for allocations in iid_storage_v2.allocations.values():
        assert allocations["3E___"] == 1


async def test_iid_generation_and_restore_v2(
    hass: HomeAssistant, iid_storage, hass_storage: dict[str, Any]
) -> None:
    """Test generating iids and restoring them from storage."""
    entry = MockConfigEntry(domain=DOMAIN)

    iid_storage = AccessoryIIDStorage(hass, entry)
    await iid_storage.async_initialize()
    not_accessory_info_service_iid = iid_storage.get_or_allocate_iid(
        1, "000000AA-0000-1000-8000-0026BB765291", None, None, None
    )
    assert not_accessory_info_service_iid == 2
    assert iid_storage.allocated_iids == {"1": [1, 2]}
    not_accessory_info_service_iid_2 = iid_storage.get_or_allocate_iid(
        1, "000000BB-0000-1000-8000-0026BB765291", None, None, None
    )
    assert not_accessory_info_service_iid_2 == 3
    assert iid_storage.allocated_iids == {"1": [1, 2, 3]}
    not_accessory_info_service_iid_2 = iid_storage.get_or_allocate_iid(
        1, "000000BB-0000-1000-8000-0026BB765291", None, None, None
    )
    assert not_accessory_info_service_iid_2 == 3
    assert iid_storage.allocated_iids == {"1": [1, 2, 3]}
    accessory_info_service_iid = iid_storage.get_or_allocate_iid(
        1, "0000003E-0000-1000-8000-0026BB765291", None, None, None
    )
    assert accessory_info_service_iid == 1
    assert iid_storage.allocated_iids == {"1": [1, 2, 3]}
    accessory_info_service_iid = iid_storage.get_or_allocate_iid(
        1, "0000003E-0000-1000-8000-0026BB765291", None, None, None
    )
    assert accessory_info_service_iid == 1
    assert iid_storage.allocated_iids == {"1": [1, 2, 3]}
    accessory_info_service_iid = iid_storage.get_or_allocate_iid(
        2, "0000003E-0000-1000-8000-0026BB765291", None, None, None
    )
    assert accessory_info_service_iid == 1
    assert iid_storage.allocated_iids == {"1": [1, 2, 3], "2": [1]}


async def test_iid_moved_to_new_unique_id(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test IIDs moved to a new unique id are kept after a restore."""
    entry = MockConfigEntry(domain=DOMAIN)
    iid_storage = AccessoryIIDStorage(hass, entry)
    await iid_storage.async_initialize()
    service_uuid = UUID(random_uuid_hex())
    char_uuid = UUID(random_uuid_hex())
    service_iid = iid_storage.get_or_allocate_iid(1, service_uuid, "Game A", None, None)
    char_iid = iid_storage.get_or_allocate_iid(
        1, service_uuid, "Game A", char_uuid, None
    )

    with patch.object(iid_storage, "_async_schedule_save") as mock_save:
        iid_storage.move_iid(1, service_iid, service_uuid, "Game B", None, None)
        iid_storage.move_iid(1, char_iid, service_uuid, "Game B", char_uuid, None)
    assert mock_save.call_count == 2
    await iid_storage.async_save()

    restored = AccessoryIIDStorage(hass, entry)
    await restored.async_initialize()
    assert (
        restored.get_or_allocate_iid(1, service_uuid, "Game B", None, None)
        == service_iid
    )
    assert (
        restored.get_or_allocate_iid(1, service_uuid, "Game B", char_uuid, None)
        == char_iid
    )
    # The old unique id no longer owns the moved IIDs
    assert restored.get_or_allocate_iid(1, service_uuid, "Game A", None, None) not in (
        service_iid,
        char_iid,
    )


async def test_iid_move_keeps_replaced_iids_reserved(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test IIDs replaced by a move are not given to another input after a restore."""
    entry = MockConfigEntry(domain=DOMAIN)
    iid_storage = AccessoryIIDStorage(hass, entry)
    await iid_storage.async_initialize()
    service_uuid = UUID(random_uuid_hex())
    game_a_iid = iid_storage.get_or_allocate_iid(1, service_uuid, "Game A", None, None)
    game_b_iid = iid_storage.get_or_allocate_iid(1, service_uuid, "Game B", None, None)

    iid_storage.move_iid(1, game_a_iid, service_uuid, "Game B", None, None)
    await iid_storage.async_save()

    restored = AccessoryIIDStorage(hass, entry)
    await restored.async_initialize()
    assert (
        restored.get_or_allocate_iid(1, service_uuid, "Game B", None, None)
        == game_a_iid
    )
    assert (
        restored.get_or_allocate_iid(1, service_uuid, "Game C", None, None) > game_b_iid
    )
