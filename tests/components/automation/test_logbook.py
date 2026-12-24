"""Test automation logbook."""

from homeassistant.components import automation
from homeassistant.components.automation import DOMAIN
from homeassistant.core import Context, HomeAssistant
from homeassistant.setup import async_setup_component

from tests.components.logbook.common import MockRow, mock_humanify, mock_recorder_loaded


async def test_humanify_automation_trigger_event(hass: HomeAssistant) -> None:
    """Test humanifying Shelly click event."""
    mock_recorder_loaded(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    assert await async_setup_component(hass, "logbook", {})
    await hass.async_block_till_done()
    context = Context()

    event1, event2 = mock_humanify(
        hass,
        [
            MockRow(
                automation.EVENT_AUTOMATION_TRIGGERED,
                {
                    "name": "Bla",
                    "entity_id": "automation.bla",
                    "source": "state change of input_boolean.yo",
                    "item_id": "1234",
                    "run_id": "0123456789abcdef0123456789abcdef",
                },
                context=context,
            ),
            MockRow(
                automation.EVENT_AUTOMATION_TRIGGERED,
                {
                    "name": "Bla",
                    "entity_id": "automation.bla",
                },
                context=context,
            ),
        ],
    )

    assert event1["name"] == "Bla"
    assert event1["message"] == "triggered by state change of input_boolean.yo"
    assert event1["source"] == "state change of input_boolean.yo"
    assert event1["context_id"] == context.id
    assert event1["entity_id"] == "automation.bla"
    assert event1["item_id"] == "1234"
    assert event1["run_id"] == "0123456789abcdef0123456789abcdef"

    assert event2["name"] == "Bla"
    assert event2["message"] == "triggered"
    assert event2["source"] is None
    assert event2["context_id"] == context.id
    assert event2["entity_id"] == "automation.bla"
    assert "item_id" not in event2
    assert "run_id" not in event2
