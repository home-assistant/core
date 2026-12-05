"""Tests for alexa."""

import probatio
import pytest

from homeassistant.components.alexa import ALEXA_ENTITY_SCHEMA
from homeassistant.components.alexa.const import DOMAIN, EVENT_ALEXA_SMART_HOME
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from tests.components.logbook.common import MockRow, mock_humanify


def test_display_categories_schema_single() -> None:
    """Test a single display category is normalized to a list."""
    assert ALEXA_ENTITY_SCHEMA({"display_categories": "LIGHT"}) == {
        "display_categories": ["LIGHT"]
    }


def test_display_categories_schema_multiple() -> None:
    """Test comma-separated display categories are split in order."""
    assert ALEXA_ENTITY_SCHEMA({"display_categories": "CAMERA,DOORBELL"}) == {
        "display_categories": ["CAMERA", "DOORBELL"]
    }


def test_display_categories_schema_whitespace() -> None:
    """Test whitespace around comma-separated display categories is stripped."""
    assert ALEXA_ENTITY_SCHEMA({"display_categories": " LIGHT , SWITCH "}) == {
        "display_categories": ["LIGHT", "SWITCH"]
    }


@pytest.mark.parametrize(
    "value",
    [
        "",
        "LIGHT,",
        ",LIGHT",
        "LIGHT,,SWITCH",
        " , ",
    ],
)
def test_display_categories_schema_invalid(value: str) -> None:
    """Test empty display category entries are rejected."""
    with pytest.raises(probatio.Invalid):
        ALEXA_ENTITY_SCHEMA({"display_categories": value})


async def test_humanify_alexa_event(hass: HomeAssistant) -> None:
    """Test humanifying Alexa event."""
    hass.config.components.add("recorder")
    await async_setup_component(hass, DOMAIN, {})
    await async_setup_component(hass, "logbook", {})
    await hass.async_block_till_done()
    hass.states.async_set("light.kitchen", "on", {"friendly_name": "Kitchen Light"})

    results = mock_humanify(
        hass,
        [
            MockRow(
                EVENT_ALEXA_SMART_HOME,
                {"request": {"namespace": "Alexa.Discovery", "name": "Discover"}},
            ),
            MockRow(
                EVENT_ALEXA_SMART_HOME,
                {
                    "request": {
                        "namespace": "Alexa.PowerController",
                        "name": "TurnOn",
                        "entity_id": "light.kitchen",
                    }
                },
            ),
            MockRow(
                EVENT_ALEXA_SMART_HOME,
                {
                    "request": {
                        "namespace": "Alexa.PowerController",
                        "name": "TurnOn",
                        "entity_id": "light.non_existing",
                    }
                },
            ),
        ],
    )

    event1, event2, event3 = results

    assert event1["name"] == "Amazon Alexa"
    assert event1["message"] == "sent command Alexa.Discovery/Discover"
    assert event1["entity_id"] is None

    assert event2["name"] == "Amazon Alexa"
    assert (
        event2["message"]
        == "sent command Alexa.PowerController/TurnOn for Kitchen Light"
    )
    assert event2["entity_id"] == "light.kitchen"

    assert event3["name"] == "Amazon Alexa"
    assert (
        event3["message"]
        == "sent command Alexa.PowerController/TurnOn for light.non_existing"
    )
    assert event3["entity_id"] == "light.non_existing"
