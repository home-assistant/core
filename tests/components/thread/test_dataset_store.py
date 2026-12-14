"""Test the thread dataset store."""

import asyncio
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import flush_store
from python_otbr_api.tlv_parser import parse_tlv
from zeroconf.asyncio import AsyncServiceInfo

from homeassistant.components.thread import dataset_store, discovery
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.file import WriteError

from . import (
    DATASET_1,
    DATASET_1_LARGER_TIMESTAMP,
    DATASET_1_NO_ACTIVETIMESTAMP,
    DATASET_1_NO_EXTPANID,
    DATASET_2,
    DATASET_3,
    ROUTER_DISCOVERY_GOOGLE_1,
    ROUTER_DISCOVERY_HASS,
    TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    TEST_BORDER_AGENT_ID,
)

# Same as DATASET_1, but with hex letters in the extended PAN ID, which a
# lookup that minds case would miss
DATASET_1_LETTERS = DATASET_1.replace("02081111111122222222", "0208ABCDEF0123456789")

# Same as DATASET_1, but PAN ID moved to the end
DATASET_1_REORDERED = (
    "0E080000000000010000000300000F35060004001FFFE0020811111111222222220708FDAD70BF"
    "E5AA15DD051000112233445566778899AABBCCDDEEFF030E4F70656E54687265616444656D6F04"
    "10445F2B5CA6F2A93A55CE570A70EFEECB0C0402A0F7F801021234"
)

DATASET_1_BAD_CHANNEL = (
    "0E080000000000010000000035060004001FFFE0020811111111222222220708FDAD70BF"
    "E5AA15DD051000112233445566778899AABBCCDDEEFF030E4F70656E54687265616444656D6F01"
    "0212340410445F2B5CA6F2A93A55CE570A70EFEECB0C0402A0F7F8"
)

DATASET_1_NO_CHANNEL = (
    "0E08000000000001000035060004001FFFE0020811111111222222250708FDAD70BF"
    "E5AA15DD051000112233445566778899AABBCCDDEEFF030E4F70656E54687265616444656D6F01"
    "0212340410445F2B5CA6F2A93A55CE570A70EFEECB0C0402A0F7F8"
)

# Same as DATASET_1 but with WAKEUP_CHANNEL (type 0x4A) appended, same timestamp
DATASET_1_WITH_WAKEUP_CHANNEL = (
    "0E080000000000010000000300000F35060004001FFFE0020811111111222222220708FDAD70BF"
    "E5AA15DD051000112233445566778899AABBCCDDEEFF030E4F70656E54687265616444656D6F01"
    "0212340410445F2B5CA6F2A93A55CE570A70EFEECB0C0402A0F7F84A0300000B"
)

# Same as DATASET_1 but with the legacy Beacons bit set in the security policy
# (02A0F7F8 -> 02A0FFF8), same timestamp. Newer OpenThread versions clear this
# bit by default without bumping the active timestamp.
DATASET_1_WITH_BEACONS_FLAG = (
    "0E080000000000010000000300000F35060004001FFFE0020811111111222222220708FDAD70BF"
    "E5AA15DD051000112233445566778899AABBCCDDEEFF030E4F70656E54687265616444656D6F01"
    "0212340410445F2B5CA6F2A93A55CE570A70EFEECB0C0402A0FFF8"
)

# Same as DATASET_1 but with a different security policy rotation time (672h ->
# 673h, 02A0F7F8 -> 02A1F7F8), same timestamp. A genuine security policy change.
DATASET_1_OTHER_SECURITY_POLICY = (
    "0E080000000000010000000300000F35060004001FFFE0020811111111222222220708FDAD70BF"
    "E5AA15DD051000112233445566778899AABBCCDDEEFF030E4F70656E54687265616444656D6F01"
    "0212340410445F2B5CA6F2A93A55CE570A70EFEECB0C0402A1F7F8"
)


async def test_add_invalid_dataset(hass: HomeAssistant) -> None:
    """Test adding an invalid dataset."""
    with pytest.raises(HomeAssistantError) as exc_info:
        await dataset_store.async_add_dataset(hass, "source", "DEADBEEF")

    assert exc_info.value.translation_key == "invalid_dataset_tlv"
    assert exc_info.value.translation_placeholders is None

    store = await dataset_store.async_get_store(hass)
    assert len(store.datasets) == 0


async def test_update_dataset(hass: HomeAssistant) -> None:
    """Only a network the same source added is updated; none is added."""
    assert (
        await dataset_store.async_update_dataset(hass, "source", DATASET_1)
        is dataset_store.DatasetAddResult.DISCARDED
    )
    store = await dataset_store.async_get_store(hass)
    assert len(store.datasets) == 0

    await dataset_store.async_add_dataset(hass, "source", DATASET_1)
    assert (
        await dataset_store.async_update_dataset(
            hass, "other", DATASET_1_LARGER_TIMESTAMP
        )
        is dataset_store.DatasetAddResult.DISCARDED
    )
    assert next(iter(store.datasets.values())).tlv == DATASET_1

    assert (
        await dataset_store.async_update_dataset(
            hass,
            "source",
            DATASET_1_LARGER_TIMESTAMP,
            preferred_border_agent_id="0102030405060708090a0b0c0d0e0f10",
            preferred_extended_address="1122334455667788",
        )
        is dataset_store.DatasetAddResult.STORED
    )
    assert len(store.datasets) == 1
    entry = next(iter(store.datasets.values()))
    assert entry.tlv == DATASET_1_LARGER_TIMESTAMP
    # No preferred border agent is set by an update...
    assert entry.preferred_border_agent_id is None
    assert entry.preferred_extended_address is None

    # ...but the address of the one set follows when its ID matches.
    store.async_set_preferred_border_agent(
        entry.id, "0102030405060708090a0b0c0d0e0f10", "1122334455667788"
    )
    await dataset_store.async_update_dataset(
        hass,
        "source",
        DATASET_1_LARGER_TIMESTAMP,
        preferred_border_agent_id="0102030405060708090a0b0c0d0e0f10",
        preferred_extended_address="8877665544332211",
    )
    entry = next(iter(store.datasets.values()))
    assert entry.preferred_extended_address == "8877665544332211"


async def test_get_dataset_id(hass: HomeAssistant) -> None:
    """The ID of a network's stored dataset is found by its extended PAN ID."""
    assert await dataset_store.async_get_dataset_id(hass, "abcdef0123456789") is None

    await dataset_store.async_add_dataset(hass, "source", DATASET_1_LETTERS)
    store = await dataset_store.async_get_store(hass)
    dataset_id = next(iter(store.datasets))
    for extended_pan_id in ("abcdef0123456789", "ABCDEF0123456789"):
        assert (
            await dataset_store.async_get_dataset_id(hass, extended_pan_id)
            == dataset_id
        )


async def test_get_dataset_source(hass: HomeAssistant) -> None:
    """The source of a network's stored dataset is found by its extended PAN ID."""
    assert (
        await dataset_store.async_get_dataset_source(hass, "abcdef0123456789") is None
    )

    await dataset_store.async_add_dataset(hass, "source", DATASET_1_LETTERS)
    for extended_pan_id in ("abcdef0123456789", "ABCDEF0123456789"):
        assert (
            await dataset_store.async_get_dataset_source(hass, extended_pan_id)
            == "source"
        )


async def test_add_dataset_twice(hass: HomeAssistant) -> None:
    """Test adding dataset twice does nothing."""
    assert (
        await dataset_store.async_add_dataset(hass, "source", DATASET_1)
        is dataset_store.DatasetAddResult.STORED
    )

    store = await dataset_store.async_get_store(hass)
    assert len(store.datasets) == 1
    created = list(store.datasets.values())[0].created

    await dataset_store.async_add_dataset(hass, "new_source", DATASET_1)
    assert len(store.datasets) == 1
    assert list(store.datasets.values())[0].created == created


async def test_add_dataset_reordered(hass: HomeAssistant) -> None:
    """Test adding dataset with keys in a different order does nothing."""
    await dataset_store.async_add_dataset(hass, "source", DATASET_1)

    store = await dataset_store.async_get_store(hass)
    assert len(store.datasets) == 1
    created = list(store.datasets.values())[0].created

    assert (
        await dataset_store.async_add_dataset(hass, "new_source", DATASET_1_REORDERED)
        is dataset_store.DatasetAddResult.STORED
    )
    assert len(store.datasets) == 1
    assert list(store.datasets.values())[0].created == created
    # STORED is about the dataset, not the bytes: the stored TLV is untouched.
    assert list(store.datasets.values())[0].tlv == DATASET_1


async def test_delete_dataset_twice(hass: HomeAssistant) -> None:
    """Test deleting dataset twice raises."""
    await dataset_store.async_add_dataset(hass, "source", DATASET_1)
    await dataset_store.async_add_dataset(hass, "source", DATASET_2)

    store = await dataset_store.async_get_store(hass)
    dataset_id = list(store.datasets.values())[1].id

    store.async_delete(dataset_id)
    assert len(store.datasets) == 1

    with pytest.raises(KeyError, match=f"'{dataset_id}'"):
        store.async_delete(dataset_id)
    assert len(store.datasets) == 1


async def test_delete_preferred_dataset(hass: HomeAssistant) -> None:
    """Test deleting preferred dataset raises."""
    await dataset_store.async_add_dataset(hass, "source", DATASET_1)

    store = await dataset_store.async_get_store(hass)
    dataset_id = list(store.datasets.values())[0].id
    store.preferred_dataset = dataset_id

    with pytest.raises(HomeAssistantError, match="attempt to remove preferred dataset"):
        store.async_delete(dataset_id)
    assert len(store.datasets) == 1


async def test_get_dataset(hass: HomeAssistant) -> None:
    """Test get the preferred dataset."""
    assert await dataset_store.async_get_dataset(hass, "blah") is None

    await dataset_store.async_add_dataset(hass, "source", DATASET_1)
    store = await dataset_store.async_get_store(hass)
    dataset_id = list(store.datasets.values())[0].id

    assert (await dataset_store.async_get_dataset(hass, dataset_id)) == DATASET_1


async def test_get_preferred_dataset(hass: HomeAssistant) -> None:
    """Test get the preferred dataset."""
    assert await dataset_store.async_get_preferred_dataset(hass) is None

    await dataset_store.async_add_dataset(hass, "source", DATASET_1)

    store = await dataset_store.async_get_store(hass)
    dataset_id = list(store.datasets.values())[0].id
    store.preferred_dataset = dataset_id

    assert (await dataset_store.async_get_preferred_dataset(hass)) == DATASET_1


async def test_dataset_properties(hass: HomeAssistant) -> None:
    """Test dataset entry properties."""
    datasets = [
        {"source": "Google", "tlv": DATASET_1},
        {"source": "Multipan", "tlv": DATASET_2},
        {"source": "🎅", "tlv": DATASET_3},
        {"source": "test2", "tlv": DATASET_1_NO_CHANNEL},
    ]

    for dataset in datasets:
        await dataset_store.async_add_dataset(hass, dataset["source"], dataset["tlv"])

    store = await dataset_store.async_get_store(hass)
    for dataset in store.datasets.values():
        if dataset.source == "Google":
            dataset_1 = dataset
        if dataset.source == "Multipan":
            dataset_2 = dataset
        if dataset.source == "🎅":
            dataset_3 = dataset
        if dataset.source == "test2":
            dataset_4 = dataset

    dataset = store.async_get(dataset_1.id)
    assert dataset == dataset_1
    assert dataset.channel == 15
    assert dataset.extended_pan_id == "1111111122222222"
    assert dataset.network_name == "OpenThreadDemo"
    assert dataset.pan_id == "1234"

    dataset = store.async_get(dataset_2.id)
    assert dataset == dataset_2
    assert dataset.channel == 15
    assert dataset.extended_pan_id == "1111111122222233"
    assert dataset.network_name == "HomeAssistant!"
    assert dataset.pan_id == "1234"

    dataset = store.async_get(dataset_3.id)
    assert dataset == dataset_3
    assert dataset.channel == 15
    assert dataset.extended_pan_id == "1111111122222244"
    assert dataset.network_name == "~🐣🐥🐤~"
    assert dataset.pan_id == "1234"

    dataset = store.async_get(dataset_4.id)
    assert dataset == dataset_4
    assert dataset.channel is None


@pytest.mark.parametrize(
    "dataset",
    [DATASET_1_BAD_CHANNEL, DATASET_1_NO_EXTPANID, DATASET_1_NO_ACTIVETIMESTAMP],
)
async def test_add_bad_dataset(hass: HomeAssistant, dataset: str) -> None:
    """Test adding a bad dataset."""
    with pytest.raises(HomeAssistantError):
        await dataset_store.async_add_dataset(hass, "test", dataset)


async def test_update_dataset_newer(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test updating a dataset."""
    await dataset_store.async_add_dataset(hass, "test", DATASET_1)
    assert (
        await dataset_store.async_add_dataset(hass, "test", DATASET_1_LARGER_TIMESTAMP)
        is dataset_store.DatasetAddResult.STORED
    )

    store = await dataset_store.async_get_store(hass)
    assert len(store.datasets) == 1
    assert list(store.datasets.values())[0].tlv == DATASET_1_LARGER_TIMESTAMP

    assert (
        "Updating dataset with same extended PAN ID and newer active timestamp"
        in caplog.text
    )
    assert (
        "Got dataset with same extended PAN ID and same or older active timestamp"
        not in caplog.text
    )


async def test_update_dataset_older(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test updating a dataset."""
    await dataset_store.async_add_dataset(hass, "test", DATASET_1_LARGER_TIMESTAMP)
    assert (
        await dataset_store.async_add_dataset(hass, "test", DATASET_1)
        is dataset_store.DatasetAddResult.DISCARDED
    )

    store = await dataset_store.async_get_store(hass)
    assert len(store.datasets) == 1
    assert list(store.datasets.values())[0].tlv == DATASET_1_LARGER_TIMESTAMP

    assert (
        "Updating dataset with same extended PAN ID and newer active timestamp"
        not in caplog.text
    )
    assert (
        "Got dataset with same extended PAN ID and same or older active timestamp"
        in caplog.text
    )


@pytest.mark.parametrize(
    ("stored", "updated"),
    [
        # WAKEUP_CHANNEL was added to OpenThread but the wake-up protocol isn't
        # defined yet, so a dataset that only adds this field is equivalent.
        pytest.param(DATASET_1, DATASET_1_WITH_WAKEUP_CHANNEL, id="wakeup_channel"),
        # Newer OpenThread versions clear the legacy Beacons bit in the security
        # policy without bumping the active timestamp.
        pytest.param(DATASET_1_WITH_BEACONS_FLAG, DATASET_1, id="beacons_flag"),
    ],
)
async def test_update_dataset_equivalent(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    stored: str,
    updated: str,
) -> None:
    """Test that an equivalent dataset with the same timestamp is silently accepted.

    Some OpenThread Border Router versions report functionally equivalent
    datasets without incrementing the active timestamp. We update the stored
    TLV without logging a warning.
    """
    await dataset_store.async_add_dataset(hass, "test", stored)
    await dataset_store.async_add_dataset(hass, "test", updated)

    store = await dataset_store.async_get_store(hass)
    assert len(store.datasets) == 1
    assert list(store.datasets.values())[0].tlv == updated

    assert (
        "Got dataset with same extended PAN ID and same or older active timestamp"
        not in caplog.text
    )


async def test_update_dataset_changed_security_policy(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a genuine security policy change with the same timestamp warns.

    Only the ignored Beacons bit and WAKEUP_CHANNEL are treated as equivalent;
    any other change (here the rotation time) is still reported.
    """
    await dataset_store.async_add_dataset(hass, "test", DATASET_1)
    await dataset_store.async_add_dataset(hass, "test", DATASET_1_OTHER_SECURITY_POLICY)

    store = await dataset_store.async_get_store(hass)
    assert len(store.datasets) == 1
    assert list(store.datasets.values())[0].tlv == DATASET_1

    assert (
        "Got dataset with same extended PAN ID and same or older active timestamp"
        in caplog.text
    )


@pytest.mark.parametrize(
    ("stored", "dataset", "discarded"),
    [
        pytest.param(DATASET_1, DATASET_1, False, id="same"),
        pytest.param(DATASET_1, DATASET_1_WITH_WAKEUP_CHANNEL, False, id="equivalent"),
        pytest.param(DATASET_1, DATASET_1_OTHER_SECURITY_POLICY, True, id="different"),
        pytest.param(DATASET_1, DATASET_1_LARGER_TIMESTAMP, False, id="newer"),
        pytest.param(DATASET_1_LARGER_TIMESTAMP, DATASET_1, True, id="older"),
        pytest.param(DATASET_1, DATASET_2, False, id="other_network"),
    ],
)
async def test_would_discard(
    hass: HomeAssistant, stored: str, dataset: str, discarded: bool
) -> None:
    """Test async_would_discard tells what async_add does."""
    await dataset_store.async_add_dataset(hass, "test", stored)
    store = await dataset_store.async_get_store(hass)

    assert store.async_would_discard(parse_tlv(dataset)) is discarded
    result = await dataset_store.async_add_dataset(hass, "test", dataset)
    assert (result is dataset_store.DatasetAddResult.DISCARDED) is discarded


async def test_would_discard_incomplete(hass: HomeAssistant) -> None:
    """Test async_would_discard without an extended PAN ID or active timestamp."""
    await dataset_store.async_add_dataset(hass, "test", DATASET_1)
    store = await dataset_store.async_get_store(hass)

    assert not store.async_would_discard(parse_tlv(DATASET_1_NO_EXTPANID))
    assert store.async_would_discard(parse_tlv(DATASET_1_NO_ACTIVETIMESTAMP))


async def test_load_datasets(hass: HomeAssistant) -> None:
    """Make sure that we can load/save data correctly."""

    datasets = [
        {
            "source": "Google",
            "tlv": DATASET_1,
        },
        {
            "source": "Multipan",
            "tlv": DATASET_2,
        },
        {
            "source": "🎅",
            "tlv": DATASET_3,
        },
    ]

    store1 = await dataset_store.async_get_store(hass)
    for dataset in datasets:
        store1.async_add(dataset["source"], dataset["tlv"], None, None)
    assert len(store1.datasets) == 3
    dataset_id = list(store1.datasets.values())[0].id
    store1.preferred_dataset = dataset_id

    for dataset in store1.datasets.values():
        if dataset.source == "Google":
            dataset_1_store_1 = dataset
        if dataset.source == "Multipan":
            dataset_2_store_1 = dataset
        if dataset.source == "🎅":
            dataset_3_store_1 = dataset

    assert store1.preferred_dataset == dataset_1_store_1.id

    with pytest.raises(HomeAssistantError):
        store1.async_delete(dataset_1_store_1.id)
    store1.async_delete(dataset_2_store_1.id)

    assert len(store1.datasets) == 2

    store2 = dataset_store.DatasetStore(hass)
    await flush_store(store1._store)
    await store2.async_load()

    assert len(store2.datasets) == 2

    for dataset in store2.datasets.values():
        if dataset.source == "Google":
            dataset_1_store_2 = dataset
        if dataset.source == "🎅":
            dataset_3_store_2 = dataset

    assert list(store1.datasets) == list(store2.datasets)

    assert dataset_1_store_1 == dataset_1_store_2
    assert dataset_3_store_1 == dataset_3_store_2


async def test_loading_datasets_from_storage(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test loading stored datasets on start."""
    hass_storage[dataset_store.STORAGE_KEY] = {
        "version": dataset_store.STORAGE_VERSION_MAJOR,
        "minor_version": dataset_store.STORAGE_VERSION_MINOR,
        "data": {
            "datasets": [
                {
                    "created": "2023-02-02T09:41:13.746514+00:00",
                    "id": "id1",
                    "preferred_border_agent_id": "230C6A1AC57F6F4BE262ACF32E5EF52C",
                    "preferred_extended_address": "AEEB2F594B570BBF",
                    "source": "source_1",
                    "tlv": DATASET_1,
                },
                {
                    "created": "2023-02-02T09:41:13.746514+00:00",
                    "id": "id2",
                    "preferred_border_agent_id": None,
                    "preferred_extended_address": "AEEB2F594B570BBF",
                    "source": "source_2",
                    "tlv": DATASET_2,
                },
                {
                    "created": "2023-02-02T09:41:13.746514+00:00",
                    "id": "id3",
                    "preferred_border_agent_id": None,
                    "preferred_extended_address": None,
                    "source": "source_3",
                    "tlv": DATASET_3,
                },
            ],
            "preferred_dataset": "id1",
        },
    }

    store = await dataset_store.async_get_store(hass)
    assert len(store.datasets) == 3
    assert store.preferred_dataset == "id1"


async def test_migrate_drop_bad_datasets(
    hass: HomeAssistant, hass_storage: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    """Test migrating the dataset store when the store has bad datasets."""
    hass_storage[dataset_store.STORAGE_KEY] = {
        "version": dataset_store.STORAGE_VERSION_MAJOR,
        "minor_version": 1,
        "data": {
            "datasets": [
                {
                    "created": "2023-02-02T09:41:13.746514+00:00",
                    "id": "id1",
                    "source": "source_1",
                    "tlv": DATASET_1,
                },
                {
                    "created": "2023-02-02T09:41:13.746514+00:00",
                    "id": "id2",
                    "source": "source_2",
                    "tlv": DATASET_1_NO_EXTPANID,
                },
                {
                    "created": "2023-02-02T09:41:13.746514+00:00",
                    "id": "id3",
                    "source": "source_3",
                    "tlv": DATASET_1_NO_ACTIVETIMESTAMP,
                },
            ],
            "preferred_dataset": "id1",
        },
    }

    store = await dataset_store.async_get_store(hass)
    assert len(store.datasets) == 1
    assert list(store.datasets.values())[0].tlv == DATASET_1
    assert store.preferred_dataset == "id1"

    assert caplog.text.count("Dropped invalid Thread dataset") == 2
    assert "'NETWORKKEY': '**REDACTED**'" in caplog.text


async def test_migrate_drop_bad_datasets_preferred(
    hass: HomeAssistant, hass_storage: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    """Test migrating the dataset store when the store has bad datasets."""
    hass_storage[dataset_store.STORAGE_KEY] = {
        "version": dataset_store.STORAGE_VERSION_MAJOR,
        "minor_version": 1,
        "data": {
            "datasets": [
                {
                    "created": "2023-02-02T09:41:13.746514+00:00",
                    "id": "id1",
                    "source": "source_1",
                    "tlv": DATASET_1,
                },
                {
                    "created": "2023-02-02T09:41:13.746514+00:00",
                    "id": "id2",
                    "source": "source_2",
                    "tlv": DATASET_1_NO_EXTPANID,
                },
            ],
            "preferred_dataset": "id2",
        },
    }

    store = await dataset_store.async_get_store(hass)
    assert len(store.datasets) == 1
    assert store.preferred_dataset is None


async def test_migrate_drop_duplicate_datasets(
    hass: HomeAssistant, hass_storage: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    """Test migrating the dataset store when the store has duplicated datasets."""
    hass_storage[dataset_store.STORAGE_KEY] = {
        "version": dataset_store.STORAGE_VERSION_MAJOR,
        "minor_version": 1,
        "data": {
            "datasets": [
                {
                    "created": "2023-02-02T09:41:13.746514+00:00",
                    "id": "id1",
                    "source": "source_1",
                    "tlv": DATASET_1,
                },
                {
                    "created": "2023-02-02T09:41:13.746514+00:00",
                    "id": "id2",
                    "source": "source_2",
                    "tlv": DATASET_1_LARGER_TIMESTAMP,
                },
            ],
            "preferred_dataset": None,
        },
    }

    store = await dataset_store.async_get_store(hass)
    assert len(store.datasets) == 1
    assert list(store.datasets.values())[0].tlv == DATASET_1_LARGER_TIMESTAMP
    assert store.preferred_dataset is None

    assert "Dropped duplicated Thread dataset" in caplog.text
    assert "'NETWORKKEY': '**REDACTED**'" in caplog.text


async def test_migrate_drop_duplicate_datasets_2(
    hass: HomeAssistant, hass_storage: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    """Test migrating the dataset store when the store has duplicated datasets."""
    hass_storage[dataset_store.STORAGE_KEY] = {
        "version": dataset_store.STORAGE_VERSION_MAJOR,
        "minor_version": 1,
        "data": {
            "datasets": [
                {
                    "created": "2023-02-02T09:41:13.746514+00:00",
                    "id": "id2",
                    "source": "source_2",
                    "tlv": DATASET_1_LARGER_TIMESTAMP,
                },
                {
                    "created": "2023-02-02T09:41:13.746514+00:00",
                    "id": "id1",
                    "source": "source_1",
                    "tlv": DATASET_1,
                },
            ],
            "preferred_dataset": None,
        },
    }

    store = await dataset_store.async_get_store(hass)
    assert len(store.datasets) == 1
    assert list(store.datasets.values())[0].tlv == DATASET_1_LARGER_TIMESTAMP
    assert store.preferred_dataset is None

    assert "Dropped duplicated Thread dataset" in caplog.text
    assert "'NETWORKKEY': '**REDACTED**'" in caplog.text


async def test_migrate_drop_duplicate_datasets_preferred(
    hass: HomeAssistant, hass_storage: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    """Test migrating the dataset store when the store has duplicated datasets."""
    hass_storage[dataset_store.STORAGE_KEY] = {
        "version": dataset_store.STORAGE_VERSION_MAJOR,
        "minor_version": 1,
        "data": {
            "datasets": [
                {
                    "created": "2023-02-02T09:41:13.746514+00:00",
                    "id": "id1",
                    "source": "source_1",
                    "tlv": DATASET_1,
                },
                {
                    "created": "2023-02-02T09:41:13.746514+00:00",
                    "id": "id2",
                    "source": "source_2",
                    "tlv": DATASET_1_LARGER_TIMESTAMP,
                },
            ],
            "preferred_dataset": "id1",
        },
    }

    store = await dataset_store.async_get_store(hass)
    assert len(store.datasets) == 1
    assert list(store.datasets.values())[0].tlv == DATASET_1
    assert store.preferred_dataset == "id1"

    assert "Dropped duplicated Thread dataset" in caplog.text
    assert "duplicate of preferred dataset" in caplog.text
    assert "'NETWORKKEY': '**REDACTED**'" in caplog.text


async def test_migrate_set_default_border_agent_id(
    hass: HomeAssistant, hass_storage: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    """Test migrating the dataset store adds default border agent."""
    hass_storage[dataset_store.STORAGE_KEY] = {
        "version": 1,
        "minor_version": 2,
        "data": {
            "datasets": [
                {
                    "created": "2023-02-02T09:41:13.746514+00:00",
                    "id": "id1",
                    "source": "source_1",
                    "tlv": DATASET_1,
                },
            ],
            "preferred_dataset": "id1",
        },
    }

    store = await dataset_store.async_get_store(hass)
    assert store.datasets[store._preferred_dataset].preferred_border_agent_id is None
    assert store.datasets[store._preferred_dataset].preferred_extended_address is None


async def test_set_preferred_border_agent_id(hass: HomeAssistant) -> None:
    """Test set the preferred border agent ID of a dataset."""
    assert await dataset_store.async_get_preferred_dataset(hass) is None

    with pytest.raises(HomeAssistantError):
        await dataset_store.async_add_dataset(
            hass, "source", DATASET_3, preferred_border_agent_id="blah"
        )

    store = await dataset_store.async_get_store(hass)
    assert len(store.datasets) == 0

    with pytest.raises(HomeAssistantError):
        await dataset_store.async_add_dataset(
            hass, "source", DATASET_3, preferred_border_agent_id="bleh"
        )
    assert len(store.datasets) == 0

    await dataset_store.async_add_dataset(hass, "source", DATASET_2)
    assert len(store.datasets) == 1
    assert list(store.datasets.values())[0].preferred_border_agent_id is None

    with pytest.raises(HomeAssistantError):
        await dataset_store.async_add_dataset(
            hass, "source", DATASET_2, preferred_border_agent_id="blah"
        )
    assert list(store.datasets.values())[0].preferred_border_agent_id is None

    store = await dataset_store.async_get_store(hass)
    dataset_id = list(store.datasets.values())[0].id
    with pytest.raises(HomeAssistantError):
        await store.async_set_preferred_border_agent(dataset_id, "blah", None)
    assert list(store.datasets.values())[0].preferred_border_agent_id is None

    await dataset_store.async_add_dataset(hass, "source", DATASET_1)
    assert len(store.datasets) == 2
    assert list(store.datasets.values())[1].preferred_border_agent_id is None

    with pytest.raises(HomeAssistantError):
        await dataset_store.async_add_dataset(
            hass, "source", DATASET_1_LARGER_TIMESTAMP, preferred_border_agent_id="blah"
        )
    assert list(store.datasets.values())[1].preferred_border_agent_id is None


async def test_set_preferred_border_agent_id_and_extended_address(
    hass: HomeAssistant,
) -> None:
    """Test set the preferred border agent ID and extended address of a dataset."""
    assert await dataset_store.async_get_preferred_dataset(hass) is None

    await dataset_store.async_add_dataset(
        hass,
        "source",
        DATASET_3,
        preferred_border_agent_id="blah",
        preferred_extended_address="bleh",
    )

    store = await dataset_store.async_get_store(hass)
    assert len(store.datasets) == 1
    assert list(store.datasets.values())[0].preferred_border_agent_id == "blah"
    assert list(store.datasets.values())[0].preferred_extended_address == "bleh"

    await dataset_store.async_add_dataset(
        hass,
        "source",
        DATASET_3,
        preferred_border_agent_id="bleh",
        preferred_extended_address="bleh",
    )
    assert list(store.datasets.values())[0].preferred_border_agent_id == "blah"
    assert list(store.datasets.values())[0].preferred_extended_address == "bleh"

    await dataset_store.async_add_dataset(hass, "source", DATASET_2)
    assert len(store.datasets) == 2
    assert list(store.datasets.values())[1].preferred_border_agent_id is None
    assert list(store.datasets.values())[1].preferred_extended_address is None

    await dataset_store.async_add_dataset(
        hass,
        "source",
        DATASET_2,
        preferred_border_agent_id="blah",
        preferred_extended_address="bleh",
    )
    assert list(store.datasets.values())[1].preferred_border_agent_id == "blah"
    assert list(store.datasets.values())[1].preferred_extended_address == "bleh"

    await dataset_store.async_add_dataset(hass, "source", DATASET_1)
    assert len(store.datasets) == 3
    assert list(store.datasets.values())[2].preferred_border_agent_id is None
    assert list(store.datasets.values())[2].preferred_extended_address is None

    await dataset_store.async_add_dataset(
        hass,
        "source",
        DATASET_1_LARGER_TIMESTAMP,
        preferred_border_agent_id="blah",
        preferred_extended_address="bleh",
    )
    assert list(store.datasets.values())[2].preferred_border_agent_id == "blah"
    assert list(store.datasets.values())[2].preferred_extended_address == "bleh"


async def test_set_preferred_extended_address(hass: HomeAssistant) -> None:
    """Test set the preferred extended address of a dataset."""
    assert await dataset_store.async_get_preferred_dataset(hass) is None

    await dataset_store.async_add_dataset(
        hass, "source", DATASET_3, preferred_extended_address="blah"
    )

    store = await dataset_store.async_get_store(hass)
    assert len(store.datasets) == 1
    assert list(store.datasets.values())[0].preferred_extended_address == "blah"

    await dataset_store.async_add_dataset(
        hass, "source", DATASET_3, preferred_extended_address="bleh"
    )
    assert list(store.datasets.values())[0].preferred_extended_address == "blah"

    await dataset_store.async_add_dataset(hass, "source", DATASET_2)
    assert len(store.datasets) == 2
    assert list(store.datasets.values())[1].preferred_extended_address is None

    await dataset_store.async_add_dataset(
        hass, "source", DATASET_2, preferred_extended_address="blah"
    )
    assert list(store.datasets.values())[1].preferred_extended_address == "blah"

    await dataset_store.async_add_dataset(hass, "source", DATASET_1)
    assert len(store.datasets) == 3
    assert list(store.datasets.values())[2].preferred_extended_address is None

    await dataset_store.async_add_dataset(
        hass, "source", DATASET_1_LARGER_TIMESTAMP, preferred_extended_address="blah"
    )
    assert list(store.datasets.values())[2].preferred_extended_address == "blah"


async def test_refresh_preferred_extended_address(hass: HomeAssistant) -> None:
    """Test the preferred extended address is refreshed when the border agent ID matches.

    An OTBR upgrade can regenerate the extended address while keeping the same
    border agent ID. In that case the stored extended address should be updated
    so the preferred border agent keeps being recognized.
    """
    await dataset_store.async_add_dataset(
        hass,
        "source",
        DATASET_1,
        preferred_border_agent_id="baid",
        preferred_extended_address="old_address",
    )

    store = await dataset_store.async_get_store(hass)
    assert len(store.datasets) == 1
    entry = list(store.datasets.values())[0]
    assert entry.preferred_border_agent_id == "baid"
    assert entry.preferred_extended_address == "old_address"

    # Same dataset and border agent ID, new extended address: refresh the address
    await dataset_store.async_add_dataset(
        hass,
        "source",
        DATASET_1,
        preferred_border_agent_id="baid",
        preferred_extended_address="new_address",
    )
    entry = list(store.datasets.values())[0]
    assert entry.preferred_border_agent_id == "baid"
    assert entry.preferred_extended_address == "new_address"

    # Different border agent ID: leave the preferred border agent untouched
    await dataset_store.async_add_dataset(
        hass,
        "source",
        DATASET_1,
        preferred_border_agent_id="other_baid",
        preferred_extended_address="other_address",
    )
    entry = list(store.datasets.values())[0]
    assert entry.preferred_border_agent_id == "baid"
    assert entry.preferred_extended_address == "new_address"

    # Newer dataset (same extended PAN ID) with matching border agent ID: refresh
    await dataset_store.async_add_dataset(
        hass,
        "source",
        DATASET_1_LARGER_TIMESTAMP,
        preferred_border_agent_id="baid",
        preferred_extended_address="newest_address",
    )
    entry = list(store.datasets.values())[0]
    assert entry.preferred_border_agent_id == "baid"
    assert entry.preferred_extended_address == "newest_address"


async def test_automatically_set_preferred_dataset(
    hass: HomeAssistant, mock_async_zeroconf: MagicMock
) -> None:
    """Test automatically setting the first dataset as the preferred dataset."""
    add_service_listener_called = asyncio.Event()
    remove_service_listener_called = asyncio.Event()

    async def mock_add_service_listener(type_: str, listener: Any):
        add_service_listener_called.set()

    async def mock_remove_service_listener(listener: Any):
        remove_service_listener_called.set()

    mock_async_zeroconf.async_add_service_listener = AsyncMock(
        side_effect=mock_add_service_listener
    )
    mock_async_zeroconf.async_remove_service_listener = AsyncMock(
        side_effect=mock_remove_service_listener
    )
    mock_async_zeroconf.async_get_service_info = AsyncMock()

    with patch(
        "homeassistant.components.thread.dataset_store.BORDER_AGENT_DISCOVERY_TIMEOUT",
        0.1,
    ):
        await dataset_store.async_add_dataset(
            hass,
            "source",
            DATASET_1,
            preferred_border_agent_id=TEST_BORDER_AGENT_ID.hex(),
            preferred_extended_address=TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
        )

        # Wait for discovery to start
        await add_service_listener_called.wait()
        mock_async_zeroconf.async_add_service_listener.assert_called_once_with(
            "_meshcop._udp.local.", ANY
        )

        # Discover a service matching our router
        listener: discovery.ThreadRouterDiscovery.ThreadServiceListener = (
            mock_async_zeroconf.async_add_service_listener.mock_calls[0][1][1]
        )
        mock_async_zeroconf.async_get_service_info.return_value = AsyncServiceInfo(
            **ROUTER_DISCOVERY_HASS
        )
        listener.add_service(
            None, ROUTER_DISCOVERY_HASS["type_"], ROUTER_DISCOVERY_HASS["name"]
        )

        # Wait for discovery of other routers to time out and discovery to stop
        await remove_service_listener_called.wait()

    store = await dataset_store.async_get_store(hass)
    assert (
        list(store.datasets.values())[0].preferred_border_agent_id
        == TEST_BORDER_AGENT_ID.hex()
    )
    assert (
        list(store.datasets.values())[0].preferred_extended_address
        == TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex()
    )
    assert await dataset_store.async_get_preferred_dataset(hass) == DATASET_1


async def test_automatically_set_preferred_dataset_already_set(
    hass: HomeAssistant, mock_async_zeroconf: MagicMock
) -> None:
    """Test a preference chosen during discovery is not overwritten.

    Discovery runs for up to BORDER_AGENT_DISCOVERY_TIMEOUT. Anything that
    picks a preferred dataset in that window knows the network as it is now,
    including a border router that has just been migrated to another network.
    """
    add_service_listener_called = asyncio.Event()
    remove_service_listener_called = asyncio.Event()

    async def mock_add_service_listener(type_: str, listener: Any):
        add_service_listener_called.set()

    async def mock_remove_service_listener(listener: Any):
        remove_service_listener_called.set()

    mock_async_zeroconf.async_add_service_listener = AsyncMock(
        side_effect=mock_add_service_listener
    )
    mock_async_zeroconf.async_remove_service_listener = AsyncMock(
        side_effect=mock_remove_service_listener
    )
    mock_async_zeroconf.async_get_service_info = AsyncMock()

    with patch(
        "homeassistant.components.thread.dataset_store.BORDER_AGENT_DISCOVERY_TIMEOUT",
        0.1,
    ):
        await dataset_store.async_add_dataset(
            hass,
            "source",
            DATASET_1,
            preferred_border_agent_id=TEST_BORDER_AGENT_ID.hex(),
            preferred_extended_address=TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
        )

        await add_service_listener_called.wait()

        # Another network becomes the preferred one while discovery runs.
        store = await dataset_store.async_get_store(hass)
        store.async_add("other", DATASET_2, None, None)
        other_id = next(
            entry.id for entry in store.datasets.values() if entry.tlv == DATASET_2
        )
        store.preferred_dataset = other_id

        # Discover a service matching our router
        listener: discovery.ThreadRouterDiscovery.ThreadServiceListener = (
            mock_async_zeroconf.async_add_service_listener.mock_calls[0][1][1]
        )
        mock_async_zeroconf.async_get_service_info.return_value = AsyncServiceInfo(
            **ROUTER_DISCOVERY_HASS
        )
        listener.add_service(
            None, ROUTER_DISCOVERY_HASS["type_"], ROUTER_DISCOVERY_HASS["name"]
        )

        await remove_service_listener_called.wait()

    assert store.preferred_dataset == other_id
    assert await dataset_store.async_get_preferred_dataset(hass) == DATASET_2


async def test_automatically_set_preferred_dataset_deleted(
    hass: HomeAssistant, mock_async_zeroconf: MagicMock
) -> None:
    """Test a dataset deleted during discovery is not set as preferred.

    The preferred-dataset setter raises KeyError for an unknown dataset, and
    async_delete only refuses to delete the preferred dataset, which this one
    is not yet.
    """
    add_service_listener_called = asyncio.Event()

    async def mock_add_service_listener(type_: str, listener: Any):
        add_service_listener_called.set()

    mock_async_zeroconf.async_add_service_listener = AsyncMock(
        side_effect=mock_add_service_listener
    )
    mock_async_zeroconf.async_remove_service_listener = AsyncMock()
    mock_async_zeroconf.async_get_service_info = AsyncMock()

    with patch(
        "homeassistant.components.thread.dataset_store.BORDER_AGENT_DISCOVERY_TIMEOUT",
        0.1,
    ):
        await dataset_store.async_add_dataset(
            hass,
            "source",
            DATASET_1,
            preferred_border_agent_id=TEST_BORDER_AGENT_ID.hex(),
            preferred_extended_address=TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
        )

        await add_service_listener_called.wait()

        # The dataset is deleted while discovery runs.
        store = await dataset_store.async_get_store(hass)
        dataset_id = next(
            entry.id for entry in store.datasets.values() if entry.tlv == DATASET_1
        )
        store.async_delete(dataset_id)

        # Discover a service matching our router
        listener: discovery.ThreadRouterDiscovery.ThreadServiceListener = (
            mock_async_zeroconf.async_add_service_listener.mock_calls[0][1][1]
        )
        mock_async_zeroconf.async_get_service_info.return_value = AsyncServiceInfo(
            **ROUTER_DISCOVERY_HASS
        )
        listener.add_service(
            None, ROUTER_DISCOVERY_HASS["type_"], ROUTER_DISCOVERY_HASS["name"]
        )

        # Awaiting the task directly propagates the KeyError the guard prevents.
        await store._set_preferred_dataset_task

    assert store.preferred_dataset is None
    assert await dataset_store.async_get_preferred_dataset(hass) is None


async def test_automatically_set_preferred_dataset_own_and_other_router(
    hass: HomeAssistant, mock_async_zeroconf: MagicMock
) -> None:
    """Test automatically setting the first dataset as the preferred dataset.

    In this test case both our own and another router are found.
    """
    add_service_listener_called = asyncio.Event()
    remove_service_listener_called = asyncio.Event()

    async def mock_add_service_listener(type_: str, listener: Any):
        add_service_listener_called.set()

    async def mock_remove_service_listener(listener: Any):
        remove_service_listener_called.set()

    mock_async_zeroconf.async_add_service_listener = AsyncMock(
        side_effect=mock_add_service_listener
    )
    mock_async_zeroconf.async_remove_service_listener = AsyncMock(
        side_effect=mock_remove_service_listener
    )
    mock_async_zeroconf.async_get_service_info = AsyncMock()

    with patch(
        "homeassistant.components.thread.dataset_store.BORDER_AGENT_DISCOVERY_TIMEOUT",
        0.1,
    ):
        await dataset_store.async_add_dataset(
            hass,
            "source",
            DATASET_1,
            preferred_border_agent_id=TEST_BORDER_AGENT_ID.hex(),
            preferred_extended_address=TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
        )

        # Wait for discovery to start
        await add_service_listener_called.wait()
        mock_async_zeroconf.async_add_service_listener.assert_called_once_with(
            "_meshcop._udp.local.", ANY
        )

        # Discover a service matching our router
        listener: discovery.ThreadRouterDiscovery.ThreadServiceListener = (
            mock_async_zeroconf.async_add_service_listener.mock_calls[0][1][1]
        )
        mock_async_zeroconf.async_get_service_info.return_value = AsyncServiceInfo(
            **ROUTER_DISCOVERY_HASS
        )
        listener.add_service(
            None, ROUTER_DISCOVERY_HASS["type_"], ROUTER_DISCOVERY_HASS["name"]
        )

        # Discover another router
        listener: discovery.ThreadRouterDiscovery.ThreadServiceListener = (
            mock_async_zeroconf.async_add_service_listener.mock_calls[0][1][1]
        )
        mock_async_zeroconf.async_get_service_info.return_value = AsyncServiceInfo(
            **ROUTER_DISCOVERY_GOOGLE_1
        )
        listener.add_service(
            None, ROUTER_DISCOVERY_GOOGLE_1["type_"], ROUTER_DISCOVERY_GOOGLE_1["name"]
        )

        # Wait for discovery to stop
        await remove_service_listener_called.wait()

    store = await dataset_store.async_get_store(hass)
    assert (
        list(store.datasets.values())[0].preferred_border_agent_id
        == TEST_BORDER_AGENT_ID.hex()
    )
    assert (
        list(store.datasets.values())[0].preferred_extended_address
        == TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex()
    )
    assert await dataset_store.async_get_preferred_dataset(hass) is None


async def test_automatically_set_preferred_dataset_other_router(
    hass: HomeAssistant, mock_async_zeroconf: MagicMock
) -> None:
    """Test automatically setting the first dataset as the preferred dataset.

    In this test case another router is found.
    """
    add_service_listener_called = asyncio.Event()
    remove_service_listener_called = asyncio.Event()

    async def mock_add_service_listener(type_: str, listener: Any):
        add_service_listener_called.set()

    async def mock_remove_service_listener(listener: Any):
        remove_service_listener_called.set()

    mock_async_zeroconf.async_add_service_listener = AsyncMock(
        side_effect=mock_add_service_listener
    )
    mock_async_zeroconf.async_remove_service_listener = AsyncMock(
        side_effect=mock_remove_service_listener
    )
    mock_async_zeroconf.async_get_service_info = AsyncMock()

    with patch(
        "homeassistant.components.thread.dataset_store.BORDER_AGENT_DISCOVERY_TIMEOUT",
        0.1,
    ):
        await dataset_store.async_add_dataset(
            hass,
            "source",
            DATASET_1,
            preferred_border_agent_id=TEST_BORDER_AGENT_ID.hex(),
            preferred_extended_address=TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
        )

        # Wait for discovery to start
        await add_service_listener_called.wait()
        mock_async_zeroconf.async_add_service_listener.assert_called_once_with(
            "_meshcop._udp.local.", ANY
        )

        # Discover another router
        listener: discovery.ThreadRouterDiscovery.ThreadServiceListener = (
            mock_async_zeroconf.async_add_service_listener.mock_calls[0][1][1]
        )
        mock_async_zeroconf.async_get_service_info.return_value = AsyncServiceInfo(
            **ROUTER_DISCOVERY_GOOGLE_1
        )
        listener.add_service(
            None, ROUTER_DISCOVERY_GOOGLE_1["type_"], ROUTER_DISCOVERY_GOOGLE_1["name"]
        )

        # Wait for discovery to stop
        await remove_service_listener_called.wait()

    store = await dataset_store.async_get_store(hass)
    assert (
        list(store.datasets.values())[0].preferred_border_agent_id
        == TEST_BORDER_AGENT_ID.hex()
    )
    assert (
        list(store.datasets.values())[0].preferred_extended_address
        == TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex()
    )
    assert await dataset_store.async_get_preferred_dataset(hass) is None


async def test_automatically_set_preferred_dataset_no_router(
    hass: HomeAssistant, mock_async_zeroconf: MagicMock
) -> None:
    """Test automatically setting the first dataset as the preferred dataset.

    In this test case no routers are found.
    """
    add_service_listener_called = asyncio.Event()
    remove_service_listener_called = asyncio.Event()

    async def mock_add_service_listener(type_: str, listener: Any):
        add_service_listener_called.set()

    async def mock_remove_service_listener(listener: Any):
        remove_service_listener_called.set()

    mock_async_zeroconf.async_add_service_listener = AsyncMock(
        side_effect=mock_add_service_listener
    )
    mock_async_zeroconf.async_remove_service_listener = AsyncMock(
        side_effect=mock_remove_service_listener
    )
    mock_async_zeroconf.async_get_service_info = AsyncMock()

    with patch(
        "homeassistant.components.thread.dataset_store.BORDER_AGENT_DISCOVERY_TIMEOUT",
        0.1,
    ):
        await dataset_store.async_add_dataset(
            hass,
            "source",
            DATASET_1,
            preferred_border_agent_id=TEST_BORDER_AGENT_ID.hex(),
            preferred_extended_address=TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
        )

        # Wait for discovery to start
        await add_service_listener_called.wait()
        mock_async_zeroconf.async_add_service_listener.assert_called_once_with(
            "_meshcop._udp.local.", ANY
        )

        # Wait for discovery of other routers to time out and discovery to stop
        await remove_service_listener_called.wait()

    store = await dataset_store.async_get_store(hass)
    assert (
        list(store.datasets.values())[0].preferred_border_agent_id
        == TEST_BORDER_AGENT_ID.hex()
    )
    assert (
        list(store.datasets.values())[0].preferred_extended_address
        == TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex()
    )
    assert await dataset_store.async_get_preferred_dataset(hass) is None


async def test_add_dataset_returns_stored(hass: HomeAssistant) -> None:
    """Test adding a dataset for a new network reports it was stored."""
    store = await dataset_store.async_get_store(hass)

    assert (
        store.async_add("test", DATASET_1, None, None)
        is dataset_store.DatasetAddResult.STORED
    )
    assert (
        await dataset_store.async_add_dataset(hass, "test", DATASET_2)
        is dataset_store.DatasetAddResult.STORED
    )


async def test_add_dataset_discarded_by_concurrent_write(hass: HomeAssistant) -> None:
    """Test an add beaten to the store by a newer dataset is discarded."""
    await dataset_store.async_add_dataset(hass, "test", DATASET_1)
    store = await dataset_store.async_get_store(hass)

    await dataset_store.async_add_dataset(hass, "other", DATASET_1_LARGER_TIMESTAMP)

    assert (
        await dataset_store.async_add_dataset(hass, "test", DATASET_1)
        is dataset_store.DatasetAddResult.DISCARDED
    )
    assert len(store.datasets) == 1
    assert list(store.datasets.values())[0].tlv == DATASET_1_LARGER_TIMESTAMP


async def test_add_dataset_stored_refreshes_border_agent(hass: HomeAssistant) -> None:
    """Test STORED covers an identical dataset refreshing the border agent."""
    await dataset_store.async_add_dataset(hass, "test", DATASET_1)
    store = await dataset_store.async_get_store(hass)

    assert (
        await dataset_store.async_add_dataset(
            hass,
            "test",
            DATASET_1,
            preferred_border_agent_id="230C6A1AC57F6F4BE262ACF32E5EF52C",
            preferred_extended_address="AEEB2F594B570BBF",
        )
        is dataset_store.DatasetAddResult.STORED
    )
    entry = list(store.datasets.values())[0]
    assert entry.preferred_border_agent_id == "230C6A1AC57F6F4BE262ACF32E5EF52C"
    assert entry.preferred_extended_address == "AEEB2F594B570BBF"


async def test_add_dataset_discarded_keeps_border_agent(hass: HomeAssistant) -> None:
    """Test DISCARDED means nothing about the entry changed."""
    await dataset_store.async_add_dataset(
        hass,
        "test",
        DATASET_1_LARGER_TIMESTAMP,
        preferred_border_agent_id="230C6A1AC57F6F4BE262ACF32E5EF52C",
        preferred_extended_address="AEEB2F594B570BBF",
    )
    store = await dataset_store.async_get_store(hass)

    assert (
        await dataset_store.async_add_dataset(
            hass,
            "test",
            DATASET_1,
            preferred_border_agent_id="230C6A1AC57F6F4BE262ACF32E5EF52D",
            preferred_extended_address="AEEB2F594B570BB0",
        )
        is dataset_store.DatasetAddResult.DISCARDED
    )
    entry = list(store.datasets.values())[0]
    assert entry.tlv == DATASET_1_LARGER_TIMESTAMP
    assert entry.preferred_border_agent_id == "230C6A1AC57F6F4BE262ACF32E5EF52C"
    assert entry.preferred_extended_address == "AEEB2F594B570BBF"


async def test_network_tlvs(hass: HomeAssistant) -> None:
    """The TLVs stored for a network are found by its extended PAN ID, in any case."""
    await dataset_store.async_add_dataset(hass, "test", DATASET_1)
    await dataset_store.async_add_dataset(hass, "test", DATASET_2)
    store = await dataset_store.async_get_store(hass)
    xpan = next(iter(store.datasets.values())).extended_pan_id

    assert store.async_network_tlvs(xpan.upper()) == frozenset({DATASET_1})
    assert store.async_network_tlvs("0102030405060708") == frozenset()


async def test_a_save_cut_off_goes_on(hass: HomeAssistant) -> None:
    """Calling off what saves the store leaves the save running to its end."""
    store = await dataset_store.async_get_store(hass)
    saving = asyncio.Event()
    release = asyncio.Event()
    saved = asyncio.Event()

    async def slow_save(*_args: Any) -> None:
        saving.set()
        await release.wait()
        saved.set()

    with patch(
        "homeassistant.components.thread.dataset_store.Store.async_save",
        side_effect=slow_save,
    ):
        task = asyncio.create_task(store.async_save())
        await saving.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()
        async with asyncio.timeout(1):
            await saved.wait()


async def test_a_save_not_written_is_scheduled_again(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """What a direct save cannot write goes out with a later save."""
    store = await dataset_store.async_get_store(hass)
    await dataset_store.async_add_dataset(hass, "source", DATASET_1)

    with (
        patch.object(
            dataset_store.Store,
            "_async_write_data",
            side_effect=WriteError("disk full"),
        ),
        pytest.raises(WriteError),
    ):
        await store.async_save()
    assert dataset_store.STORAGE_KEY not in hass_storage

    await flush_store(store._store)
    assert [
        dataset["tlv"]
        for dataset in hass_storage[dataset_store.STORAGE_KEY]["data"]["datasets"]
    ] == [DATASET_1]


async def test_a_save_takes_the_store_as_it_is_when_it_runs(
    hass: HomeAssistant,
) -> None:
    """A dataset added while a save waits to run is saved with it."""
    store = await dataset_store.async_get_store(hass)
    with patch(
        "homeassistant.components.thread.dataset_store.Store.async_save"
    ) as save:
        task = asyncio.create_task(store.async_save())
        await asyncio.sleep(0)
        store.async_add("test", DATASET_1, None, None)
        await task

    assert len(save.call_args.args[0]["datasets"]) == 1
