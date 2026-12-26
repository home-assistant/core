"""Test the Panasonic Viera turn on trigger."""

from collections.abc import Callable
from datetime import timedelta
from typing import Any
from unittest.mock import Mock, patch
from urllib.error import URLError

import attr
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components import automation
from homeassistant.components.media_player import DOMAIN as MEDIA_PLAYER_DOMAIN
from homeassistant.components.panasonic_viera.const import (
    ATTR_DEVICE_INFO,
    ATTR_UDN,
    CONF_ON_ACTION,
    DOMAIN,
)
from homeassistant.components.panasonic_viera.trigger import TurnOnTrigger
from homeassistant.components.remote import DOMAIN as REMOTE_DOMAIN
from homeassistant.const import (
    ATTR_DEVICE_ID,
    ATTR_ENTITY_ID,
    SERVICE_RELOAD,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util.dt import utcnow

from .conftest import MOCK_CONFIG_DATA, MOCK_DEVICE_INFO

MEDIA_PLAYER_ENTITY_ID = "media_player.panasonic_viera_tv"
REMOTE_ENTITY_ID = "remote.panasonic_viera_tv"

TRIGGER_SOURCE = "trigger"
ON_ACTION_SOURCE = "turn_on_action"


def _automation_config(options: dict[str, Any]) -> dict[str, Any]:
    """Return an automation on the turn on trigger calling test.automation."""
    return {
        automation.DOMAIN: {
            "trigger": {"trigger": f"{DOMAIN}.turn_on", "options": options},
            "action": {
                "action": "test.automation",
                "data": {
                    "source": TRIGGER_SOURCE,
                    "device_id": "{{ trigger.device_id }}",
                    "description": "{{ trigger.description }}",
                },
            },
        }
    }


async def _async_turn_on(hass: HomeAssistant, entity_id: str) -> None:
    """Turn on the TV through one of its entities."""
    await hass.services.async_call(
        entity_id.split(".", maxsplit=1)[0],
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: entity_id},
        blocking=True,
    )


def _automation_calls(service_calls: list[ServiceCall]) -> list[dict[str, Any]]:
    """Return the data of the test.automation calls, leaving out the turn on calls."""
    return [call.data for call in service_calls if call.domain == "test"]


def _tv_device(
    device_registry: dr.DeviceRegistry, entry: MockConfigEntry
) -> dr.DeviceEntry:
    """Return the device of the TV."""
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_DEVICE_INFO[ATTR_UDN]), entry.entry_id
    )
    assert device is not None
    return device


@pytest.mark.parametrize(
    "options",
    [
        pytest.param(lambda device_id: {ATTR_DEVICE_ID: device_id}, id="device"),
        pytest.param(
            lambda _: {ATTR_ENTITY_ID: MEDIA_PLAYER_ENTITY_ID}, id="media_player"
        ),
        pytest.param(lambda _: {ATTR_ENTITY_ID: [REMOTE_ENTITY_ID]}, id="remote"),
    ],
)
@pytest.mark.parametrize(
    "entity_id",
    [
        pytest.param(MEDIA_PLAYER_ENTITY_ID, id=MEDIA_PLAYER_DOMAIN),
        pytest.param(REMOTE_ENTITY_ID, id=REMOTE_DOMAIN),
    ],
)
async def test_trigger(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_remote: Mock,
    device_registry: dr.DeviceRegistry,
    service_calls: list[ServiceCall],
    options: Callable[[str], dict[str, Any]],
    entity_id: str,
) -> None:
    """Test the trigger runs instead of the power key when the TV is turned on."""
    device = _tv_device(device_registry, init_integration)
    assert await async_setup_component(
        hass, automation.DOMAIN, _automation_config(options(device.id))
    )

    await _async_turn_on(hass, entity_id)

    assert _automation_calls(service_calls) == [
        {
            "source": TRIGGER_SOURCE,
            "device_id": device.id,
            "description": f"turn on requested for {device.name}",
        }
    ]
    mock_remote.send_key.assert_not_called()


@pytest.mark.parametrize(
    ("automation_config", "expected_sources"),
    [
        pytest.param(
            lambda device_id: _automation_config({ATTR_DEVICE_ID: device_id}),
            [TRIGGER_SOURCE],
            id="trigger_first",
        ),
        pytest.param(lambda _: {}, [ON_ACTION_SOURCE], id="turn_on_action"),
    ],
)
@pytest.mark.usefixtures("mock_remote")
async def test_trigger_replaces_turn_on_action(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    service_calls: list[ServiceCall],
    automation_config: Callable[[str], dict[str, Any]],
    expected_sources: list[str],
) -> None:
    """Test an attached trigger takes over from the turn_on_action of the entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_DEVICE_INFO[ATTR_UDN],
        data={
            **MOCK_CONFIG_DATA,
            **MOCK_DEVICE_INFO,
            CONF_ON_ACTION: [
                {"action": "test.automation", "data": {"source": ON_ACTION_SOURCE}}
            ],
        },
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    device = _tv_device(device_registry, entry)
    assert await async_setup_component(
        hass, automation.DOMAIN, automation_config(device.id)
    )

    await _async_turn_on(hass, MEDIA_PLAYER_ENTITY_ID)

    assert [call["source"] for call in _automation_calls(service_calls)] == (
        expected_sources
    )


async def test_trigger_keeps_tv_available(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_remote: Mock,
    device_registry: dr.DeviceRegistry,
    service_calls: list[ServiceCall],
) -> None:
    """Test a TV that does not answer stays available while a trigger is attached.

    Without a way to turn it on the entity is unavailable, as the TV can only
    be reached again once someone turns it on by hand.
    """
    device = _tv_device(device_registry, init_integration)
    mock_remote.get_mute = Mock(side_effect=URLError(None, None))

    async_fire_time_changed(hass, utcnow() + timedelta(minutes=2))
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(MEDIA_PLAYER_ENTITY_ID).state == STATE_UNAVAILABLE

    assert await async_setup_component(
        hass, automation.DOMAIN, _automation_config({ATTR_DEVICE_ID: device.id})
    )
    async_fire_time_changed(hass, utcnow() + timedelta(minutes=4))
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(MEDIA_PLAYER_ENTITY_ID).state == STATE_OFF

    await _async_turn_on(hass, MEDIA_PLAYER_ENTITY_ID)

    assert len(_automation_calls(service_calls)) == 1
    mock_remote.send_key.assert_not_called()

    with patch("homeassistant.config.load_yaml_dict", return_value={}):
        await hass.services.async_call(automation.DOMAIN, SERVICE_RELOAD, blocking=True)
    async_fire_time_changed(hass, utcnow() + timedelta(minutes=6))
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(MEDIA_PLAYER_ENTITY_ID).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("mock_remote")
async def test_trigger_before_entry_loaded(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    service_calls: list[ServiceCall],
) -> None:
    """Test an automation loaded before the TV attaches once the TV is set up."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_DEVICE_INFO[ATTR_UDN],
        data={**MOCK_CONFIG_DATA, **MOCK_DEVICE_INFO},
    )
    entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, MOCK_DEVICE_INFO[ATTR_UDN])},
    )
    assert await async_setup_component(
        hass, automation.DOMAIN, _automation_config({ATTR_DEVICE_ID: device.id})
    )

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await _async_turn_on(hass, MEDIA_PLAYER_ENTITY_ID)

    assert len(_automation_calls(service_calls)) == 1


@pytest.mark.usefixtures("mock_remote")
async def test_trigger_after_entry_reload(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    service_calls: list[ServiceCall],
) -> None:
    """Test the trigger keeps working after the TV is reloaded."""
    device = _tv_device(device_registry, init_integration)
    assert await async_setup_component(
        hass, automation.DOMAIN, _automation_config({ATTR_DEVICE_ID: device.id})
    )

    await hass.config_entries.async_reload(init_integration.entry_id)
    await hass.async_block_till_done()
    await _async_turn_on(hass, MEDIA_PLAYER_ENTITY_ID)

    assert len(_automation_calls(service_calls)) == 1


@pytest.mark.parametrize(
    "options",
    [
        pytest.param(lambda old_id: {ATTR_DEVICE_ID: old_id}, id="legacy_device"),
        pytest.param(
            lambda old_id: {
                ATTR_DEVICE_ID: old_id,
                ATTR_ENTITY_ID: MEDIA_PLAYER_ENTITY_ID,
            },
            id="legacy_device_and_entity",
        ),
    ],
)
@pytest.mark.usefixtures("mock_remote")
async def test_trigger_legacy_composite_device_id(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    service_calls: list[ServiceCall],
    options: Callable[[str], dict[str, Any]],
) -> None:
    """Test the id of the device the TV was split from still reaches the TV, once."""
    device = _tv_device(device_registry, init_integration)
    old_id = "composite00000000000000000000ab"
    device_registry._devices[device.id] = attr.evolve(
        device, composite_device_id=old_id
    )
    assert await async_setup_component(
        hass, automation.DOMAIN, _automation_config(options(old_id))
    )

    await _async_turn_on(hass, MEDIA_PLAYER_ENTITY_ID)

    calls = _automation_calls(service_calls)
    assert len(calls) == 1
    assert calls[0]["device_id"] == device.id


def _add_unreachable_tv(hass: HomeAssistant) -> MockConfigEntry:
    """Add a config entry for a TV that does not answer, without polling."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_DEVICE_INFO[ATTR_UDN],
        data={**MOCK_CONFIG_DATA, ATTR_DEVICE_INFO: MOCK_DEVICE_INFO},
        pref_disable_polling=True,
    )
    entry.add_to_hass(hass)
    return entry


def _assert_tv_state(hass: HomeAssistant, state: str) -> None:
    """Assert the state of both TV entities."""
    for entity_id in (MEDIA_PLAYER_ENTITY_ID, REMOTE_ENTITY_ID):
        assert hass.states.get(entity_id).state == state, entity_id


async def test_trigger_attach_updates_availability(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test attaching to and detaching from an unreachable TV updates its entities at once."""
    entry = _add_unreachable_tv(hass)
    with patch(
        "homeassistant.components.panasonic_viera.RemoteControl",
        side_effect=URLError(None, None),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        _assert_tv_state(hass, STATE_UNAVAILABLE)

        device = _tv_device(device_registry, entry)
        assert await async_setup_component(
            hass, automation.DOMAIN, _automation_config({ATTR_DEVICE_ID: device.id})
        )
        await hass.async_block_till_done()
        _assert_tv_state(hass, STATE_OFF)

        await hass.services.async_call(
            automation.DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: hass.states.async_entity_ids(automation.DOMAIN)},
            blocking=True,
        )
        _assert_tv_state(hass, STATE_UNAVAILABLE)


async def test_trigger_before_unreachable_tv_loaded(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test an automation loaded first keeps an unreachable TV available from setup on."""
    entry = _add_unreachable_tv(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, MOCK_DEVICE_INFO[ATTR_UDN])},
    )
    assert await async_setup_component(
        hass, automation.DOMAIN, _automation_config({ATTR_DEVICE_ID: device.id})
    )
    with patch(
        "homeassistant.components.panasonic_viera.RemoteControl",
        side_effect=URLError(None, None),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        _assert_tv_state(hass, STATE_OFF)


@pytest.mark.parametrize(
    ("options", "match"),
    [
        pytest.param(
            {ATTR_DEVICE_ID: "missing"}, "Device missing is not", id="unknown_device"
        ),
        pytest.param(
            {ATTR_DEVICE_ID: "other_device"}, "Device .* is not", id="other_device"
        ),
        pytest.param(
            {ATTR_ENTITY_ID: "media_player.other"},
            "Entity media_player.other is not",
            id="other_entity",
        ),
        pytest.param(
            {ATTR_ENTITY_ID: "media_player.no_device"},
            "Entity media_player.no_device is not",
            id="entity_without_device",
        ),
        pytest.param({}, "at least one", id="no_target"),
    ],
)
async def test_trigger_invalid_target(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    options: dict[str, Any],
    match: str,
) -> None:
    """Test the trigger only accepts Panasonic Viera TVs."""
    other_entry = MockConfigEntry(domain="other")
    other_entry.add_to_hass(hass)
    other_device = device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id, identifiers={("other", "device")}
    )
    entity_registry.async_get_or_create(
        MEDIA_PLAYER_DOMAIN, "other", "other", device_id=other_device.id
    )
    entity_registry.async_get_or_create(MEDIA_PLAYER_DOMAIN, DOMAIN, "no_device")
    options = {
        key: value.replace("other_device", other_device.id)
        for key, value in options.items()
    }

    with pytest.raises(probatio.Invalid, match=match):
        await TurnOnTrigger.async_validate_complete_config(
            hass, {"platform": f"{DOMAIN}.turn_on", "options": options}
        )
