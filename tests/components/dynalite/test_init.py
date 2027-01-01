"""Test Dynalite __init__."""

from typing import Any
from unittest.mock import call, patch

from dynalite_devices_lib.const import (
    CONF_ACTION,
    CONF_ACTION_CMD,
    CONF_AREA as dyn_CONF_AREA,
    CONF_CHANNEL,
    CONF_TRGT_LEVEL,
    EVENT_CHANNEL,
)
from dynalite_devices_lib.event import DynetEvent
from probatio import MultipleInvalid
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.cover import CoverEntityFeature
from homeassistant.components.dynalite import const as dynalite
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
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
    ("service", "service_data"),
    [
        ("request_area_preset", {"area": 2}),
        ("request_channel_level", {"area": 2, "channel": 3}),
    ],
)
async def test_service_without_gateway(
    hass: HomeAssistant, service: str, service_data: dict[str, int]
) -> None:
    """Test that the actions fail if there is no loaded gateway to send to."""
    entry = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4"})
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ),
        patch(f"dynalite_devices_lib.dynalite.Dynalite.{service}") as mock_request,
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
        pytest.param({"0181": None}, id="zero_padded_keys_without_settings"),
    ],
)
async def test_remove_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
    area_config: dict[str, Any],
) -> None:
    """Test only areas no longer in the config and old devices can be removed."""
    assert await async_setup_component(hass, "config", {})
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN,
        version=2,
        data={CONF_HOST: "1.2.3.4", "area": area_config},
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.supports_remove_device

    network = device_registry.async_get_device_by_identifier(
        (dynalite.DOMAIN, "network"), entry.entry_id
    )
    assert network
    configured, unconfigured = (
        device_registry.async_get_or_create_child(
            config_entry_id=entry.entry_id,
            identifiers={(dynalite.DOMAIN, f"area_{area}")},
            parent_device_id=network.id,
        )
        for area in (181, 182)
    )
    leftover = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(dynalite.DOMAIN, "dynalite_area_181_channel_1")},
    )

    ws_client = await hass_ws_client(hass)
    for device, removable in (
        (network, False),
        (configured, False),
        (unconfigured, True),
        (leftover, True),
    ):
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

    def get_device(area: int) -> dr.ChildDeviceEntry:
        device = device_registry.async_get_child_device_by_identifier(
            (dynalite.DOMAIN, f"area_{area}"), entry.entry_id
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

        old_area = get_device(182)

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
        new_area = get_device(181)
        kept_area = get_device(4)

        ws_client = await hass_ws_client(hass)
        for device in (new_area, kept_area):
            response = await ws_client.remove_device(device.id)
            assert not response["success"]
            assert device_registry.async_get(device.id)

        response = await ws_client.remove_device(old_area.id)
        assert response["success"]
        assert device_registry.async_get(old_area.id) is None
        assert not entity_registry.async_get_entity_id(
            Platform.LIGHT, dynalite.DOMAIN, f"{entry.entry_id}_area_182_channel_1"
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
        get_device(182)
        assert entity_registry.async_get_entity_id(
            Platform.LIGHT, dynalite.DOMAIN, f"{entry.entry_id}_area_182_channel_1"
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
    ("before", "after", "removed", "added"),
    [
        pytest.param(
            {"template": "room"},
            {"channel": {"1": {}}},
            [(Platform.SWITCH, "room_switch")],
            [(Platform.LIGHT, "channel_1")],
            id="room_to_channel",
        ),
        pytest.param(
            {"template": "room"},
            {"template": "time_cover"},
            [(Platform.SWITCH, "room_switch")],
            [(Platform.COVER, "time_cover")],
            id="room_to_cover",
        ),
        pytest.param(
            {"channel": {"1": {}, "2": {}}},
            {"channel": {"2": {}}},
            [(Platform.LIGHT, "channel_1")],
            [],
            id="channel_removed",
        ),
        pytest.param(
            {"channel": {"1": {"type": "light"}}},
            {"channel": {"1": {"type": "switch"}}},
            [(Platform.LIGHT, "channel_1")],
            [(Platform.SWITCH, "channel_1")],
            id="channel_type_changed",
        ),
    ],
)
async def test_config_change_removes_entities(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    before: dict[str, Any],
    after: dict[str, Any],
    removed: list[tuple[Platform, str]],
    added: list[tuple[Platform, str]],
) -> None:
    """Test entities go when the config no longer has them, and can come back."""

    def config(area: dict[str, Any]) -> dict[str, Any]:
        return {
            CONF_HOST: "1.2.3.4",
            "area": {"4": {"name": "Hall", "nodefault": True, **area}},
        }

    def entity_id(platform: Platform, key: str) -> str | None:
        return entity_registry.async_get_entity_id(
            platform, dynalite.DOMAIN, f"{entry.entry_id}_area_4_{key}"
        )

    entry = MockConfigEntry(domain=dynalite.DOMAIN, data=config(before))
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    bridge = entry.runtime_data
    device = device_registry.async_get_child_device_by_identifier(
        (dynalite.DOMAIN, "area_4"), entry.entry_id
    )
    assert device
    old_entity_ids = {}
    for platform, key in removed:
        old_entity_id = entity_id(platform, key)
        assert old_entity_id
        assert hass.states.get(old_entity_id)
        entity_registry.async_update_entity(old_entity_id, name="Mine")
        old_entity_ids[platform, key] = old_entity_id
    for item in added:
        assert not entity_id(*item)

    hass.config_entries.async_update_entry(entry, data=config(after))
    await hass.async_block_till_done()
    assert entry.runtime_data is bridge
    for item, old_entity_id in old_entity_ids.items():
        assert not entity_id(*item)
        assert not hass.states.get(old_entity_id)
    for item in added:
        new_entity_id = entity_id(*item)
        assert new_entity_id
        assert hass.states.get(new_entity_id)
    # The area keeps its device
    assert device_registry.async_get(device.id)

    hass.config_entries.async_update_entry(entry, data=config(before))
    await hass.async_block_till_done()
    assert entry.runtime_data is bridge
    for item, old_entity_id in old_entity_ids.items():
        # With the entity ID and name it had
        assert entity_id(*item) == old_entity_id
        assert hass.states.get(old_entity_id)
        assert entity_registry.async_get(old_entity_id).name == "Mine"
    for item in added:
        assert not entity_id(*item)


@pytest.mark.parametrize(
    ("autodiscover", "kept"),
    [
        (False, {("light", "area_4_channel_1")}),
        # These may have been found on the bus
        (
            True,
            {
                ("light", "area_4_channel_1"),
                ("light", "area_4_channel_2"),
                ("switch", "area_9_preset_1"),
            },
        ),
    ],
)
async def test_config_change_while_not_loaded(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    autodiscover: bool,
    kept: set[tuple[str, str]],
) -> None:
    """Test entities go if the config changed when the gateway was unreachable."""
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN,
        version=2,
        data={
            CONF_HOST: "1.2.3.4",
            "autodiscover": autodiscover,
            "area": {
                "4": {"nodefault": True, "channel": {"1": {}}},
                "5": {"template": "room", "nodefault": True},
            },
        },
    )
    entry.add_to_hass(hass)
    for platform, key in (
        ("light", "area_4_channel_1"),
        ("light", "area_4_channel_2"),
        # The channel was a switch before
        ("switch", "area_4_channel_1"),
        # The area had a template before
        ("switch", "area_4_room_switch"),
        # The area has a template now
        ("switch", "area_5_preset_2"),
        ("switch", "area_9_preset_1"),
    ):
        entity_registry.async_get_or_create(
            platform, dynalite.DOMAIN, f"{entry.entry_id}_{key}", config_entry=entry
        )
    before = {entity.id for entity in entity_registry.entities.values()}

    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=False,
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert {entity.id for entity in entity_registry.entities.values()} == before

    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert {
        (entity.domain, entity.unique_id.removeprefix(f"{entry.entry_id}_"))
        for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    } == kept | {("switch", "area_5_room_switch")}


async def test_config_change_replaces_cover(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test a cover that gets a tilt time is replaced, and stays the same entity."""

    def config(tilt: float) -> dict[str, Any]:
        return {
            CONF_HOST: "1.2.3.4",
            "area": {"4": {"name": "Blind", "template": "time_cover", "tilt": tilt}},
        }

    entry = MockConfigEntry(domain=dynalite.DOMAIN, data=config(0))
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        unique_id = f"{entry.entry_id}_area_4_time_cover"
        entity_id = entity_registry.async_get_entity_id(
            Platform.COVER, dynalite.DOMAIN, unique_id
        )
        assert entity_id
        old_entry = entity_registry.async_get(entity_id)
        old_features = hass.states.get(entity_id).attributes["supported_features"]

        hass.config_entries.async_update_entry(entry, data=config(2))
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entity_registry.async_get(entity_id).id == old_entry.id
    assert hass.states.get(entity_id).attributes["supported_features"] & (
        CoverEntityFeature.SET_TILT_POSITION
    )
    assert not old_features & CoverEntityFeature.SET_TILT_POSITION


async def test_removed_channel_is_discovered_again(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test a channel dropped from the config returns when the bus uses it."""

    def config(channels: dict[str, Any]) -> dict[str, Any]:
        return {
            CONF_HOST: "1.2.3.4",
            "autodiscover": True,
            "area": {"4": {"nodefault": True, "channel": channels}},
        }

    entry = MockConfigEntry(domain=dynalite.DOMAIN, data=config({"1": {}, "2": {}}))
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    unique_id = f"{entry.entry_id}_area_4_channel_1"
    entity_id = entity_registry.async_get_entity_id(
        Platform.LIGHT, dynalite.DOMAIN, unique_id
    )
    assert entity_id

    hass.config_entries.async_update_entry(entry, data=config({"2": {}}))
    await hass.async_block_till_done()
    assert not hass.states.get(entity_id)

    entry.runtime_data.dynalite_devices.handle_event(
        DynetEvent(
            event_type=EVENT_CHANNEL,
            data={
                dyn_CONF_AREA: 4,
                CONF_CHANNEL: 1,
                CONF_ACTION: CONF_ACTION_CMD,
                CONF_TRGT_LEVEL: 1,
            },
        )
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id)


async def test_template_hides_unseen_channel(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test a template removes a discovered channel not seen since the start."""

    def config(area: dict[str, Any]) -> dict[str, Any]:
        return {CONF_HOST: "1.2.3.4", "autodiscover": True, "area": {"4": area}}

    channels = {"channel": {"2": {}}, "nodefault": True}
    entry = MockConfigEntry(domain=dynalite.DOMAIN, version=2, data=config(channels))
    entry.add_to_hass(hass)

    def add_entity(key: str) -> str:
        return entity_registry.async_get_or_create(
            Platform.LIGHT,
            dynalite.DOMAIN,
            f"{entry.entry_id}_{key}",
            config_entry=entry,
        ).entity_id

    discovered = add_entity("area_4_channel_1")
    configured = add_entity("area_4_channel_2")
    other_area = add_entity("area_5_channel_1")
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entity_registry.async_get(discovered)

    bridge = entry.runtime_data
    hass.config_entries.async_update_entry(
        entry, data=config({**channels, "template": "room"})
    )
    await hass.async_block_till_done()
    # Without setting up the entry again
    assert entry.runtime_data is bridge
    assert entity_registry.async_get(discovered) is None
    assert entity_registry.async_get(configured)
    assert entity_registry.async_get(other_area)


async def test_rename_in_config(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that new names show without a reload, and that the user's own stay."""

    def config(area: dict[str, Any], channel: dict[str, Any]) -> dict[str, Any]:
        return {
            CONF_HOST: "1.2.3.4",
            "area": {
                number: {"nodefault": True, **area, "channel": {"1": channel}}
                for number in ("4", "5")
            },
        }

    entry = MockConfigEntry(
        domain=dynalite.DOMAIN, data=config({"name": "Hall"}, {"name": "Lamp"})
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    bridge = entry.runtime_data
    bridge.dynalite_devices.connected = True

    entity_ids = {}
    devices = {}
    for area in (4, 5):
        entity_ids[area] = entity_registry.async_get_entity_id(
            Platform.LIGHT, dynalite.DOMAIN, f"{entry.entry_id}_area_{area}_channel_1"
        )
        devices[area] = device_registry.async_get_child_device_by_identifier(
            (dynalite.DOMAIN, f"area_{area}"), entry.entry_id
        ).id
    device_registry.async_update_child_device(devices[5], name_by_user="Mine")

    for area, channel, name, item in (
        ({"name": "Attic"}, {"name": "Lamp"}, "Attic", "Lamp"),
        ({"name": "Attic"}, {"name": "Spot"}, "Attic", "Spot"),
        ({}, {}, "Area 4", "Channel 1"),
    ):
        hass.config_entries.async_update_entry(entry, data=config(area, channel))
        await hass.async_block_till_done()
        assert entry.runtime_data is bridge
        assert device_registry.async_get(devices[4]).name == name
        assert device_registry.async_get(devices[5]).name_by_user == "Mine"
        assert (
            hass.states.get(entity_ids[4]).attributes["friendly_name"]
            == f"{name} {item}"
        )
        assert (
            hass.states.get(entity_ids[5]).attributes["friendly_name"] == f"Mine {item}"
        )
        # The entity IDs do not change with the names
        assert entity_ids[4] == entity_registry.async_get_entity_id(
            Platform.LIGHT, dynalite.DOMAIN, f"{entry.entry_id}_area_4_channel_1"
        )


async def test_rename_entry(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test the network's device gets the new title of the config entry."""
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN, version=2, title="Old", data={CONF_HOST: "1.2.3.4"}
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    hass.config_entries.async_update_entry(entry, title="New")
    await hass.async_block_till_done()
    network = device_registry.async_get_device_by_identifier(
        (dynalite.DOMAIN, "network"), entry.entry_id
    )
    assert network
    assert network.name == "New"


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
        identifiers={(dynalite.DOMAIN, f"{entry.entry_id}_area_182_channel_1")},
    )
    ws_client = await hass_ws_client(hass)
    response = await ws_client.remove_device(device.id)
    assert not response["success"]
    assert device_registry.async_get(device.id)
