"""Last-known overview storage, without backend history or event replay."""

import asyncio
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any
from unittest.mock import Mock, patch

from lorawan_connection import (
    AddedEvent,
    DeviceEvent,
    GatewayReception,
    JoinEvent,
    RemovedEvent,
    StatusEvent,
    Unsubscribe,
    UplinkEvent,
)
from lorawan_connection.mock import MockConnection
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_test_home_assistant

from homeassistant.components.lorawan import async_register_connection
from homeassistant.components.lorawan.connection import DATA_REGISTRY
from homeassistant.components.lorawan.const import DOMAIN
from homeassistant.components.lorawan.metadata import STORAGE_KEY, restore_observation
from homeassistant.components.lorawan.websocket_api import _snapshot
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import RegisterBackend
from .helpers import DESCRIPTOR, ExampleDevice


def _observe(backend: MockConnection) -> None:
    now = dt_util.utcnow()
    backend.emit(
        UplinkEvent(
            descriptor=DESCRIPTOR,
            received_at=now,
            data=b"private application payload",
            f_port=99,
            receptions=(GatewayReception("gateway", -85, 7.5),),
        )
    )
    backend.emit(JoinEvent(descriptor=DESCRIPTOR, received_at=now, dev_addr="abcdef01"))
    backend.emit(
        StatusEvent(
            descriptor=DESCRIPTOR,
            received_at=now,
            battery_level=42,
            battery_level_unavailable=False,
            external_power_source=False,
            margin=3,
        )
    )


async def test_restart(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    registered_backend: RegisterBackend,
) -> None:
    """A fresh HA instance restores only the overview, not application events."""
    backend, _ = await registered_backend("network", [DESCRIPTOR])
    _observe(backend)
    before = _snapshot(hass)
    await hass.async_stop()
    device = before["devices"][0]
    assert hass_storage[STORAGE_KEY]["data"] == {
        "network": {
            DESCRIPTOR.dev_eui: {
                "uplink": {
                    "received_at": device["last_uplink"],
                    "receptions": [{"gateway_id": "gateway", "rssi": -85, "snr": 7.5}],
                },
                "join": {"received_at": device["last_join"]},
                "status": {
                    "received_at": device["last_status"],
                    "battery_level": 42,
                    "external_power_source": False,
                    "margin": 3,
                },
            }
        }
    }

    async with async_test_home_assistant() as restarted:
        entry = MockConfigEntry(domain="test_provider", entry_id="network")
        entry.add_to_hass(restarted)
        assert await async_setup_component(restarted, DOMAIN, {})
        replacement = MockConnection([DESCRIPTOR], stack_type="example")
        listener = Mock()
        await replacement.async_subscribe(listener=listener)
        await async_register_connection(restarted, entry, connection=replacement)
        assert _snapshot(restarted) == before
        listener.assert_called_once()
        assert isinstance(listener.call_args.args[0], AddedEvent)
        await restarted.async_stop()


@pytest.mark.parametrize("offset", [-1, 0, 1])
async def test_live_during_subscription(
    hass: HomeAssistant, registered_backend: RegisterBackend, offset: int
) -> None:
    """Merge each observation after asynchronous inventory; ties favor live."""
    backend, unregister = await registered_backend("network", [DESCRIPTOR])
    _observe(backend)
    old = _snapshot(hass)["devices"][0]
    timestamp = dt_util.parse_datetime(old["last_uplink"])
    unregister()
    replacement = MockConnection([DESCRIPTOR], stack_type="example")
    subscribe = replacement.async_subscribe

    async def delayed_subscribe(
        *,
        brands: frozenset[tuple[str, int | str]] | None,
        listener: Callable[[DeviceEvent], None],
    ) -> Unsubscribe:
        unsubscribe = await subscribe(brands=brands, listener=listener)
        await asyncio.sleep(0)
        replacement.emit(
            UplinkEvent(
                descriptor=DESCRIPTOR,
                received_at=timestamp + timedelta(seconds=offset),
                data=b"live",
                receptions=(GatewayReception("live"),),
            )
        )
        return unsubscribe

    with patch.object(replacement, "async_subscribe", side_effect=delayed_subscribe):
        unsubscribe = await async_register_connection(
            hass, hass.config_entries.async_get_entry("network"), connection=replacement
        )
    result = _snapshot(hass)["devices"][0]
    assert result["receptions"][0]["gateway_id"] == (
        "gateway" if offset < 0 else "live"
    )
    assert result["last_join"] == old["last_join"]
    assert result["last_status"] == old["last_status"]
    unsubscribe()


@pytest.mark.parametrize(
    ("offset", "expected_gateway"), [(-1, "live"), (0, "live"), (1, "stored")]
)
async def test_live_during_load(
    hass: HomeAssistant,
    connection_entry: MockConfigEntry,
    offset: int,
    expected_gateway: str,
) -> None:
    """Deliver real callbacks before storage returns; merge into the published view."""
    release = asyncio.Event()
    now = dt_util.utcnow()
    removed = replace(DESCRIPTOR, dev_eui="0000000000000001")
    backend = MockConnection([DESCRIPTOR, removed], stack_type="example")
    stored = {
        "received_at": (now + timedelta(seconds=offset)).isoformat(),
        "receptions": [{"gateway_id": "stored"}],
    }
    join = {"received_at": now.isoformat()}

    async def load() -> dict[str, Any]:
        await release.wait()
        return {
            "network": {
                DESCRIPTOR.dev_eui: {"uplink": stored, "join": join},
                removed.dev_eui: {"join": join},
            }
        }

    with patch(
        "homeassistant.components.lorawan.metadata.Store", autospec=True
    ) as store:
        store.return_value.async_load.side_effect = load
        assert await async_setup_component(hass, DOMAIN, {})
        registration = hass.async_create_task(
            async_register_connection(hass, connection_entry, connection=backend)
        )
        backend.emit(
            UplinkEvent(
                descriptor=DESCRIPTOR,
                received_at=now,
                data=b"live",
                receptions=(GatewayReception("live"),),
            )
        )
        backend.emit(RemovedEvent(descriptor=removed))
        backend.emit(AddedEvent(descriptor=removed))
        release.set()
        await registration

    first, second = _snapshot(hass)["devices"]
    assert first["receptions"][0]["gateway_id"] == expected_gateway
    assert first["last_join"] == now.isoformat()
    assert second["last_join"] is None


@pytest.mark.parametrize(
    "raw", [None, [], "bad", {"network": []}, {"network": {"invalid": {}}}]
)
async def test_invalid_store(
    hass: HomeAssistant,
    connection_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
    registered_backend: RegisterBackend,
    raw: object,
) -> None:
    """Missing and malformed data do not block live backends without history."""
    hass_storage[STORAGE_KEY] = {
        "version": 1,
        "minor_version": 1,
        "key": STORAGE_KEY,
        "data": raw,
    }
    backend, _ = await registered_backend("network", [DESCRIPTOR])
    assert _snapshot(hass)["devices"][0]["last_status"] is None
    _observe(backend)
    assert _snapshot(hass)["devices"][0]["battery_level"] == 42


@pytest.mark.parametrize(
    "raw",
    [
        {},
        {"received_at": "bad"},
        {"received_at": "2026-01-01T00:00:00"},
        {"received_at": "2026-01-01T00:00:00Z", "battery_level": True},
        {"received_at": "2026-01-01T00:00:00Z", "margin": "3"},
    ],
)
def test_invalid_observation(raw: object) -> None:
    """Never create a status time or unknown values from invalid storage."""
    assert restore_observation("status", raw) is None


async def test_cleanup_and_isolation(
    hass: HomeAssistant, registered_backend: RegisterBackend
) -> None:
    """Disconnect retains metadata; inventory and permanent removal prune it."""
    backend, unregister = await registered_backend("network", [DESCRIPTOR])
    other_descriptor = replace(DESCRIPTOR, network_id="other")
    other, other_unregister = await registered_backend("other", [other_descriptor])
    _observe(backend)
    other.emit(
        StatusEvent(
            descriptor=other_descriptor,
            received_at=dt_util.utcnow(),
            external_power_source=True,
        )
    )
    metadata = hass.data[DATA_REGISTRY].metadata
    assert (
        metadata.data["network"][DESCRIPTOR.dev_eui]["status"]["external_power_source"]
        is False
    )
    assert (
        metadata.data["other"][DESCRIPTOR.dev_eui]["status"]["external_power_source"]
        is True
    )
    backend.disconnect()
    assert "network" in metadata.data
    unregister()
    _, unsubscribe = await registered_backend("network", [])
    assert metadata.data["network"] == {}
    other.emit(RemovedEvent(descriptor=other_descriptor))
    assert metadata.data["other"] == {}
    other.emit(AddedEvent(descriptor=other_descriptor))
    other.emit(StatusEvent(descriptor=other_descriptor, received_at=dt_util.utcnow()))
    other_unregister()
    assert await hass.config_entries.async_remove("other")
    await hass.async_block_till_done()
    assert "other" not in metadata.data
    unsubscribe()


async def test_newer_store(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    registered_backend: RegisterBackend,
) -> None:
    """Keep live operation usable without overwriting a future storage version."""
    envelope = {"version": 2, "key": STORAGE_KEY, "data": {"future": {}}}
    hass_storage[STORAGE_KEY] = envelope
    backend, _ = await registered_backend("network", [DESCRIPTOR])
    _observe(backend)
    assert _snapshot(hass)["devices"][0]["battery_level"] == 42
    await hass.async_stop()
    assert hass_storage[STORAGE_KEY] == envelope


async def test_provider_reload(
    hass: HomeAssistant,
    connection_entry: MockConfigEntry,
    mock_connection: MockConnection,
    hass_storage: dict[str, Any],
) -> None:
    """Restore the overview on reload, but deliver only live payloads to the decoder."""
    vendor = MockConfigEntry(domain="test_vendor")
    vendor.add_to_hass(hass)
    mock_connection.emit(AddedEvent(descriptor=DESCRIPTOR))
    assert await hass.config_entries.async_setup(connection_entry.entry_id)
    assert await hass.config_entries.async_setup(vendor.entry_id)
    _observe(mock_connection)
    before = _snapshot(hass)
    with patch.object(ExampleDevice, "handle_event") as decode:
        assert await hass.config_entries.async_reload(connection_entry.entry_id)
        await hass.async_block_till_done()
        assert _snapshot(hass) == before
        decode.assert_called_once()
        assert isinstance(decode.call_args.args[0], AddedEvent)
        live = UplinkEvent(
            descriptor=DESCRIPTOR, received_at=dt_util.utcnow(), data=b"new"
        )
        mock_connection.emit(live)
        decode.assert_called_with(live)
    await hass.config_entries.async_remove(connection_entry.entry_id)
    await hass.async_stop()
    assert hass_storage[STORAGE_KEY]["data"] == {}


@pytest.mark.parametrize(
    "invalid",
    [
        {"received_at": "2026-02-30T00:00:00Z"},
        {"received_at": "2026-01-01T00:00:00Z", "battery_level": 10**400},
    ],
)
async def test_invalid_sibling(
    hass: HomeAssistant,
    connection_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
    registered_backend: RegisterBackend,
    invalid: dict[str, Any],
) -> None:
    """Impossible dates and overflowing numbers do not discard valid siblings."""
    timestamp = "2026-01-01T00:00:00+00:00"
    hass_storage[STORAGE_KEY] = {
        "version": 1,
        "minor_version": 1,
        "key": STORAGE_KEY,
        "data": {
            "network": {
                DESCRIPTOR.dev_eui: {
                    "status": invalid,
                    "join": {"received_at": timestamp},
                }
            }
        },
    }
    backend, _ = await registered_backend("network", [DESCRIPTOR])
    result = _snapshot(hass)["devices"][0]
    assert result["last_join"] == timestamp
    assert result["last_status"] is None
    _observe(backend)
    assert _snapshot(hass)["devices"][0]["battery_level"] == 42


async def test_multiple_devices(
    hass: HomeAssistant, registered_backend: RegisterBackend
) -> None:
    """Restored observations remain independent for each inventory device."""
    second = replace(DESCRIPTOR, dev_eui="0000000000000001")
    backend, unregister = await registered_backend("network", [DESCRIPTOR, second])
    _observe(backend)
    backend.emit(
        StatusEvent(
            descriptor=second, received_at=dt_util.utcnow(), external_power_source=True
        )
    )
    unregister()
    _, unsubscribe = await registered_backend("network", [DESCRIPTOR, second])
    devices = {item["dev_eui"]: item for item in _snapshot(hass)["devices"]}
    assert devices[DESCRIPTOR.dev_eui]["battery_level"] == 42
    assert devices[second.dev_eui]["external_power_source"] is True
    assert devices[second.dev_eui]["last_uplink"] is None
    unsubscribe()


async def test_batch_and_shutdown(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    registered_backend: RegisterBackend,
) -> None:
    """High traffic shares a deadline and standard final-write saves the latest."""
    backend, _ = await registered_backend("network", [DESCRIPTOR])
    metadata = hass.data[DATA_REGISTRY].metadata
    with patch.object(
        metadata._store, "async_delay_save", wraps=metadata._store.async_delay_save
    ) as delayed:
        _observe(backend)
        _observe(backend)
        assert delayed.call_count == 1
    await hass.async_stop()
    saved = hass_storage[STORAGE_KEY]["data"]["network"][DESCRIPTOR.dev_eui]
    assert saved["status"]["battery_level"] == 42
    assert saved["uplink"]["receptions"][0]["gateway_id"] == "gateway"
