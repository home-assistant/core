"""The tests for Philips TV device triggers."""

from freezegun.api import FrozenDateTimeFactory
from haphilipsjs import GeneralFailure, PhilipsTV
import pytest
from pytest_homeassistant.common import async_get_device_automations
from pytest_unordered import unordered

from homeassistant.components import automation
from homeassistant.components.device_automation import DeviceAutomationType
from homeassistant.components.philips_js.const import DOMAIN
from homeassistant.const import STATE_OFF, STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component

from . import MOCK_ENTITY_ID, MOCK_REMOTE_ENTITY_ID, async_poll, set_reachable


async def test_get_triggers(hass: HomeAssistant, mock_device) -> None:
    """Test we get the expected triggers."""
    expected_triggers = [
        {
            "platform": "device",
            "domain": DOMAIN,
            "type": "turn_on",
            "device_id": mock_device.id,
            "metadata": {},
        },
    ]
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, mock_device.id
    )
    triggers = [trigger for trigger in triggers if trigger["domain"] == DOMAIN]
    assert triggers == unordered(expected_triggers)


@pytest.mark.parametrize(
    ("domain", "entity_id"),
    [
        pytest.param(Platform.MEDIA_PLAYER, MOCK_ENTITY_ID, id="media_player"),
        pytest.param(Platform.REMOTE, MOCK_REMOTE_ENTITY_ID, id="remote"),
    ],
)
async def test_if_fires_on_turn_on_request(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    mock_tv: PhilipsTV,
    mock_device: dr.DeviceEntry,
    freezer: FrozenDateTimeFactory,
    domain: str,
    entity_id: str,
) -> None:
    """Test the turn_on trigger fires when turning on an unreachable TV."""

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": mock_device.id,
                        "type": "turn_on",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": "{{ trigger.device_id }}",
                            "id": "{{ trigger.id}}",
                        },
                    },
                }
            ]
        },
    )

    mock_tv.update.side_effect = GeneralFailure
    await async_poll(hass, freezer)
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    mock_tv.update.side_effect = None
    set_reachable(mock_tv, False)
    await async_poll(hass, freezer)
    assert hass.states.get(entity_id).state == STATE_OFF

    await hass.services.async_call(
        domain,
        "turn_on",
        {"entity_id": entity_id},
        blocking=True,
    )

    await hass.async_block_till_done()
    assert len(service_calls) == 2
    assert service_calls[0].domain == domain
    assert service_calls[0].service == "turn_on"
    assert service_calls[1].domain == "test"
    assert service_calls[1].service == "automation"
    assert service_calls[1].data["some"] == mock_device.id
    assert service_calls[1].data["id"] == 0
