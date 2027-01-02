"""Tests for the ONVIF integration __init__ module."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from onvif.exceptions import ONVIFTimeoutError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.onvif.const import CONF_SNAPSHOT_AUTH, DOMAIN
from homeassistant.components.onvif.device import get_mac_address
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import (
    HOST,
    MAC,
    NAME,
    PASSWORD,
    PORT,
    USERNAME,
    setup_mock_device,
    setup_mock_onvif_camera,
)


async def test_migrate_camera_entities_unique_ids(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test that camera entities unique ids get migrated properly."""
    config_entry = MockConfigEntry(domain=DOMAIN, unique_id=MAC)
    config_entry.add_to_hass(hass)

    entity_with_only_mac = entity_registry.async_get_or_create(
        domain="camera",
        platform="onvif",
        unique_id=MAC,
        config_entry=config_entry,
    )
    entity_with_index = entity_registry.async_get_or_create(
        domain="camera",
        platform="onvif",
        unique_id=f"{MAC}_1",
        config_entry=config_entry,
    )
    # This one should not be migrated (different domain)
    entity_sensor = entity_registry.async_get_or_create(
        domain="sensor",
        platform="onvif",
        unique_id=MAC,
        config_entry=config_entry,
    )
    # This one should not be migrated (already migrated)
    entity_migrated = entity_registry.async_get_or_create(
        domain="camera",
        platform="onvif",
        unique_id=f"{MAC}#profile_token_2",
        config_entry=config_entry,
    )
    # Unparsable index
    entity_unparsable_index = entity_registry.async_get_or_create(
        domain="camera",
        platform="onvif",
        unique_id=f"{MAC}_a",
        config_entry=config_entry,
    )
    # Unexisting index
    entity_unexisting_index = entity_registry.async_get_or_create(
        domain="camera",
        platform="onvif",
        unique_id=f"{MAC}_9",
        config_entry=config_entry,
    )

    with patch("homeassistant.components.onvif.ONVIFDevice") as mock_device:
        setup_mock_device(
            mock_device,
            capabilities=None,
            profiles=[
                MagicMock(token="profile_token_0"),
                MagicMock(token="profile_token_1"),
                MagicMock(token="profile_token_2"),
            ],
        )
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    entity_with_only_mac = entity_registry.async_get(entity_with_only_mac.entity_id)
    entity_with_index = entity_registry.async_get(entity_with_index.entity_id)
    entity_sensor = entity_registry.async_get(entity_sensor.entity_id)
    entity_migrated = entity_registry.async_get(entity_migrated.entity_id)

    assert entity_with_only_mac is not None
    assert entity_with_only_mac.unique_id == f"{MAC}#profile_token_0"

    assert entity_with_index is not None
    assert entity_with_index.unique_id == f"{MAC}#profile_token_1"

    # Make sure the sensor entity is unchanged
    assert entity_sensor is not None
    assert entity_sensor.unique_id == MAC

    # Make sure the already migrated entity is unchanged
    assert entity_migrated is not None
    assert entity_migrated.unique_id == f"{MAC}#profile_token_2"

    # Make sure the unparsable index entity is unchanged
    assert entity_unparsable_index is not None
    assert entity_unparsable_index.unique_id == f"{MAC}_a"

    # Make sure the unexisting index entity is unchanged
    assert entity_unexisting_index is not None
    assert entity_unexisting_index.unique_id == f"{MAC}_9"


async def test_setup_entry(hass: HomeAssistant) -> None:
    """Test setting up the config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        unique_id=MAC,
        data={
            CONF_NAME: NAME,
            CONF_HOST: HOST,
            CONF_PORT: PORT,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
        },
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.onvif.device.ONVIFCamera"
    ) as mock_onvif_camera_cls:
        setup_mock_onvif_camera(mock_onvif_camera_cls, with_full_setup=True)

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    mock_onvif_camera_cls.assert_called_once()
    host, port, username, password = mock_onvif_camera_cls.call_args.args[:4]
    assert (host, port, username, password) == (HOST, PORT, USERNAME, PASSWORD)


async def test_setup_entry_snapshot_probe_timeout(hass: HomeAssistant) -> None:
    """Test a snapshot probe that times out does not hold up setup."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        unique_id=MAC,
        data={
            CONF_NAME: NAME,
            CONF_HOST: HOST,
            CONF_PORT: PORT,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
        },
    )
    entry.add_to_hass(hass)

    with patch("homeassistant.components.onvif.device.ONVIFCamera") as mock_camera_cls:
        setup_mock_onvif_camera(mock_camera_cls, with_full_setup=True)
        media_service = mock_camera_cls.create_media_service.return_value
        media_service.GetServiceCapabilities.return_value = SimpleNamespace(
            SnapshotUri=True
        )
        mock_camera_cls.get_snapshot.side_effect = ONVIFTimeoutError("Timed out")

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    # both auth methods are probed, each with the tighter setup timeout
    assert [
        call.kwargs["timeout"] for call in mock_camera_cls.get_snapshot.call_args_list
    ] == [10, 10]
    # nothing learned about the snapshot auth, so setup will probe again next time
    assert CONF_SNAPSHOT_AUTH not in entry.data


@pytest.mark.parametrize(
    ("interfaces", "preferred_macs", "expected_mac"),
    [
        (
            [
                (True, "7C:AA:DE:01:02:03"),
                (True, "C6:E8:35:04:05:06"),
            ],
            (),
            "C6:E8:35:04:05:06",
        ),
        (
            [
                (True, "7C:AA:DE:01:02:03"),
                (True, "C6:E8:35:04:05:06"),
            ],
            ("7c:aa:de:01:02:03",),
            "7C:AA:DE:01:02:03",
        ),
        (
            [
                (False, "7C:AA:DE:01:02:03"),
                (True, "C6:E8:35:04:05:06"),
            ],
            ("7C:AA:DE:01:02:03",),
            "C6:E8:35:04:05:06",
        ),
        (
            [
                (True, "7C:AA:DE:01:02:03"),
                (True, "C6:E8:35:04:05:06"),
            ],
            ("SERIAL123",),
            "C6:E8:35:04:05:06",
        ),
        (
            [
                (True, "C6:E8:35:04:05:06"),
                (True, "7C:AA:DE:01:02:03"),
            ],
            ("7C:AA:DE:01:02:03", "C6:E8:35:04:05:06"),
            "7C:AA:DE:01:02:03",
        ),
    ],
)
def test_get_mac_address_prefers_existing_enabled_mac(
    interfaces: list[tuple[bool, str]],
    preferred_macs: tuple[str, ...],
    expected_mac: str,
) -> None:
    """Test get_mac_address preserves a matching enabled MAC regardless of order."""
    network_interfaces = [
        SimpleNamespace(Enabled=enabled, Info=SimpleNamespace(HwAddress=mac))
        for enabled, mac in interfaces
    ]
    assert get_mac_address(network_interfaces, preferred_macs) == expected_mac


async def test_setup_entry_preserves_mac_when_interface_order_changes(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test setup keeps the registered device MAC when enabled interfaces reorder."""
    other_mac = "c6:e8:35:04:05:06"
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        unique_id=MAC,
        data={
            CONF_NAME: NAME,
            CONF_HOST: HOST,
            CONF_PORT: PORT,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
        },
    )
    entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC)},
        identifiers={(DOMAIN, MAC)},
    )

    iface_existing = SimpleNamespace(Enabled=True, Info=SimpleNamespace(HwAddress=MAC))
    iface_other = SimpleNamespace(
        Enabled=True, Info=SimpleNamespace(HwAddress=other_mac)
    )

    with patch(
        "homeassistant.components.onvif.device.ONVIFCamera"
    ) as mock_onvif_camera_cls:
        setup_mock_onvif_camera(mock_onvif_camera_cls, with_full_setup=True)
        devicemgmt = mock_onvif_camera_cls.create_devicemgmt_service.return_value
        devicemgmt.GetNetworkInterfaces = AsyncMock(
            return_value=[iface_existing, iface_other]
        )

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.info.mac == MAC
    devices = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    assert len(devices) == 1
    assert (DOMAIN, MAC) in devices[0].identifiers


@pytest.mark.parametrize(
    "interface_macs",
    [
        ("7c:aa:de:01:02:03", MAC),
        (MAC, "7c:aa:de:01:02:03"),
    ],
)
async def test_setup_entry_prefers_registered_mac_over_unique_id(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    interface_macs: tuple[str, str],
) -> None:
    """Test setup prefers the registered device MAC when unique_id differs."""
    first_mac = "7c:aa:de:01:02:03"
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        unique_id=first_mac,
        data={
            CONF_NAME: NAME,
            CONF_HOST: HOST,
            CONF_PORT: PORT,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
        },
    )
    entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC)},
        identifiers={(DOMAIN, MAC)},
    )

    interfaces = [
        SimpleNamespace(Enabled=True, Info=SimpleNamespace(HwAddress=mac))
        for mac in interface_macs
    ]

    with patch(
        "homeassistant.components.onvif.device.ONVIFCamera"
    ) as mock_onvif_camera_cls:
        setup_mock_onvif_camera(mock_onvif_camera_cls, with_full_setup=True)
        devicemgmt = mock_onvif_camera_cls.create_devicemgmt_service.return_value
        devicemgmt.GetNetworkInterfaces = AsyncMock(return_value=interfaces)

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.info.mac == MAC
    devices = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    assert len(devices) == 1
    assert (DOMAIN, MAC) in devices[0].identifiers


@pytest.mark.parametrize(
    "interface_macs",
    [
        (MAC, "c6:e8:35:04:05:06"),
        ("c6:e8:35:04:05:06", MAC),
    ],
)
async def test_setup_entry_prefers_oldest_device_when_both_exist(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    interface_macs: tuple[str, str],
) -> None:
    """Test setup stably picks the oldest registered device when several match."""
    newer_mac = "c6:e8:35:04:05:06"
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        unique_id=newer_mac,
        data={
            CONF_NAME: NAME,
            CONF_HOST: HOST,
            CONF_PORT: PORT,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
        },
    )
    entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC)},
        identifiers={(DOMAIN, MAC)},
    )
    freezer.tick(timedelta(seconds=10))
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, newer_mac)},
        identifiers={(DOMAIN, newer_mac)},
    )

    interfaces = [
        SimpleNamespace(Enabled=True, Info=SimpleNamespace(HwAddress=mac))
        for mac in interface_macs
    ]

    with patch(
        "homeassistant.components.onvif.device.ONVIFCamera"
    ) as mock_onvif_camera_cls:
        setup_mock_onvif_camera(mock_onvif_camera_cls, with_full_setup=True)
        devicemgmt = mock_onvif_camera_cls.create_devicemgmt_service.return_value
        devicemgmt.GetNetworkInterfaces = AsyncMock(return_value=interfaces)

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.info.mac == MAC
    devices = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    assert len(devices) == 2


@pytest.mark.parametrize(
    "interface_macs",
    [
        ("00:11:22:33:44:55", MAC),
        (MAC, "00:11:22:33:44:55"),
    ],
)
async def test_setup_entry_prefers_onvif_identifier_over_other_mac_connection(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    interface_macs: tuple[str, str],
) -> None:
    """Test setup prefers the ONVIF identifier over other MAC connections."""
    other_mac = "00:11:22:33:44:55"
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        unique_id="7caade010203",
        data={
            CONF_NAME: NAME,
            CONF_HOST: HOST,
            CONF_PORT: PORT,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
        },
    )
    entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={
            (dr.CONNECTION_NETWORK_MAC, other_mac),
            (dr.CONNECTION_NETWORK_MAC, MAC),
        },
        identifiers={(DOMAIN, MAC)},
    )

    interfaces = [
        SimpleNamespace(Enabled=True, Info=SimpleNamespace(HwAddress=mac))
        for mac in interface_macs
    ]

    with patch(
        "homeassistant.components.onvif.device.ONVIFCamera"
    ) as mock_onvif_camera_cls:
        setup_mock_onvif_camera(mock_onvif_camera_cls, with_full_setup=True)
        devicemgmt = mock_onvif_camera_cls.create_devicemgmt_service.return_value
        devicemgmt.GetNetworkInterfaces = AsyncMock(return_value=interfaces)

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.info.mac == MAC
    devices = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    assert len(devices) == 1
    assert (DOMAIN, MAC) in devices[0].identifiers


@pytest.mark.parametrize(
    "interface_macs",
    [
        (MAC, "c6:e8:35:04:05:06"),
        ("c6:e8:35:04:05:06", MAC),
    ],
)
async def test_setup_entry_prefers_device_with_entities_over_older_empty_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    interface_macs: tuple[str, str],
) -> None:
    """Test setup prefers a device with entities over an older empty device."""
    newer_mac = "c6:e8:35:04:05:06"
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        unique_id=MAC,
        data={
            CONF_NAME: NAME,
            CONF_HOST: HOST,
            CONF_PORT: PORT,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
        },
    )
    entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC)},
        identifiers={(DOMAIN, MAC)},
    )
    freezer.tick(timedelta(seconds=10))
    newer_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, newer_mac)},
        identifiers={(DOMAIN, newer_mac)},
    )
    entity_registry.async_get_or_create(
        domain="camera",
        platform=DOMAIN,
        unique_id=f"{newer_mac}_existing",
        config_entry=entry,
        device_id=newer_device.id,
    )

    interfaces = [
        SimpleNamespace(Enabled=True, Info=SimpleNamespace(HwAddress=mac))
        for mac in interface_macs
    ]

    with patch(
        "homeassistant.components.onvif.device.ONVIFCamera"
    ) as mock_onvif_camera_cls:
        setup_mock_onvif_camera(mock_onvif_camera_cls, with_full_setup=True)
        devicemgmt = mock_onvif_camera_cls.create_devicemgmt_service.return_value
        devicemgmt.GetNetworkInterfaces = AsyncMock(return_value=interfaces)

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.info.mac == newer_mac
    devices = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    assert len(devices) == 2


async def test_setup_entry_handles_three_part_other_domain_identifier(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test setup handles a device with an extra 3-part identifier."""
    other_mac = "c6:e8:35:04:05:06"
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        unique_id=MAC,
        data={
            CONF_NAME: NAME,
            CONF_HOST: HOST,
            CONF_PORT: PORT,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
        },
    )
    entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC)},
        identifiers={(DOMAIN, MAC), ("other", "hub_id", "device_id")},
    )

    interfaces = [
        SimpleNamespace(Enabled=True, Info=SimpleNamespace(HwAddress=MAC)),
        SimpleNamespace(Enabled=True, Info=SimpleNamespace(HwAddress=other_mac)),
    ]

    with patch(
        "homeassistant.components.onvif.device.ONVIFCamera"
    ) as mock_onvif_camera_cls:
        setup_mock_onvif_camera(mock_onvif_camera_cls, with_full_setup=True)
        devicemgmt = mock_onvif_camera_cls.create_devicemgmt_service.return_value
        devicemgmt.GetNetworkInterfaces = AsyncMock(return_value=interfaces)

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.info.mac == MAC
    devices = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    assert len(devices) == 1
    assert (DOMAIN, MAC) in devices[0].identifiers


async def test_setup_entry_prefers_onvif_identifier_over_other_device_connection(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test setup prefers any ONVIF identifier over a connection-only MAC."""
    disabled_mac = "c6:e8:35:04:05:06"
    conn_mac = "c6:e8:35:07:08:09"
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        unique_id=MAC,
        data={
            CONF_NAME: NAME,
            CONF_HOST: HOST,
            CONF_PORT: PORT,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
        },
    )
    entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC)},
        identifiers={(DOMAIN, MAC)},
    )
    freezer.tick(timedelta(seconds=10))
    newer_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={
            (dr.CONNECTION_NETWORK_MAC, disabled_mac),
            (dr.CONNECTION_NETWORK_MAC, conn_mac),
        },
        identifiers={(DOMAIN, disabled_mac)},
    )
    entity_registry.async_get_or_create(
        domain="camera",
        platform=DOMAIN,
        unique_id=f"{disabled_mac}_existing",
        config_entry=entry,
        device_id=newer_device.id,
    )

    interfaces = [
        SimpleNamespace(Enabled=True, Info=SimpleNamespace(HwAddress=conn_mac)),
        SimpleNamespace(Enabled=True, Info=SimpleNamespace(HwAddress=MAC)),
    ]

    with patch(
        "homeassistant.components.onvif.device.ONVIFCamera"
    ) as mock_onvif_camera_cls:
        setup_mock_onvif_camera(mock_onvif_camera_cls, with_full_setup=True)
        devicemgmt = mock_onvif_camera_cls.create_devicemgmt_service.return_value
        devicemgmt.GetNetworkInterfaces = AsyncMock(return_value=interfaces)

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.info.mac == MAC
