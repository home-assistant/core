"""Tests for alexa."""

import probatio
import pytest

from homeassistant.components.alexa import ALEXA_ENTITY_SCHEMA
from homeassistant.components.alexa.const import DOMAIN, EVENT_ALEXA_SMART_HOME
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from tests.components.logbook.common import MockRow, mock_humanify, mock_recorder_loaded


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("LIGHT", ["LIGHT"], id="single string"),
        pytest.param(["LIGHT"], ["LIGHT"], id="single item list"),
        pytest.param(
            ["CAMERA", "DOORBELL"], ["CAMERA", "DOORBELL"], id="multi item list"
        ),
        pytest.param(
            "CAMERA,DOORBELL",
            ["CAMERA", "DOORBELL"],
            id="deprecated comma-separated string",
        ),
        pytest.param(
            " LIGHT , SWITCH ", ["LIGHT", "SWITCH"], id="whitespace is stripped"
        ),
        pytest.param(" LIGHT ", ["LIGHT"], id="single string is stripped"),
        pytest.param(
            [" LIGHT ", "SWITCH"], ["LIGHT", "SWITCH"], id="list items are stripped"
        ),
    ],
)
def test_display_categories_schema_valid(
    value: str | list[str], expected: list[str]
) -> None:
    """Test display categories are normalized to a list of categories."""
    assert ALEXA_ENTITY_SCHEMA({"display_categories": value}) == {
        "display_categories": expected
    }


def test_display_categories_schema_comma_separated_deprecated(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the comma-separated display categories format logs a deprecation warning."""
    assert ALEXA_ENTITY_SCHEMA({"display_categories": "CAMERA,DOORBELL"}) == {
        "display_categories": ["CAMERA", "DOORBELL"]
    }
    assert "deprecated" in caplog.text
    assert "2027.7" in caplog.text


@pytest.mark.parametrize(
    "value",
    [
        "",
        "LIGHT,",
        ",LIGHT",
        "LIGHT,,SWITCH",
        " , ",
        "NOTACATEGORY",
        ["LIGHT", "NOTACATEGORY"],
        [],
    ],
)
def test_display_categories_schema_invalid(value: str | list[str]) -> None:
    """Test empty or unknown display category entries are rejected."""
    with pytest.raises(probatio.Invalid):
        ALEXA_ENTITY_SCHEMA({"display_categories": value})


async def test_humanify_alexa_event(hass: HomeAssistant) -> None:
    """Test humanifying Alexa event."""
    mock_recorder_loaded(hass)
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
