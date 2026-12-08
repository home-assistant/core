"""The tests for automation recorder."""

import pytest
from pytest_homeassistant.common import async_mock_service
from pytest_homeassistant.components.recorder.common import async_wait_recording_done

from homeassistant.components import automation
from homeassistant.components.automation import AutomationEntityStateAttribute
from homeassistant.components.recorder import Recorder
from homeassistant.components.recorder.history import get_significant_states
from homeassistant.const import ATTR_ENTITY_ID, CONF_ID, EntityStateAttribute
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util


@pytest.fixture
def calls(hass: HomeAssistant) -> list[ServiceCall]:
    """Track calls to a mock service."""
    return async_mock_service(hass, "test", "automation")


async def test_exclude_attributes(
    recorder_mock: Recorder, hass: HomeAssistant, calls: list[ServiceCall]
) -> None:
    """Test automation registered attributes to be excluded."""
    now = dt_util.utcnow()
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "trigger": {"trigger": "event", "event_type": "test_event"},
                "actions": {"action": "test.automation", "entity_id": "hello.world"},
            }
        },
    )
    await hass.async_block_till_done()
    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0].data.get(ATTR_ENTITY_ID) == ["hello.world"]
    await async_wait_recording_done(hass)

    states = await hass.async_add_executor_job(
        get_significant_states, hass, now, None, hass.states.async_entity_ids()
    )
    assert len(states) == 1
    for entity_states in states.values():
        for state in entity_states:
            assert AutomationEntityStateAttribute.LAST_TRIGGERED not in state.attributes
            assert AutomationEntityStateAttribute.MODE not in state.attributes
            assert AutomationEntityStateAttribute.CUR not in state.attributes
            assert CONF_ID not in state.attributes
            assert AutomationEntityStateAttribute.MAX not in state.attributes
            assert EntityStateAttribute.FRIENDLY_NAME in state.attributes
