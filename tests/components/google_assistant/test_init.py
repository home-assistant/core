"""The tests for google-assistant init."""

from http import HTTPStatus
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components import google_assistant as ga
from homeassistant.components.google_assistant import (
    DOMAIN,
    GOOGLE_ASSISTANT_SCHEMA,
    GoogleConfig,
)
from homeassistant.components.google_assistant.services import GoogleAssistantService
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.setup import async_setup_component

from .test_http import DUMMY_CONFIG


async def test_import(hass: HomeAssistant) -> None:
    """Test import."""

    await async_setup_component(
        hass,
        ga.DOMAIN,
        {"google_assistant": DUMMY_CONFIG},
    )

    entries = hass.config_entries.async_entries("google_assistant")
    assert len(entries) == 1
    assert entries[0].data[ga.const.CONF_PROJECT_ID] == "1234"


async def test_import_changed(hass: HomeAssistant) -> None:
    """Test import with changed project id."""

    old_entry = MockConfigEntry(
        domain=ga.DOMAIN, data={ga.const.CONF_PROJECT_ID: "4321"}, source="import"
    )
    old_entry.add_to_hass(hass)

    await async_setup_component(
        hass,
        ga.DOMAIN,
        {"google_assistant": DUMMY_CONFIG},
    )
    await hass.async_block_till_done()

    entries = hass.config_entries.async_entries("google_assistant")
    assert len(entries) == 1
    assert entries[0].data[ga.const.CONF_PROJECT_ID] == "1234"


async def test_import_changed_setup_error(hass: HomeAssistant) -> None:
    """Test setup of an imported entry fails when the project id changed."""
    old_entry = MockConfigEntry(
        domain=ga.DOMAIN, data={ga.const.CONF_PROJECT_ID: "4321"}, source="import"
    )
    old_entry.add_to_hass(hass)

    with patch.object(hass.config_entries, "async_remove", AsyncMock()) as mock_remove:
        await async_setup_component(
            hass,
            ga.DOMAIN,
            {"google_assistant": DUMMY_CONFIG},
        )
        await hass.async_block_till_done()

    assert old_entry.state is ConfigEntryState.SETUP_ERROR
    assert old_entry.reason == (
        "The project ID in configuration.yaml has changed, the entry will be replaced"
    )
    mock_remove.assert_awaited_once_with(old_entry.entry_id)


async def test_yaml_removed_setup_error(hass: HomeAssistant) -> None:
    """Test an imported entry is removed once its YAML configuration is gone."""
    old_entry = MockConfigEntry(
        domain=ga.DOMAIN, data={ga.const.CONF_PROJECT_ID: "1234"}, source="import"
    )
    old_entry.add_to_hass(hass)

    with patch.object(hass.config_entries, "async_remove", AsyncMock()) as mock_remove:
        await async_setup_component(hass, ga.DOMAIN, {})
        await hass.async_block_till_done()

    assert old_entry.state is ConfigEntryState.SETUP_ERROR
    assert old_entry.reason == (
        "Google Assistant is no longer in configuration.yaml, the entry will be removed"
    )
    mock_remove.assert_awaited_once_with(old_entry.entry_id)


async def test_request_sync_service(
    aioclient_mock: AiohttpClientMocker, hass: HomeAssistant
) -> None:
    """Test that it posts to the request_sync url."""
    aioclient_mock.post(
        ga.const.HOMEGRAPH_TOKEN_URL,
        status=HTTPStatus.OK,
        json={"access_token": "1234", "expires_in": 3600},
    )

    aioclient_mock.post(ga.const.REQUEST_SYNC_BASE_URL, status=HTTPStatus.OK)

    await async_setup_component(
        hass,
        DOMAIN,
        {"google_assistant": DUMMY_CONFIG},
    )

    assert aioclient_mock.call_count == 0
    await hass.services.async_call(
        ga.const.DOMAIN,
        GoogleAssistantService.REQUEST_SYNC,
        blocking=True,
        context=Context(user_id="123"),
    )

    assert aioclient_mock.call_count == 2  # token + request


def _yaml_config(**config) -> dict:
    """Return a validated YAML configuration based on the dummy config."""
    return {DOMAIN: GOOGLE_ASSISTANT_SCHEMA({**DUMMY_CONFIG, **config})}


async def _async_setup(hass: HomeAssistant) -> GoogleConfig:
    """Set up Google Assistant from YAML and return its config."""
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: DUMMY_CONFIG})
    await hass.async_block_till_done()
    return hass.config_entries.async_entries(DOMAIN)[0].runtime_data


async def test_reload_service(hass: HomeAssistant) -> None:
    """Test reloading the YAML configuration applies it and syncs to Google."""
    google_config = await _async_setup(hass)
    assert google_config.entity_config == {}

    with (
        patch(
            "homeassistant.components.google_assistant.http.async_integration_yaml_config",
            return_value=_yaml_config(
                entity_config={"light.kitchen": {"name": "Kitchen", "expose": False}},
                exposed_domains=["light"],
            ),
        ),
        patch.object(GoogleConfig, "async_sync_entities_all") as mock_sync,
    ):
        await hass.services.async_call(
            DOMAIN, GoogleAssistantService.RELOAD, blocking=True
        )

    assert google_config.entity_config == {
        "light.kitchen": {"name": "Kitchen", "expose": False}
    }
    assert not google_config.should_expose("light.kitchen")
    assert not google_config.should_expose("switch.outlet")
    assert hass.data[ga.const.DATA_CONFIG]["exposed_domains"] == ["light"]
    mock_sync.assert_called_once_with()


async def test_reload_service_report_state(hass: HomeAssistant) -> None:
    """Test reloading enables and disables reporting state."""
    google_config = await _async_setup(hass)
    assert not google_config.is_reporting_state

    with (
        patch(
            "homeassistant.components.google_assistant.http.async_integration_yaml_config",
            side_effect=[_yaml_config(report_state=True), _yaml_config()],
        ),
        patch.object(GoogleConfig, "async_sync_entities_all"),
    ):
        await hass.services.async_call(
            DOMAIN, GoogleAssistantService.RELOAD, blocking=True
        )
        assert google_config.is_reporting_state

        await hass.services.async_call(
            DOMAIN, GoogleAssistantService.RELOAD, blocking=True
        )
        assert not google_config.is_reporting_state


async def test_reload_service_invalid_config(hass: HomeAssistant) -> None:
    """Test an invalid YAML configuration keeps the current one."""
    google_config = await _async_setup(hass)

    with (
        patch(
            "homeassistant.components.google_assistant.http.async_integration_yaml_config",
            return_value=None,
        ),
        patch.object(GoogleConfig, "async_sync_entities_all") as mock_sync,
    ):
        await hass.services.async_call(
            DOMAIN, GoogleAssistantService.RELOAD, blocking=True
        )

    assert google_config.entity_config == {}
    mock_sync.assert_not_called()


@pytest.mark.parametrize(
    ("yaml_config", "option"),
    [
        pytest.param(_yaml_config(project_id="5678"), "project_id", id="project_id"),
        pytest.param(
            _yaml_config(
                service_account={
                    "private_key": "other",
                    "client_email": "other@dummy.iam.gserviceaccount.com",
                }
            ),
            "service_account",
            id="service_account",
        ),
        pytest.param({}, "project_id", id="removed_from_yaml"),
    ],
)
async def test_reload_service_restart_required(
    hass: HomeAssistant, yaml_config: dict, option: str
) -> None:
    """Test reloading refuses changes that need a restart."""
    google_config = await _async_setup(hass)

    with (
        patch(
            "homeassistant.components.google_assistant.http.async_integration_yaml_config",
            return_value=yaml_config,
        ),
        patch.object(GoogleConfig, "async_sync_entities_all") as mock_sync,
        pytest.raises(ServiceValidationError) as exc_info,
    ):
        await hass.services.async_call(
            DOMAIN, GoogleAssistantService.RELOAD, blocking=True
        )

    assert exc_info.value.translation_key == "restart_required"
    assert exc_info.value.translation_placeholders == {"option": option}
    assert google_config._config[ga.const.CONF_PROJECT_ID] == "1234"
    mock_sync.assert_not_called()
