"""Tests for Alexa Smart Home actions."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockUser
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.alexa.const import DOMAIN
from homeassistant.components.alexa.smart_home import SMART_HOME_HTTP_ENDPOINT
from homeassistant.config import async_hass_config_yaml
from homeassistant.const import SERVICE_RELOAD
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.setup import async_setup_component

from .test_common import get_new_request

KITCHEN = "light.kitchen"
BEDROOM = "light.bedroom"


@pytest.fixture
def hass_config_dir(hass_tmp_config_dir: str) -> str:
    """Use a separate configuration directory for each test."""
    return hass_tmp_config_dir


@pytest.fixture
def alexa_yaml(hass: HomeAssistant) -> Path:
    """Configure Alexa using an included YAML file."""
    Path(hass.config.path("configuration.yaml")).write_text(
        "alexa: !include alexa.yaml\n", encoding="utf-8"
    )
    return Path(hass.config.path("alexa.yaml"))


async def test_reload_included_yaml(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, alexa_yaml: Path
) -> None:
    """Reload discovery settings, disable the skill, and enable it again."""
    alexa_yaml.write_text(
        f"smart_home:\n  filter:\n    include_entities: [{KITCHEN}]\n",
        encoding="utf-8",
    )
    assert await async_setup_component(hass, DOMAIN, await async_hass_config_yaml(hass))
    hass.states.async_set(KITCHEN, "on")
    hass.states.async_set(BEDROOM, "on")
    client = await hass_client()
    request = get_new_request("Alexa.Discovery", "Discover")

    async def discover() -> dict:
        response = await client.post(SMART_HOME_HTTP_ENDPOINT, json=request)
        return (await response.json())["event"]["payload"]

    assert [e["endpointId"] for e in (await discover())["endpoints"]] == [
        "light#kitchen"
    ]

    alexa_yaml.write_text(
        f"smart_home:\n  filter:\n    include_entities: [{BEDROOM}]\n"
        f"  entity_config:\n    {BEDROOM}:\n      name: Reading Light\n",
        encoding="utf-8",
    )
    await hass.services.async_call(DOMAIN, SERVICE_RELOAD, blocking=True)
    assert [
        (e["endpointId"], e["friendlyName"]) for e in (await discover())["endpoints"]
    ] == [("light#bedroom", "Reading Light")]

    alexa_yaml.write_text("{}\n", encoding="utf-8")
    await hass.services.async_call(DOMAIN, SERVICE_RELOAD, blocking=True)
    assert (await discover())["type"] == "BRIDGE_UNREACHABLE"

    alexa_yaml.write_text("smart_home:\n", encoding="utf-8")
    await hass.services.async_call(DOMAIN, SERVICE_RELOAD, blocking=True)
    assert {e["endpointId"] for e in (await discover())["endpoints"]} == {
        "light#kitchen",
        "light#bedroom",
    }


@pytest.mark.parametrize(
    "invalid_yaml",
    [
        pytest.param("smart_home: [\n", id="invalid-yaml"),
        pytest.param("smart_home:\n  locale: invalid\n", id="invalid-config"),
    ],
)
async def test_reload_rejects_invalid_yaml(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    alexa_yaml: Path,
    invalid_yaml: str,
) -> None:
    """Reject invalid input without widening the active exposure filter."""
    alexa_yaml.write_text(
        f"smart_home:\n  filter:\n    include_entities: [{KITCHEN}]\n",
        encoding="utf-8",
    )
    assert await async_setup_component(hass, DOMAIN, await async_hass_config_yaml(hass))
    hass.states.async_set(KITCHEN, "on")
    hass.states.async_set(BEDROOM, "on")
    client = await hass_client()

    alexa_yaml.write_text(invalid_yaml, encoding="utf-8")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(DOMAIN, SERVICE_RELOAD, blocking=True)

    response = await client.post(
        SMART_HOME_HTTP_ENDPOINT, json=get_new_request("Alexa.Discovery", "Discover")
    )
    endpoints = (await response.json())["event"]["payload"]["endpoints"]
    assert [endpoint["endpointId"] for endpoint in endpoints] == ["light#kitchen"]


async def test_reload_proactive_reporting(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, alexa_yaml: Path
) -> None:
    """Preserve reporting on failure and replace or remove the subscription."""
    alexa_yaml.write_text(
        "smart_home:\n  client_id: test\n  client_secret: test\n"
        "  endpoint: https://api.amazonalexa.com/v3/events\n",
        encoding="utf-8",
    )
    assert await async_setup_component(hass, DOMAIN, await async_hass_config_yaml(hass))
    client = await hass_client()
    unsubscribe = MagicMock()
    unsubscribe_replacement = MagicMock()
    with patch(
        "homeassistant.components.alexa.config.async_enable_proactive_mode",
        side_effect=[
            unsubscribe,
            RuntimeError("Cannot subscribe"),
            unsubscribe_replacement,
        ],
    ) as enable:
        await client.post(
            SMART_HOME_HTTP_ENDPOINT,
            json=get_new_request("Alexa.Discovery", "Discover"),
        )
        old_config = enable.await_args.args[1]
        assert old_config.is_reporting_states

        alexa_yaml.write_text(
            "smart_home:\n  client_id: test\n  client_secret: test\n"
            "  endpoint: https://api.eu.amazonalexa.com/v3/events\n",
            encoding="utf-8",
        )
        with pytest.raises(RuntimeError, match="Cannot subscribe"):
            await hass.services.async_call(DOMAIN, SERVICE_RELOAD, blocking=True)
        unsubscribe.assert_not_called()
        assert old_config.is_reporting_states

        await hass.services.async_call(DOMAIN, SERVICE_RELOAD, blocking=True)
        unsubscribe.assert_called_once_with()
        assert not old_config.is_reporting_states
        replacement = enable.await_args.args[1]
        assert replacement.endpoint == "https://api.eu.amazonalexa.com/v3/events"
        assert replacement.is_reporting_states

        await old_config.set_authorized(False)
        assert replacement.authorized

        alexa_yaml.write_text(
            "smart_home:\n  client_id: test\n  client_secret: test\n",
            encoding="utf-8",
        )
        await hass.services.async_call(DOMAIN, SERVICE_RELOAD, blocking=True)
        unsubscribe_replacement.assert_called_once_with()
        assert not replacement.is_reporting_states
        assert enable.await_count == 3


async def test_reload_requires_admin(
    hass: HomeAssistant, hass_read_only_user: MockUser
) -> None:
    """Require an administrator to reload Alexa."""
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"smart_home": None}})
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_RELOAD,
            blocking=True,
            context=Context(user_id=hass_read_only_user.id),
        )
