"""Test Dynalite __init__."""

from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import MagicMock, call, patch

from probatio import MultipleInvalid
import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.dynalite import const as dynalite
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.script import Script
from homeassistant.setup import async_setup_component


async def test_service_request_area_preset(hass: HomeAssistant) -> None:
    """Test requesting and area preset via service call."""
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN,
        data={CONF_HOST: "1.2.3.4"},
    )
    entry2 = MockConfigEntry(
        domain=dynalite.DOMAIN,
        data={CONF_HOST: "5.6.7.8"},
    )
    entry.add_to_hass(hass)
    entry2.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ),
        patch(
            "dynalite_devices_lib.dynalite.Dynalite.request_area_preset",
            return_value=True,
        ) as mock_req_area_pres,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await hass.services.async_call(
            dynalite.DOMAIN,
            "request_area_preset",
            {"host": "1.2.3.4", "area": 2},
        )
        await hass.async_block_till_done()
        mock_req_area_pres.assert_called_once_with(2, 1)
        mock_req_area_pres.reset_mock()
        await hass.services.async_call(
            dynalite.DOMAIN,
            "request_area_preset",
            {"area": 3},
        )
        await hass.async_block_till_done()
        assert mock_req_area_pres.mock_calls == [call(3, 1), call(3, 1)]
        mock_req_area_pres.reset_mock()
        await hass.services.async_call(
            dynalite.DOMAIN,
            "request_area_preset",
            {"host": "5.6.7.8", "area": 4},
        )
        await hass.async_block_till_done()
        mock_req_area_pres.assert_called_once_with(4, 1)
        mock_req_area_pres.reset_mock()
        await hass.services.async_call(
            dynalite.DOMAIN,
            "request_area_preset",
            {"host": "1.2.3.4", "area": 6, "channel": 9},
        )
        await hass.async_block_till_done()
        mock_req_area_pres.assert_called_once_with(6, 9)
        mock_req_area_pres.reset_mock()
        await hass.services.async_call(
            dynalite.DOMAIN,
            "request_area_preset",
            {"host": "1.2.3.4", "area": 7},
        )
        await hass.async_block_till_done()
        mock_req_area_pres.assert_called_once_with(7, 1)


async def test_service_request_channel_level(hass: HomeAssistant) -> None:
    """Test requesting the level of a channel via service call."""
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN,
        data={CONF_HOST: "1.2.3.4"},
    )
    entry2 = MockConfigEntry(
        domain=dynalite.DOMAIN,
        data={CONF_HOST: "5.6.7.8"},
    )
    entry.add_to_hass(hass)
    entry2.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ),
        patch(
            "dynalite_devices_lib.dynalite.Dynalite.request_channel_level",
            return_value=True,
        ) as mock_req_chan_lvl,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert len(hass.config_entries.async_entries(dynalite.DOMAIN)) == 2
        await hass.services.async_call(
            dynalite.DOMAIN,
            "request_channel_level",
            {"host": "1.2.3.4", "area": 2, "channel": 3},
        )
        await hass.async_block_till_done()
        mock_req_chan_lvl.assert_called_once_with(2, 3)
        mock_req_chan_lvl.reset_mock()
        with pytest.raises(MultipleInvalid):
            await hass.services.async_call(
                dynalite.DOMAIN,
                "request_channel_level",
                {"area": 3},
            )
        await hass.async_block_till_done()
        mock_req_chan_lvl.assert_not_called()
        await hass.services.async_call(
            dynalite.DOMAIN,
            "request_channel_level",
            {"area": 4, "channel": 5},
        )
        await hass.async_block_till_done()
        assert mock_req_chan_lvl.mock_calls == [call(4, 5), call(4, 5)]


@pytest.mark.parametrize(
    ("service", "service_data", "library_method"),
    [
        ("request_area_preset", {"area": 2}, "request_area_preset"),
        ("request_channel_level", {"area": 2, "channel": 3}, "request_channel_level"),
        ("send_packet", {"packet": [28, 1, 100, 0, 0, 0, 255]}, "write"),
    ],
)
async def test_service_without_gateway(
    hass: HomeAssistant,
    service: str,
    service_data: dict[str, Any],
    library_method: str,
) -> None:
    """Test that the actions fail if there is no loaded gateway to send to."""
    entry = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4"})
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ),
        patch(
            f"dynalite_devices_lib.dynalite.Dynalite.{library_method}"
        ) as mock_request,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        # A host that no gateway has
        with pytest.raises(ServiceValidationError) as exc_info:
            await hass.services.async_call(
                dynalite.DOMAIN,
                service,
                {"host": "6.5.4.3", **service_data},
                blocking=True,
            )
        assert exc_info.value.translation_key == "gateway_not_found"
        assert exc_info.value.translation_placeholders == {"host": "6.5.4.3"}

        assert await hass.config_entries.async_unload(entry.entry_id)

        # The host of a gateway that is not loaded
        with pytest.raises(ServiceValidationError) as exc_info:
            await hass.services.async_call(
                dynalite.DOMAIN,
                service,
                {"host": "1.2.3.4", **service_data},
                blocking=True,
            )
        assert exc_info.value.translation_key == "gateway_not_found"

        # All gateways, but none is loaded
        with pytest.raises(ServiceValidationError) as exc_info:
            await hass.services.async_call(
                dynalite.DOMAIN, service, service_data, blocking=True
            )
        assert exc_info.value.translation_key == "no_gateway_loaded"
    mock_request.assert_not_called()


@pytest.fixture
async def two_gateways(hass: HomeAssistant) -> AsyncGenerator[MagicMock]:
    """Set up two gateways and mock the library's packet write."""
    entry = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4"})
    entry.add_to_hass(hass)
    MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "5.6.7.8"}).add_to_hass(
        hass
    )
    with (
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ),
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.write_packet"
        ) as mock_write,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        yield mock_write


@pytest.mark.parametrize(
    ("data", "sent", "writes"),
    [
        # 7 bytes: the checksum is added
        (
            {"host": "1.2.3.4", "packet": [28, 1, 100, 0, 0, 0, 255]},
            [28, 1, 100, 0, 0, 0, 255, 128],
            1,
        ),
        # 8 bytes with a valid checksum, to all gateways
        (
            {"packet": [28, 1, 100, 0, 0, 0, 255, 128]},
            [28, 1, 100, 0, 0, 0, 255, 128],
            2,
        ),
        # Device (0x5C) packet
        (
            {"host": "5.6.7.8", "packet": [92, 1, 2, 3, 4, 5, 6]},
            [92, 1, 2, 3, 4, 5, 6, 143],
            1,
        ),
    ],
)
async def test_service_send_packet(
    hass: HomeAssistant,
    two_gateways: MagicMock,
    data: dict[str, Any],
    sent: list[int],
    writes: int,
) -> None:
    """Test sending a raw packet via action call."""
    await hass.services.async_call(dynalite.DOMAIN, "send_packet", data, blocking=True)
    assert two_gateways.call_count == writes
    for write_call in two_gateways.call_args_list:
        assert write_call.args[0].raw_msg == sent


@pytest.mark.parametrize(
    ("packet", "translation_key", "placeholders"),
    [
        ([108, 1, 100, 0, 0, 0, 255], "invalid_packet_sync", {"sync": "108"}),
        (
            [28, 1, 100, 0, 0, 0, 255, 127],
            "invalid_packet_checksum",
            {"checksum": "127", "expected": "128"},
        ),
    ],
)
async def test_service_send_packet_invalid(
    hass: HomeAssistant,
    two_gateways: MagicMock,
    packet: list[int],
    translation_key: str,
    placeholders: dict[str, str],
) -> None:
    """Test that a packet with a wrong sync byte or checksum is rejected."""
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            dynalite.DOMAIN, "send_packet", {"packet": packet}, blocking=True
        )
    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == placeholders
    two_gateways.assert_not_called()


@pytest.mark.parametrize(
    "packet",
    [
        [28, 1, 100, 0, 0, 0],
        [28, 1, 100, 0, 0, 0, 255, 128, 0],
        [28, 1, 256, 0, 0, 0, 255],
        [28, 1, -1, 0, 0, 0, 255],
        ["1c", 1, 100, 0, 0, 0, 255],
        ["28", 1, 100, 0, 0, 0, 255],
        [28, 1, 100, 0.5, 0, 0, 255],
        [28, 1, 100, -0.5, 0, 0, 255],
        [28, 1, 100, 1.0, 0, 0, 255],
        [28, 1, 100, True, 0, 0, 255],
        "28, 1, 100, 0, 0, 0, 255",
    ],
)
async def test_service_send_packet_schema(
    hass: HomeAssistant, two_gateways: MagicMock, packet: Any
) -> None:
    """Test that a packet that is not a list of 7 or 8 bytes is rejected."""
    with pytest.raises(MultipleInvalid):
        await hass.services.async_call(
            dynalite.DOMAIN, "send_packet", {"packet": packet}, blocking=True
        )
    two_gateways.assert_not_called()


async def test_service_send_packet_template(
    hass: HomeAssistant, two_gateways: MagicMock
) -> None:
    """Test that a byte from a template, rendered to an int, is accepted."""
    sequence = cv.SCRIPT_SCHEMA(
        {
            "action": "dynalite.send_packet",
            "data": {
                "host": "1.2.3.4",
                "packet": [0x1C, 10, 0x0D, 0x48, "{{ 20 + 2 }}", 0, 0xFF],
            },
        }
    )
    await Script(hass, sequence, "test", dynalite.DOMAIN).async_run(context=Context())
    two_gateways.assert_called_once()
    assert two_gateways.call_args.args[0].raw_msg == [28, 10, 13, 72, 22, 0, 255, 112]


async def test_service_send_packet_requires_admin(
    hass: HomeAssistant, two_gateways: MagicMock, hass_read_only_user: MockUser
) -> None:
    """Test that only an admin can send a raw packet."""
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            dynalite.DOMAIN,
            "send_packet",
            {"packet": [28, 1, 100, 0, 0, 0, 255]},
            context=Context(user_id=hass_read_only_user.id),
            blocking=True,
        )
    two_gateways.assert_not_called()


async def test_unload_entry(hass: HomeAssistant) -> None:
    """Test being able to unload an entry."""
    host = "1.2.3.4"
    entry = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: host})
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert len(hass.config_entries.async_entries(dynalite.DOMAIN)) == 1
    with patch.object(
        hass.config_entries, "async_forward_entry_unload", return_value=True
    ) as mock_unload:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert mock_unload.call_count == len(dynalite.PLATFORMS)
        expected_calls = [call(entry, platform) for platform in dynalite.PLATFORMS]
        for cur_call in mock_unload.mock_calls:
            assert cur_call in expected_calls


async def test_unload_entry_resets_bridge(hass: HomeAssistant) -> None:
    """Test that unloading an entry closes the gateway connection."""
    entry = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4"})
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ),
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_reset"
        ) as mock_reset,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        mock_reset.assert_not_called()
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    mock_reset.assert_awaited_once()


@pytest.mark.parametrize(
    "area_config",
    [
        pytest.param({"181": {"channel": {"1": {}}}}, id="plain_keys"),
        pytest.param({"0181": {"channel": {"01": {}}}}, id="zero_padded_keys"),
    ],
)
@pytest.mark.parametrize(
    ("unique_id", "removable"),
    [
        pytest.param("dynalite_area_181_channel_1", False, id="configured_channel"),
        pytest.param("dynalite_area_181_channel_2", True, id="unconfigured_channel"),
        pytest.param("dynalite_area_182_channel_1", True, id="unconfigured_area"),
        pytest.param("dynalite_area_181_preset_1", False, id="configured_preset"),
        pytest.param("dynalite_area_182_preset_1", True, id="unconfigured_preset"),
        pytest.param("dynalite_area_181_room_switch", False, id="room_switch"),
        pytest.param("dynalite_area_182_time_cover", True, id="time_cover"),
        pytest.param("unknown_device", False, id="unknown_unique_id"),
    ],
)
async def test_remove_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
    area_config: dict[str, Any],
    unique_id: str,
    removable: bool,
) -> None:
    """Test that only devices no longer in the config can be removed."""
    assert await async_setup_component(hass, "config", {})
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4", "area": area_config}
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.supports_remove_device

    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(dynalite.DOMAIN, unique_id)},
    )

    ws_client = await hass_ws_client(hass)
    response = await ws_client.remove_device(device.id)
    assert response["success"] is removable
    assert (device_registry.async_get(device.id) is None) is removable


async def test_remove_device_after_config_change(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test removing devices dropped from the config and adding one back."""
    assert await async_setup_component(hass, "config", {})
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN,
        data={
            CONF_HOST: "1.2.3.4",
            "area": {
                "4": {"channel": {"1": {}, "3": {}}},
                "182": {"channel": {"1": {}}},
            },
        },
    )
    entry.add_to_hass(hass)

    def get_device(unique_id: str) -> dr.DeviceEntry:
        device = device_registry.async_get_device_by_identifier(
            (dynalite.DOMAIN, unique_id), entry.entry_id
        )
        assert device
        return device

    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        bridge = entry.runtime_data

        old_area = get_device("dynalite_area_182_channel_1")
        old_channel = get_device("dynalite_area_4_channel_1")

        hass.config_entries.async_update_entry(
            entry,
            data={
                CONF_HOST: "1.2.3.4",
                "area": {"4": {"channel": {"3": {}}}, "181": {"channel": {"1": {}}}},
            },
        )
        await hass.async_block_till_done()
        # Without a prior removal, a save reconfigures the bridge in place
        assert entry.state is ConfigEntryState.LOADED
        assert entry.runtime_data is bridge
        new_area = get_device("dynalite_area_181_channel_1")
        kept_channel = get_device("dynalite_area_4_channel_3")

        ws_client = await hass_ws_client(hass)
        for device in (new_area, kept_channel):
            response = await ws_client.remove_device(device.id)
            assert not response["success"]
            assert device_registry.async_get(device.id)

        for device in (old_area, old_channel):
            response = await ws_client.remove_device(device.id)
            assert response["success"]
            assert device_registry.async_get(device.id) is None
        assert not entity_registry.async_get_entity_id(
            Platform.LIGHT, dynalite.DOMAIN, "dynalite_area_182_channel_1"
        )

        hass.config_entries.async_update_entry(entry, title="Renamed")
        await hass.async_block_till_done()
        # A rename without a config change keeps the reload pending
        assert entry.runtime_data is bridge
        assert bridge.config_at_device_removal is not None

        hass.config_entries.async_update_entry(
            entry,
            data={
                CONF_HOST: "1.2.3.4",
                "area": {
                    "4": {"channel": {"3": {}}},
                    "181": {"channel": {"1": {}}},
                    "182": {"channel": {"1": {}}},
                },
            },
        )
        await hass.async_block_till_done()
        # The first save after a removal reloads the entry to recreate the device
        assert entry.state is ConfigEntryState.LOADED
        assert entry.runtime_data is not bridge
        get_device("dynalite_area_182_channel_1")
        assert entity_registry.async_get_entity_id(
            Platform.LIGHT, dynalite.DOMAIN, "dynalite_area_182_channel_1"
        )

        bridge = entry.runtime_data
        hass.config_entries.async_update_entry(
            entry,
            data={
                CONF_HOST: "1.2.3.4",
                "area": {
                    "4": {"channel": {"3": {}}},
                    "181": {"channel": {"1": {}}},
                },
            },
        )
        await hass.async_block_till_done()
        # Later saves reconfigure in place again
        assert entry.state is ConfigEntryState.LOADED
        assert entry.runtime_data is bridge


@pytest.mark.parametrize(
    "area_config",
    [
        pytest.param(
            {"181": {"channel": {"1": {}}}, "0181": {"channel": {"2": {}}}},
            id="channel_in_first_alias",
        ),
        pytest.param(
            {"0181": {"channel": {"2": {}}}, "181": {"channel": {"1": {}}}},
            id="channel_in_last_alias",
        ),
    ],
)
async def test_remove_device_area_aliases(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
    area_config: dict[str, Any],
) -> None:
    """Test that channels of every alias of an area count as configured."""
    assert await async_setup_component(hass, "config", {})
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4", "area": area_config}
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    ws_client = await hass_ws_client(hass)
    for channel in (1, 2):
        device = device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(dynalite.DOMAIN, f"dynalite_area_181_channel_{channel}")},
        )
        response = await ws_client.remove_device(device.id)
        assert not response["success"]
        assert device_registry.async_get(device.id)


async def test_remove_device_entry_not_loaded(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test that removing a device is refused while the entry is not loaded."""
    assert await async_setup_component(hass, "config", {})
    entry = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4"})
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(dynalite.DOMAIN, "dynalite_area_182_channel_1")},
    )
    ws_client = await hass_ws_client(hass)
    response = await ws_client.remove_device(device.id)
    assert not response["success"]
    assert device_registry.async_get(device.id)
