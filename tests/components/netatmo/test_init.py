"""The tests for Netatmo component."""

import asyncio
from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager
from datetime import timedelta
from functools import partial
from itertools import pairwise
import logging
from time import time
from typing import Any
from unittest.mock import AsyncMock, Mock, call, patch

import aiohttp
from freezegun.api import FrozenDateTimeFactory
import pyatmo
from pyatmo.const import ALL_SCOPES
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import cloud, netatmo, webhook
from homeassistant.components.cloud import SIGNAL_CLOUD_CONNECTION_STATE
from homeassistant.components.netatmo import DOMAIN, coordinator
from homeassistant.components.netatmo.const import CONF_CLOUDHOOK_URL
from homeassistant.components.netatmo.coordinator import (
    ACCOUNT,
    WEATHER,
    NetatmoDataHandler,
    NetatmoPublisher,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_WEBHOOK_ID,
    EVENT_HOMEASSISTANT_STOP,
    EVENT_STATE_CHANGED,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.exceptions import (
    OAuth2TokenRequestReauthError,
    ServiceValidationError,
)
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.config_entry_oauth2_flow import (
    ImplementationUnavailableError,
)
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .common import (
    FAKE_WEBHOOK_ACTIVATION,
    HOME_ID,
    fake_post_request,
    selected_platforms,
    simulate_webhook,
)

from tests.components.cloud import mock_cloud

# Fake webhook thermostat mode change to "Max"
FAKE_WEBHOOK = {
    "room_id": "2746182631",
    "home": {
        "id": HOME_ID,
        "name": "MYHOME",
        "country": "DE",
        "rooms": [
            {
                "id": "2746182631",
                "name": "Livingroom",
                "type": "livingroom",
                "therm_setpoint_mode": "max",
                "therm_setpoint_end_time": 1612749189,
            }
        ],
        "modules": [
            {"id": "12:34:56:00:01:ae", "name": "Livingroom", "type": "NATherm1"}
        ],
    },
    "mode": "max",
    "event_type": "set_point",
    "push_type": "display_change",
}

SWITCH_ENTITY_ID = "switch.prise"
# The switch's home is polled every 150s with the cloud credentials the test
# config entry uses
HOME_POLL_INTERVAL = 150
# Scheduled updates to drive, enough for the longest failure script to run
# through the escalating retry backoff
SCHEDULED_UPDATES = 80
# Webhook registration backoff the tests drive, patched over the production
# values so that tuning those cannot break the timing assertions here
TEST_RETRY_DELAY = 30
TEST_MAX_RETRY_DELAY = 3600
TEST_REARM_GRACE = 150
TEST_REARM_PAUSE = 10
OLD_CLOUDHOOK_URL = "https://hooks.nabu.casa/OLD"
TEST_WEBHOOK_ID = "mock-webhook-id"
LOCAL_WEBHOOK_URL = f"https://ha.example.com/api/webhook/{TEST_WEBHOOK_ID}"
OLD_LOCAL_WEBHOOK_URL = f"https://old.example.com/api/webhook/{TEST_WEBHOOK_ID}"
FOREIGN_WEBHOOK_URL = "https://other.example.com/hook"


@contextmanager
def _patched_retry_delays() -> Iterator[None]:
    """Pin the registration backoff to the delays the tests drive."""
    with (
        patch.object(netatmo.webhook, "WEBHOOK_RETRY_DELAY", TEST_RETRY_DELAY),
        patch.object(netatmo.webhook, "MAX_WEBHOOK_RETRY_DELAY", TEST_MAX_RETRY_DELAY),
        patch.object(netatmo.webhook, "WEBHOOK_REARM_GRACE", TEST_REARM_GRACE),
        patch.object(netatmo.webhook, "WEBHOOK_REARM_PAUSE", TEST_REARM_PAUSE),
    ):
        yield


def _attempt_delays(count: int) -> list[int]:
    """Return the delays the registration loop waits between attempts."""
    delays, delay = [], TEST_RETRY_DELAY
    for _ in range(count):
        delays.append(delay)
        delay = min(delay * 2, TEST_MAX_RETRY_DELAY)
    return delays


async def test_setup_component(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test setup and teardown of the netatmo component."""
    with (
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth",
        ) as mock_auth,
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ) as mock_impl,
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url"
        ) as mock_webhook,
    ):
        mock_auth.return_value.async_post_api_request.side_effect = partial(
            fake_post_request, hass
        )
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        assert await hass.config_entries.async_setup(config_entry.entry_id)

    await hass.async_block_till_done()

    mock_auth.assert_called_once()
    mock_impl.assert_called_once()
    mock_webhook.assert_called_once()

    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.config_entries.async_entries(DOMAIN)
    assert len(hass.states.async_all()) > 0

    for entry in hass.config_entries.async_entries("netatmo"):
        await hass.config_entries.async_remove(entry.entry_id)

    await hass.async_block_till_done()
    assert len(hass.states.async_all()) == 0
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_setup_component_with_config(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test setup of the netatmo component with dev account."""
    fake_post_hits = 0

    async def fake_post(*args: Any, **kwargs: Any):
        """Fake error during requesting backend data."""
        nonlocal fake_post_hits
        fake_post_hits += 1
        return await fake_post_request(hass, *args, **kwargs)

    with (
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ) as mock_impl,
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url"
        ) as mock_webhook,
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth",
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", ["sensor"]),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = fake_post
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()

        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

        assert fake_post_hits >= 8
        mock_impl.assert_called_once()
        mock_webhook.assert_called_once()

    assert hass.config_entries.async_entries(DOMAIN)
    assert len(hass.states.async_all()) > 0


async def test_setup_component_with_webhook(
    hass: HomeAssistant, config_entry, netatmo_auth
) -> None:
    """Test setup and teardown of the netatmo component with webhook registration."""
    with selected_platforms(
        [Platform.CAMERA, Platform.CLIMATE, Platform.LIGHT, Platform.SENSOR]
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

    webhook_id = config_entry.data[CONF_WEBHOOK_ID]
    await simulate_webhook(hass, webhook_id, FAKE_WEBHOOK_ACTIVATION)

    assert len(hass.states.async_all()) > 0

    webhook_id = config_entry.data[CONF_WEBHOOK_ID]
    await simulate_webhook(hass, webhook_id, FAKE_WEBHOOK_ACTIVATION)

    # Assert webhook is established successfully
    climate_entity_livingroom = "climate.livingroom_livingroom"
    assert hass.states.get(climate_entity_livingroom).state == "auto"
    await simulate_webhook(hass, webhook_id, FAKE_WEBHOOK)
    assert hass.states.get(climate_entity_livingroom).state == "heat"

    for entry in hass.config_entries.async_entries("netatmo"):
        await hass.config_entries.async_remove(entry.entry_id)

    await hass.async_block_till_done()
    assert len(hass.states.async_all()) == 0
    assert len(hass.config_entries.async_entries(DOMAIN)) == 0


async def test_no_deprecation_issue_on_setup(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    netatmo_auth: AsyncMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the automatic webhook lifecycle does not raise the deprecation issue."""
    with selected_platforms([Platform.CLIMATE]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert not issue_registry.async_get_issue(
        DOMAIN, "deprecated_service_register_webhook"
    )
    assert not issue_registry.async_get_issue(
        DOMAIN, "deprecated_service_unregister_webhook"
    )


@pytest.mark.parametrize(
    ("service", "expected_registered"),
    [
        pytest.param("register_webhook", True, id="register"),
        pytest.param("unregister_webhook", False, id="unregister"),
    ],
)
async def test_deprecated_webhook_service(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    netatmo_auth: AsyncMock,
    issue_registry: ir.IssueRegistry,
    service: str,
    expected_registered: bool,
) -> None:
    """Test the deprecated webhook actions still work and raise a repair issue."""
    with selected_platforms([Platform.CLIMATE]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        webhook_id = config_entry.data[CONF_WEBHOOK_ID]
        assert webhook_id in hass.data[webhook.DOMAIN]

        # register_webhook re-registers the already-active webhook without
        # raising; unregister_webhook tears it down.
        await hass.services.async_call(DOMAIN, service, blocking=True)

        assert (webhook_id in hass.data[webhook.DOMAIN]) is expected_registered

    assert issue_registry.async_get_issue(DOMAIN, f"deprecated_service_{service}")


@pytest.mark.parametrize("service", ["register_webhook", "unregister_webhook"])
async def test_deprecated_webhook_service_not_loaded(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    netatmo_auth: AsyncMock,
    service: str,
) -> None:
    """Test calling a webhook action without a loaded entry raises."""
    with selected_platforms([Platform.CLIMATE]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(config_entry.entry_id)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, service, blocking=True)


async def test_setup_without_https(
    hass: HomeAssistant, config_entry: MockConfigEntry, caplog: pytest.LogCaptureFixture
) -> None:
    """Test if set up with cloud link and without https."""
    hass.config.components.add("cloud")
    with (
        patch(
            "homeassistant.helpers.network.get_url",
            return_value="http://example.nabu.casa",
        ),
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url"
        ) as mock_async_generate_url,
    ):
        mock_auth.return_value.async_post_api_request.side_effect = partial(
            fake_post_request, hass
        )
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        mock_async_generate_url.return_value = "http://example.com"
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()
        mock_auth.assert_called_once()
        mock_async_generate_url.assert_called_once()

    assert "https and port 443 is required to register the webhook" in caplog.text


async def test_setup_with_cloud(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test if set up with active cloud subscription."""
    await mock_cloud(hass)
    await hass.async_block_till_done()

    with (
        patch("homeassistant.components.cloud.async_is_logged_in", return_value=True),
        patch.object(cloud, "async_is_connected", return_value=True),
        patch.object(cloud, "async_active_subscription", return_value=True),
        patch(
            "homeassistant.components.cloud.async_get_or_create_cloudhook",
            return_value="https://hooks.nabu.casa/ABCD",
        ) as fake_create_cloudhook,
        patch(
            "homeassistant.components.cloud.async_delete_cloudhook"
        ) as fake_delete_cloudhook,
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", []),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url",
        ),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = partial(
            fake_post_request, hass
        )
        await hass.config_entries.async_setup(config_entry.entry_id)
        assert cloud.async_active_subscription(hass) is True
        assert cloud.async_is_connected(hass) is True
        fake_create_cloudhook.assert_called_once()

        assert (
            hass.config_entries.async_entries("netatmo")[0].data["cloudhook_url"]
            == "https://hooks.nabu.casa/ABCD"
        )

        await hass.async_block_till_done()
        assert hass.config_entries.async_entries(DOMAIN)

        for entry in hass.config_entries.async_entries("netatmo"):
            await hass.config_entries.async_remove(entry.entry_id)
            fake_delete_cloudhook.assert_called_once()

        await hass.async_block_till_done()
        assert not hass.config_entries.async_entries(DOMAIN)


async def test_setup_with_cloudhook(hass: HomeAssistant) -> None:
    """Test if set up with active cloud subscription and cloud hook."""
    config_entry = MockConfigEntry(
        domain="netatmo",
        data={
            "auth_implementation": "cloud",
            "cloudhook_url": "https://hooks.nabu.casa/ABCD",
            "token": {
                "refresh_token": "mock-refresh-token",
                "access_token": "mock-access-token",
                "type": "Bearer",
                "expires_in": 60,
                "expires_at": time() + 1000,
                "scope": ALL_SCOPES,
            },
        },
    )
    config_entry.add_to_hass(hass)

    await mock_cloud(hass)
    await hass.async_block_till_done()

    with (
        patch("homeassistant.components.cloud.async_is_logged_in", return_value=True),
        patch("homeassistant.components.cloud.async_is_connected", return_value=True),
        patch.object(cloud, "async_active_subscription", return_value=True),
        patch(
            "homeassistant.components.cloud.async_get_or_create_cloudhook",
            return_value="https://hooks.nabu.casa/ABCD",
        ) as fake_create_cloudhook,
        patch(
            "homeassistant.components.cloud.async_delete_cloudhook"
        ) as fake_delete_cloudhook,
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", []),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url",
        ),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = partial(
            fake_post_request, hass
        )
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        assert cloud.async_active_subscription(hass) is True

        assert (
            hass.config_entries.async_entries("netatmo")[0].data["cloudhook_url"]
            == "https://hooks.nabu.casa/ABCD"
        )

        await hass.async_block_till_done()
        assert hass.config_entries.async_entries(DOMAIN)
        fake_create_cloudhook.assert_not_called()

        for config_entry in hass.config_entries.async_entries("netatmo"):
            await hass.config_entries.async_remove(config_entry.entry_id)
            fake_delete_cloudhook.assert_called_once()

        await hass.async_block_till_done()
        assert not hass.config_entries.async_entries(DOMAIN)


async def test_setup_component_with_delay(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test setup of the netatmo component with delayed startup."""
    hass.set_state(CoreState.not_running)

    with (
        patch(
            "pyatmo.AbstractAsyncAuth.async_addwebhook", side_effect=AsyncMock()
        ) as mock_addwebhook,
        patch(
            "pyatmo.AbstractAsyncAuth.async_dropwebhook", side_effect=AsyncMock()
        ) as mock_dropwebhook,
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ) as mock_impl,
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url"
        ) as mock_webhook,
        patch(
            "pyatmo.AbstractAsyncAuth.async_post_api_request",
            side_effect=partial(fake_post_request, hass),
        ) as mock_post_api_request,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", ["light"]),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

        assert mock_post_api_request.call_count == 7

        mock_impl.assert_called_once()
        mock_webhook.assert_not_called()

        await hass.async_start()
        await hass.async_block_till_done()
        mock_webhook.assert_called_once()

        # Fake webhook activation
        await simulate_webhook(
            hass, config_entry.data[CONF_WEBHOOK_ID], FAKE_WEBHOOK_ACTIVATION
        )
        await hass.async_block_till_done()

        mock_addwebhook.assert_called_once()
        mock_dropwebhook.assert_not_awaited()

        async_fire_time_changed(
            hass,
            dt_util.utcnow() + timedelta(seconds=60),
        )
        await hass.async_block_till_done()

        assert hass.config_entries.async_entries(DOMAIN)
        assert len(hass.states.async_all()) > 0

        await hass.async_stop()
        mock_dropwebhook.assert_called_once()


async def test_setup_component_string_token_scope_missing_some(
    hass: HomeAssistant,
) -> None:
    """Test a space-separated string token scope with too few scopes.

    The OAuth2 standard represents `scope` as a single space-separated
    string rather than a list; Netatmo's real API sends a list, but the
    string form must still be parsed correctly rather than iterated
    character by character. This grant overlaps the required scopes, so
    setup succeeds and a reauth flow is started to fill the gap.
    """
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "auth_implementation": "cloud",
            "token": {
                "refresh_token": "mock-refresh-token",
                "access_token": "mock-access-token",
                "type": "Bearer",
                "expires_in": 60,
                "expires_at": time() + 1000,
                "scope": "read_smokedetector read_thermostat write_thermostat",
            },
        },
        options={},
    )
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth",
        ) as mock_auth,
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ) as mock_impl,
        patch("homeassistant.components.netatmo.webhook.webhook_generate_url"),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = partial(
            fake_post_request, hass
        )
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        assert await hass.config_entries.async_setup(config_entry.entry_id)

    await hass.async_block_till_done()

    mock_auth.assert_called_once()
    mock_impl.assert_called_once()

    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.config_entries.async_entries(DOMAIN)

    # Test a reauth flow is initiated to fill the scope gap
    assert len(list(config_entry.async_get_active_flows(hass, {"reauth"}))) == 1

    for config_entry in hass.config_entries.async_entries(DOMAIN):
        await hass.config_entries.async_remove(config_entry.entry_id)


async def test_setup_component_string_token_scope_no_overlap(
    hass: HomeAssistant,
) -> None:
    """Test a space-separated string token scope sharing no required scope.

    Parsed character by character, any string would overlap the required
    scopes and reach the partial-grant path, so this pins the hard failure
    for the string form.
    """
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "auth_implementation": "cloud",
            "token": {
                "refresh_token": "mock-refresh-token",
                "access_token": "mock-access-token",
                "type": "Bearer",
                "expires_in": 60,
                "expires_at": time() + 1000,
                "scope": "read_nothing write_nothing",
            },
        },
        options={},
    )
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth",
        ),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
        patch("homeassistant.components.netatmo.webhook.webhook_generate_url"),
    ):
        assert not await hass.config_entries.async_setup(config_entry.entry_id)

    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR

    for config_entry in hass.config_entries.async_entries(DOMAIN):
        await hass.config_entries.async_remove(config_entry.entry_id)


async def test_setup_component_missing_optional_scopes(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    netatmo_auth: AsyncMock,
) -> None:
    """Test setup succeeds and starts a reauth flow for missing scopes.

    A partial scope grant (some but not all requested scopes approved) must
    not block setup - some Netatmo apps never get every requested scope
    approved, so a strict full-coverage check would put a legitimately
    reduced grant into a permanent reauth loop. Instead, setup succeeds
    with the reduced grant and a reauth flow is started automatically so
    the account can be re-linked to pick up the missing scopes.
    """
    token_scopes = sorted(set(ALL_SCOPES) - {"read_station"})
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            **config_entry.data,
            "token": {**config_entry.data["token"], "scope": token_scopes},
        },
    )

    with selected_platforms([Platform.COVER]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    active_flows = list(config_entry.async_get_active_flows(hass, {"reauth"}))
    assert len(active_flows) == 1

    # Dismiss the flow, as if the user closed it without completing it.
    hass.config_entries.flow.async_abort(active_flows[0]["flow_id"])

    # Re-linking with the full scope grant does not start another reauth flow.
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            **config_entry.data,
            "token": {**config_entry.data["token"], "scope": ALL_SCOPES},
        },
    )
    with selected_platforms([Platform.COVER]):
        await hass.config_entries.async_reload(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert not list(config_entry.async_get_active_flows(hass, {"reauth"}))


async def test_setup_component_missing_optional_scopes_reauth_not_duplicated(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    netatmo_auth: AsyncMock,
) -> None:
    """Test that an unresolved scope gap does not duplicate the reauth flow.

    entry.async_start_reauth is a no-op while a matching reauth flow is
    already in progress for the entry. A reload with the same reduced grant,
    while that first flow is still open, must not spawn a second one
    alongside it.
    """
    token_scopes = sorted(set(ALL_SCOPES) - {"read_station"})
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            **config_entry.data,
            "token": {**config_entry.data["token"], "scope": token_scopes},
        },
    )

    with selected_platforms([Platform.COVER]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert len(list(config_entry.async_get_active_flows(hass, {"reauth"}))) == 1

    # Reload with the same reduced grant and the first flow still open.
    with selected_platforms([Platform.COVER]):
        await hass.config_entries.async_reload(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert len(list(config_entry.async_get_active_flows(hass, {"reauth"}))) == 1


async def test_setup_component_invalid_token(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test handling of invalid token."""

    async def fake_ensure_valid_token(*args, **kwargs):
        raise OAuth2TokenRequestReauthError(
            request_info=aiohttp.client.RequestInfo(
                url="http://example.com",
                method="GET",
                headers={},
                real_url="http://example.com",
            ),
            status=400,
            history=(),
            domain="netatmo",
        )

    with (
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth",
        ) as mock_auth,
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ) as mock_impl,
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url"
        ) as mock_webhook,
        patch("homeassistant.components.netatmo.OAuth2Session") as mock_session,
    ):
        mock_auth.return_value.async_post_api_request.side_effect = partial(
            fake_post_request, hass
        )
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        mock_session.return_value.async_ensure_token_valid.side_effect = (
            fake_ensure_valid_token
        )
        assert not await hass.config_entries.async_setup(config_entry.entry_id)

    await hass.async_block_till_done()

    mock_auth.assert_not_called()
    mock_impl.assert_called_once()
    mock_webhook.assert_not_called()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert hass.config_entries.async_entries(DOMAIN)

    # Test a reauth flow is initiated
    assert len(list(config_entry.async_get_active_flows(hass, {"reauth"}))) == 1

    for entry in hass.config_entries.async_entries("netatmo"):
        await hass.config_entries.async_remove(entry.entry_id)


async def test_devices(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    netatmo_auth: AsyncMock,
) -> None:
    """Test devices are registered."""
    with selected_platforms(
        [
            Platform.CAMERA,
            Platform.CLIMATE,
            Platform.COVER,
            Platform.LIGHT,
            Platform.SELECT,
            Platform.SENSOR,
            Platform.SWITCH,
        ]
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

    device_entries = dr.async_entries_for_config_entry(
        device_registry, config_entry.entry_id
    )

    assert device_entries

    for device_entry in device_entries:
        identifier = list(device_entry.identifiers)[0]
        assert device_entry == snapshot(name=f"{identifier[0]}-{identifier[1]}")


async def test_home_devices_registered(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    netatmo_auth: AsyncMock,
) -> None:
    """Test a device is registered for every home, without the select platform."""
    with selected_platforms([Platform.CLIMATE]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

    home_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, HOME_ID), config_entry.entry_id
    )
    assert home_device is not None
    assert home_device.name == "MYHOME"
    assert home_device.manufacturer == "Netatmo"
    assert home_device.model == "Home"
    assert home_device.configuration_url == "https://home.netatmo.com/control"
    assert config_entry.runtime_data.parent_device_ids[HOME_ID] == home_device.id

    # A home with no rooms and no modules still gets a device
    empty_home_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "91763b24c43d3e344f424e8c"), config_entry.entry_id
    )
    assert empty_home_device is not None
    assert empty_home_device.name == "Unknown"


@contextmanager
def modified_homesdata(
    hass: HomeAssistant, modify: Callable[[dict[str, Any]], None]
) -> Iterator[None]:
    """Patch the API so /homesdata reports a modified topology.

    `modify` is handed MYHOME's modules keyed by id.
    """

    def modifier(payload: dict[str, Any]) -> None:
        body = payload.get("body")
        if not isinstance(body, dict):
            return
        for home in body.get("homes", []):
            if home["id"] == HOME_ID:
                modify({module["id"]: module for module in home["modules"]})

    async def fake_post(*args: Any, **kwargs: Any):
        return await fake_post_request(hass, *args, msg_callback=modifier, **kwargs)

    with patch(
        "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
    ) as mock_auth:
        mock_auth.return_value.async_post_api_request.side_effect = fake_post
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        yield


async def test_bridge_devices_registered(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    netatmo_auth: AsyncMock,
) -> None:
    """Test a device is registered for a gateway that has no entities."""
    with selected_platforms([Platform.CLIMATE]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

    relay = device_registry.async_get_device_by_identifier(
        (DOMAIN, "12:34:56:00:fa:d0"), config_entry.entry_id
    )
    assert relay is not None
    assert relay.name == "Thermostat"
    assert relay.manufacturer == "Netatmo"
    assert relay.model == "Smart Thermostat Gateway"

    home_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, HOME_ID), config_entry.entry_id
    )
    assert home_device is not None
    assert relay.via_device_id == home_device.id


async def test_module_links_to_its_bridge(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    netatmo_auth: AsyncMock,
) -> None:
    """Test a module is linked to its gateway rather than to its home."""
    with selected_platforms([Platform.CLIMATE, Platform.COVER, Platform.SENSOR]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

    gateway = device_registry.async_get_device_by_identifier(
        (DOMAIN, "12:34:56:30:d5:d4"), config_entry.entry_id
    )
    assert gateway is not None

    blinds = device_registry.async_get_device_by_identifier(
        (DOMAIN, "0009999992"), config_entry.entry_id
    )
    assert blinds is not None
    assert blinds.via_device_id == gateway.id

    # "Garden" is reached only through its own `bridge`; its station does not
    # list it as a bridged module
    station = device_registry.async_get_device_by_identifier(
        (DOMAIN, "12:34:56:80:bb:26"), config_entry.entry_id
    )
    assert station is not None

    garden = device_registry.async_get_device_by_identifier(
        (DOMAIN, "12:34:56:03:1b:e4"), config_entry.entry_id
    )
    assert garden is not None
    assert garden.via_device_id == station.id

    home_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, HOME_ID), config_entry.entry_id
    )
    assert home_device is not None
    assert station.via_device_id == home_device.id

    # Rooms keep linking to the home
    livingroom = device_registry.async_get_device_by_identifier(
        (DOMAIN, "2746182631"), config_entry.entry_id
    )
    assert livingroom is not None
    assert livingroom.via_device_id == home_device.id


async def test_nested_bridges(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
) -> None:
    """Test a gateway that itself reports through another gateway."""

    def bridge_the_relay(modules: dict[str, Any]) -> None:
        modules["12:34:56:00:fa:d0"]["bridge"] = "12:34:56:80:60:40"

    with (
        modified_homesdata(hass, bridge_the_relay),
        selected_platforms([Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

    relay = device_registry.async_get_device_by_identifier(
        (DOMAIN, "12:34:56:00:fa:d0"), config_entry.entry_id
    )
    assert relay is not None
    gateway = device_registry.async_get_device_by_identifier(
        (DOMAIN, "12:34:56:80:60:40"), config_entry.entry_id
    )
    assert gateway is not None

    assert relay.via_device_id == gateway.id


async def test_conflicting_claims_resolve_to_the_bridge(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
) -> None:
    """Test a child claimed by two parents keeps the one its bridge names."""

    def claim_the_blinds(modules: dict[str, Any]) -> None:
        camera = modules["12:34:56:00:f1:62"]
        camera["modules_bridged"] = [*camera["modules_bridged"], "0009999992"]

    with (
        modified_homesdata(hass, claim_the_blinds),
        selected_platforms([Platform.COVER]),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

    blinds = device_registry.async_get_device_by_identifier(
        (DOMAIN, "0009999992"), config_entry.entry_id
    )
    assert blinds is not None
    # The blinds name the iDiamant gateway as their bridge, so the camera loses
    gateway = device_registry.async_get_device_by_identifier(
        (DOMAIN, "12:34:56:30:d5:d4"), config_entry.entry_id
    )
    assert gateway is not None
    assert blinds.via_device_id == gateway.id


async def test_conflicting_claims_without_a_bridge(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
) -> None:
    """Test a child that names no bridge stays with its first claimant."""

    def claim_the_bridgeless_blinds(modules: dict[str, Any]) -> None:
        del modules["0009999992"]["bridge"]
        camera = modules["12:34:56:00:f1:62"]
        camera["modules_bridged"] = [*camera["modules_bridged"], "0009999992"]

    with (
        modified_homesdata(hass, claim_the_bridgeless_blinds),
        selected_platforms([Platform.COVER]),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

    blinds = device_registry.async_get_device_by_identifier(
        (DOMAIN, "0009999992"), config_entry.entry_id
    )
    assert blinds is not None
    # The camera is listed before the iDiamant gateway in the API response
    camera = device_registry.async_get_device_by_identifier(
        (DOMAIN, "12:34:56:00:f1:62"), config_entry.entry_id
    )
    assert camera is not None
    assert blinds.via_device_id == camera.id


async def test_device_hierarchy(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    netatmo_auth: AsyncMock,
) -> None:
    """Test every device is linked to the device it reports through."""
    with selected_platforms(
        [
            Platform.CAMERA,
            Platform.CLIMATE,
            Platform.COVER,
            Platform.LIGHT,
            Platform.SELECT,
            Platform.SENSOR,
            Platform.SWITCH,
        ]
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

    device_entries = dr.async_entries_for_config_entry(
        device_registry, config_entry.entry_id
    )
    netatmo_ids = {
        device.id: next(
            identifier[1]
            for identifier in device.identifiers
            if identifier[0] == DOMAIN
        )
        for device in device_entries
    }
    hierarchy = {
        netatmo_ids[device.id]: netatmo_ids.get(device.via_device_id)
        for device in device_entries
    }

    assert dict(sorted(hierarchy.items())) == snapshot


async def test_disabled_home_is_not_polled(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    netatmo_auth: AsyncMock,
) -> None:
    """Test a home whose device is disabled is not set up or polled."""
    device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, HOME_ID)},
        disabled_by=dr.DeviceEntryDisabler.USER,
    )

    with selected_platforms([Platform.CLIMATE]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

    data_handler = config_entry.runtime_data
    assert HOME_ID not in data_handler.account.homes
    assert f"home-{HOME_ID}" not in data_handler.publisher
    assert hass.states.get("climate.livingroom_livingroom") is None


async def test_disabled_home_keeps_its_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    netatmo_auth: AsyncMock,
) -> None:
    """Test a disabled home keeps a device so it can be re-enabled."""
    assert await async_setup_component(hass, "config", {})

    device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, HOME_ID)},
        disabled_by=dr.DeviceEntryDisabler.USER,
    )

    with selected_platforms([Platform.CLIMATE]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

    home_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, HOME_ID), config_entry.entry_id
    )
    assert home_device is not None
    assert home_device.name == "MYHOME"
    assert home_device.model == "Home"
    assert home_device.disabled_by is dr.DeviceEntryDisabler.USER

    # A disabled home is still live, so its device must not be removable
    client = await hass_ws_client(hass)
    response = await client.remove_device(home_device.id)
    assert not response["success"]


async def test_disabled_home_disables_its_devices(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    config_entry: MockConfigEntry,
    netatmo_auth: AsyncMock,
) -> None:
    """Test a disabled home disables its devices without touching manual choices."""
    with selected_platforms([Platform.CLIMATE, Platform.COVER]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

        blinds = device_registry.async_get_device_by_identifier(
            (DOMAIN, "0009999992"), config_entry.entry_id
        )
        assert blinds is not None
        # A device the user disabled by hand, which must survive a home toggle
        device_registry.async_update_device(
            blinds.id, disabled_by=dr.DeviceEntryDisabler.USER
        )

        livingroom = device_registry.async_get_device_by_identifier(
            (DOMAIN, "2746182631"), config_entry.entry_id
        )
        assert livingroom is not None
        assert livingroom.disabled_by is None

        # A grandchild, as a gateway will produce once bridge nesting lands.
        # Without this the recursive walk is never exercised and would regress
        # silently.
        grandchild = device_registry.async_get_or_create(
            config_entry_id=config_entry.entry_id,
            identifiers={(DOMAIN, "grandchild-module-id")},
            via_device_id=livingroom.id,
        )

        home_device = device_registry.async_get_device_by_identifier(
            (DOMAIN, HOME_ID), config_entry.entry_id
        )
        assert home_device is not None
        device_registry.async_update_device(
            home_device.id, disabled_by=dr.DeviceEntryDisabler.USER
        )
        await hass.async_block_till_done()

        livingroom = device_registry.async_get_device_by_identifier(
            (DOMAIN, "2746182631"), config_entry.entry_id
        )
        assert livingroom.disabled_by is dr.DeviceEntryDisabler.INTEGRATION
        entity = entity_registry.async_get("climate.livingroom_livingroom")
        assert entity.disabled_by is er.RegistryEntryDisabler.DEVICE

        # The walk reaches a grandchild, not just direct children
        assert (
            device_registry.async_get(grandchild.id).disabled_by
            is dr.DeviceEntryDisabler.INTEGRATION
        )

        # Re-enabling restores what we disabled, and only what we disabled
        device_registry.async_update_device(home_device.id, disabled_by=None)
        await hass.async_block_till_done()

        livingroom = device_registry.async_get_device_by_identifier(
            (DOMAIN, "2746182631"), config_entry.entry_id
        )
        assert livingroom.disabled_by is None
        entity = entity_registry.async_get("climate.livingroom_livingroom")
        assert entity.disabled_by is None

        blinds = device_registry.async_get_device_by_identifier(
            (DOMAIN, "0009999992"), config_entry.entry_id
        )
        assert blinds.disabled_by is dr.DeviceEntryDisabler.USER

        assert device_registry.async_get(grandchild.id).disabled_by is None


async def test_device_remove_devices(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    config_entry: MockConfigEntry,
    netatmo_auth: AsyncMock,
) -> None:
    """Test we can only remove a device that no longer exists."""

    assert await async_setup_component(hass, "config", {})

    # The sensor platform is what gives account-owned air care modules a device
    with selected_platforms([Platform.CLIMATE, Platform.SENSOR]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

    climate_entity_livingroom = "climate.livingroom_livingroom"
    entity = entity_registry.async_get(climate_entity_livingroom)

    device_entry = device_registry.async_get(entity.device_id)
    client = await hass_ws_client(hass)
    response = await client.remove_device(device_entry.id)
    assert not response["success"]

    home_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, HOME_ID), config_entry.entry_id
    )
    assert home_device is not None
    response = await client.remove_device(home_device.id)
    assert not response["success"]

    # Air care modules belong to the account rather than to a home
    air_care_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "12:34:56:25:cf:a8"), config_entry.entry_id
    )
    assert air_care_device is not None
    response = await client.remove_device(air_care_device.id)
    assert not response["success"]

    dead_device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, "remove-device-id")},
    )
    response = await client.remove_device(dead_device_entry.id)
    assert response["success"]


async def test_disabled_home_keeps_its_descendants(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    netatmo_auth: AsyncMock,
) -> None:
    """Test a disabled home's rooms and modules cannot be removed."""
    assert await async_setup_component(hass, "config", {})

    with selected_platforms([Platform.CLIMATE]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

        livingroom = device_registry.async_get_device_by_identifier(
            (DOMAIN, "2746182631"), config_entry.entry_id
        )
        assert livingroom is not None

        home_device = device_registry.async_get_device_by_identifier(
            (DOMAIN, HOME_ID), config_entry.entry_id
        )
        assert home_device is not None
        device_registry.async_update_device(
            home_device.id, disabled_by=dr.DeviceEntryDisabler.USER
        )
        await hass.async_block_till_done()

    # The room is absent from the account now, but its device is still live
    client = await hass_ws_client(hass)
    response = await client.remove_device(livingroom.id)
    assert not response["success"]

    # A hand-disabled device keeps USER, so only the walk up to the home finds it
    device_registry.async_update_device(
        livingroom.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    response = await client.remove_device(livingroom.id)
    assert not response["success"]


async def test_oauth_implementation_not_available(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test that unavailable OAuth implementation raises ConfigEntryNotReady."""
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.netatmo.async_get_config_entry_implementation",
        side_effect=ImplementationUnavailableError,
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("platform", "entity_id", "module_id", "initial_state"),
    [
        pytest.param(
            "switch", "switch.prise", "12:34:56:80:00:12:ac:f2", "on", id="switch"
        ),
        pytest.param(
            "cover", "cover.entrance_blinds", "0009999992", "closed", id="cover"
        ),
        pytest.param(
            "fan",
            "fan.centralized_ventilation_controler",
            "12:34:56:00:01:01:01:b1",
            "on",
            id="fan",
        ),
        pytest.param(
            "light",
            "light.unknown_00_11_22_33_00_11_45_fe",
            "00:11:22:33:00:11:45:fe",
            "off",
            id="light",
        ),
        pytest.param(
            "button",
            "button.entrance_blinds_preferred_position",
            "0009999992",
            STATE_UNKNOWN,
            id="button",
        ),
    ],
)
async def test_entity_unavailable_when_device_unreachable(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    platform: str,
    entity_id: str,
    module_id: str,
    initial_state: str,
) -> None:
    """Test that entities become unavailable when their device is unreachable."""
    reachable = True

    def set_reachable(payload: dict) -> None:
        home = payload.get("body", {}).get("home")
        if not isinstance(home, dict):
            return
        for module in home.get("modules", []):
            if module.get("id") == module_id:
                module["reachable"] = reachable

    async def fake_post(*args: Any, **kwargs: Any):
        return await fake_post_request(
            hass, *args, msg_callback=set_reachable, **kwargs
        )

    with (
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", [platform]),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
            return_value=AsyncMock(),
        ),
        patch("homeassistant.components.netatmo.webhook.webhook_generate_url"),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = fake_post
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == initial_state

    reachable = False
    for _ in range(11):
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE


async def _setup_switch_platform(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    fake_post: Callable[..., Coroutine[Any, Any, Any]],
) -> None:
    """Set up the switch platform with a custom API request side effect."""
    with (
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch(
            "homeassistant.components.netatmo.coordinator.PLATFORMS", [Platform.SWITCH]
        ),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
            return_value=AsyncMock(),
        ),
        patch("homeassistant.components.netatmo.webhook.webhook_generate_url"),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = fake_post
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.parametrize(
    "failure_script",
    [
        pytest.param((True,), id="single_error"),
        pytest.param((True, True), id="errors_within_tolerance"),
        pytest.param(
            (True, True, False, True, True), id="error_count_reset_by_success"
        ),
    ],
)
async def test_entity_stays_available_through_tolerated_errors(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    failure_script: tuple[bool, ...],
) -> None:
    """Test that entities do not flicker when up to two updates in a row fail."""
    # Scripted per home status request of the switch's home, so that the number
    # of consecutive errors does not depend on when the updates happen to run
    script: Iterator[bool] = iter(())
    failures = 0

    async def fake_post(*args: Any, **kwargs: Any):
        nonlocal failures
        if (
            kwargs.get("endpoint", "").endswith("homestatus")
            and kwargs.get("params", {}).get("home_id") == HOME_ID
            and next(script, False)
        ):
            failures += 1
            raise TimeoutError
        return await fake_post_request(hass, *args, **kwargs)

    await _setup_switch_platform(hass, config_entry, fake_post)

    assert hass.states.get(SWITCH_ENTITY_ID).state == STATE_ON

    # Collect every state the entity takes on from here, so that a tolerated
    # error cannot go unnoticed by recovering before the final assertion
    state_changes = async_capture_events(hass, EVENT_STATE_CHANGED)

    script = iter(failure_script)
    for _ in range(SCHEDULED_UPDATES):
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert failures == sum(failure_script)
    assert not [
        event for event in state_changes if event.data["entity_id"] == SWITCH_ENTITY_ID
    ]


@pytest.mark.parametrize(
    "error",
    [TimeoutError, pyatmo.ApiError, aiohttp.ServerDisconnectedError],
    ids=["timeout", "api_error", "server_disconnected"],
)
async def test_entity_unavailable_after_three_failed_updates(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    error: type[Exception],
) -> None:
    """Test that entities go unavailable once three updates in a row fail."""
    failing = False
    failures = 0

    async def fake_post(*args: Any, **kwargs: Any):
        nonlocal failures
        if (
            failing
            and kwargs.get("endpoint", "").endswith("homestatus")
            and kwargs.get("params", {}).get("home_id") == HOME_ID
        ):
            failures += 1
            raise error
        return await fake_post_request(hass, *args, **kwargs)

    await _setup_switch_platform(hass, config_entry, fake_post)

    assert hass.states.get(SWITCH_ENTITY_ID).state == STATE_ON

    failing = True
    for _ in range(SCHEDULED_UPDATES):
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert failures >= 3
    assert hass.states.get(SWITCH_ENTITY_ID).state == STATE_UNAVAILABLE


async def test_failed_updates_are_retried_with_escalating_backoff(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a failing home is retried promptly at first, then less often."""
    failing = False
    request_times: list[float] = []

    async def fake_post(*args: Any, **kwargs: Any):
        if (
            failing
            and kwargs.get("endpoint", "").endswith("homestatus")
            and kwargs.get("params", {}).get("home_id") == HOME_ID
        ):
            request_times.append(time())
            raise TimeoutError
        return await fake_post_request(hass, *args, **kwargs)

    with patch.object(coordinator, "MAX_ERROR_BACKOFF", 4 * HOME_POLL_INTERVAL):
        await _setup_switch_platform(hass, config_entry, fake_post)

        failing = True
        for _ in range(SCHEDULED_UPDATES):
            freezer.tick(timedelta(seconds=30))
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)

    gaps = [round(later - earlier) for earlier, later in pairwise(request_times)]

    # The first retry comes at the regular poll interval (rounded up to the next
    # scheduled update), the delay then doubles per consecutive error until the
    # patched cap of 600s is reached
    assert gaps == [180, 300, 600, 600]


async def test_log_when_unavailable(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that unavailability and recovery are each logged exactly once."""
    with (
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
            return_value=AsyncMock(),
        ),
        patch("homeassistant.components.netatmo.webhook.webhook_generate_url"),
    ):
        post_request = mock_auth.return_value.async_post_api_request
        post_request.side_effect = partial(fake_post_request, hass)
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    data_handler = config_entry.runtime_data

    with caplog.at_level(
        logging.INFO, logger="homeassistant.components.netatmo.coordinator"
    ):
        post_request.side_effect = pyatmo.ApiError("boom")
        await data_handler.async_fetch_data(ACCOUNT)
        await data_handler.async_fetch_data(ACCOUNT)

        assert caplog.text.count("Error while fetching") == 1

        post_request.side_effect = partial(fake_post_request, hass)
        await data_handler.async_fetch_data(ACCOUNT)
        await data_handler.async_fetch_data(ACCOUNT)

        assert caplog.text.count("recovered") == 1


@pytest.mark.parametrize(
    "error",
    [TimeoutError, pyatmo.ApiError],
    ids=["timeout", "api_error"],
)
async def test_setup_retried_when_homes_cannot_be_fetched(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    error: type[Exception],
) -> None:
    """Test that setup is retried until the homes can be fetched."""
    failing = True

    async def fake_post(*args: Any, **kwargs: Any):
        if failing and kwargs.get("endpoint", "").endswith("homesdata"):
            raise error
        return await fake_post_request(hass, *args, **kwargs)

    with (
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch(
            "homeassistant.components.netatmo.coordinator.PLATFORMS", [Platform.SWITCH]
        ),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
            return_value=AsyncMock(),
        ),
        patch("homeassistant.components.netatmo.webhook.webhook_generate_url"),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = fake_post
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        assert config_entry.state is ConfigEntryState.SETUP_RETRY
        assert hass.states.get(SWITCH_ENTITY_ID) is None

        failing = False
        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(SWITCH_ENTITY_ID).state == STATE_ON


async def test_setup_without_homes(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test that an account without homes still loads, as a retry cannot help."""

    def remove_homes(payload: dict) -> None:
        if isinstance(payload.get("body", {}).get("homes"), list):
            payload["body"]["homes"] = []

    async def fake_post(*args: Any, **kwargs: Any):
        return await fake_post_request(hass, *args, msg_callback=remove_homes, **kwargs)

    await _setup_switch_platform(hass, config_entry, fake_post)

    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(SWITCH_ENTITY_ID) is None


@contextmanager
def _cloud_subscribed(hass: HomeAssistant) -> Iterator[None]:
    """Make netatmo's webhook setup take the cloud-subscribed path.

    Needed so the config entry gets a CONF_CLOUDHOOK_URL, the same way a real
    cloud-based install does when it registers its webhook.
    """
    with (
        patch.object(cloud, "async_active_subscription", return_value=True),
        patch.object(cloud, "async_is_connected", return_value=True),
        patch(
            "homeassistant.components.cloud.async_get_or_create_cloudhook",
            return_value="https://hooks.nabu.casa/ABCD",
        ),
    ):
        yield


@pytest.mark.parametrize(
    "reconnect_after",
    [
        pytest.param(TEST_RETRY_DELAY // 3, id="reconnect_inside_the_retry_window"),
        # The reconnect cannot cancel a retry that already ran, and must not
        # register on top of what that retry already registered
        pytest.param(TEST_RETRY_DELAY * 2, id="retry_fires_before_the_reconnect"),
    ],
)
async def test_a_cloud_reconnect_registers_the_webhook_once(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    reconnect_after: int,
) -> None:
    """Test that a disconnect and reconnect never registers the webhook twice."""
    with (
        _patched_retry_delays(),
        _cloud_subscribed(hass),
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", []),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
        # Spy, not a stub: the real one is what raises on a double registration
        patch(
            "homeassistant.components.netatmo.webhook.webhook_register",
            side_effect=webhook.async_register,
        ) as mock_register,
    ):
        mock_auth.return_value.async_post_api_request.side_effect = partial(
            fake_post_request, hass
        )
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        mock_register.reset_mock()

        async_dispatcher_send(
            hass,
            SIGNAL_CLOUD_CONNECTION_STATE,
            cloud.CloudConnectionState.CLOUD_DISCONNECTED,
        )
        await hass.async_block_till_done()

        freezer.tick(timedelta(seconds=reconnect_after))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        async_dispatcher_send(
            hass,
            SIGNAL_CLOUD_CONNECTION_STATE,
            cloud.CloudConnectionState.CLOUD_CONNECTED,
        )
        await hass.async_block_till_done()

        # Long enough for a retry the reconnect should have cancelled to fire
        freezer.tick(timedelta(seconds=TEST_RETRY_DELAY * 2))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert mock_register.call_count == 1


async def test_a_failed_registration_keeps_the_local_handler(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test that a registration error does not drop a path that may still deliver."""
    with (
        _cloud_subscribed(hass),
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", []),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.netatmo.webhook.webhook_unregister",
            side_effect=webhook.async_unregister,
        ) as mock_unregister,
    ):
        mock_auth.return_value.async_post_api_request.side_effect = partial(
            fake_post_request, hass
        )
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        # The listing step fails, so pyatmo cannot tell whether a registration is live
        mock_auth.return_value.async_addwebhook = AsyncMock(
            side_effect=pyatmo.ApiError("Webhook listing timed out")
        )

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    # Only the idempotent drop that precedes registering
    assert mock_unregister.call_count == 1


async def test_a_second_disconnect_replaces_the_pending_retry(
    hass: HomeAssistant, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Test that overlapping disconnects cannot arm two re-registrations."""
    with (
        _patched_retry_delays(),
        _cloud_subscribed(hass),
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", []),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = partial(
            fake_post_request, hass
        )
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        # A registration that never settles, so that a retry which fires cannot
        # be waved through by the already-registered guard - every armed retry
        # then shows up as one more call
        mock_auth.return_value.async_addwebhook = AsyncMock(
            side_effect=pyatmo.ApiError("Webhook listing timed out")
        )

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        mock_auth.return_value.async_addwebhook.reset_mock()

        # Staggered, so two armed retries would come due at different times
        for _ in range(2):
            async_dispatcher_send(
                hass,
                SIGNAL_CLOUD_CONNECTION_STATE,
                cloud.CloudConnectionState.CLOUD_DISCONNECTED,
            )
            await hass.async_block_till_done()

            freezer.tick(timedelta(seconds=TEST_RETRY_DELAY // 3))
            async_fire_time_changed(hass)
            await hass.async_block_till_done()

        # Past the deadline of the retry armed last, and of the one it replaced,
        # but short of the deadline the retry that fires arms next
        freezer.tick(timedelta(seconds=TEST_RETRY_DELAY))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert mock_auth.return_value.async_addwebhook.call_count == 1


async def test_repeated_registrations_add_one_shutdown_listener(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test that reconnect cycles do not stack webhook teardown at shutdown."""
    with (
        _cloud_subscribed(hass),
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", []),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = partial(
            fake_post_request, hass
        )
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()

        before_setup = hass.bus.async_listeners().get(EVENT_HOMEASSISTANT_STOP, 0)

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        # Asserted, not just recorded: without it every count below is satisfied
        # by a teardown listener that was never registered at all
        after_setup = hass.bus.async_listeners().get(EVENT_HOMEASSISTANT_STOP, 0)
        assert after_setup == before_setup + 1

        for _ in range(3):
            async_dispatcher_send(
                hass,
                SIGNAL_CLOUD_CONNECTION_STATE,
                cloud.CloudConnectionState.CLOUD_DISCONNECTED,
            )
            await hass.async_block_till_done()
            async_dispatcher_send(
                hass,
                SIGNAL_CLOUD_CONNECTION_STATE,
                cloud.CloudConnectionState.CLOUD_CONNECTED,
            )
            await hass.async_block_till_done()

    assert hass.bus.async_listeners().get(EVENT_HOMEASSISTANT_STOP, 0) == after_setup


async def test_a_shutdown_drops_the_webhook_once(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test that a stop the cloud also reports as a disconnect drops once."""
    with (
        _cloud_subscribed(hass),
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", []),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = partial(
            fake_post_request, hass
        )
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        # Both fire on a real shutdown, within milliseconds of each other
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        async_dispatcher_send(
            hass,
            SIGNAL_CLOUD_CONNECTION_STATE,
            cloud.CloudConnectionState.CLOUD_DISCONNECTED,
        )
        await hass.async_block_till_done()

    assert mock_auth.return_value.async_dropwebhook.call_count == 1
    assert config_entry.runtime_data.webhook_registered is False


async def test_a_failed_registration_is_still_dropped_at_shutdown(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test that a registration that errored is not assumed to be absent."""
    with (
        _cloud_subscribed(hass),
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", []),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = partial(
            fake_post_request, hass
        )
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        # Netatmo may have taken the registration before the response went missing
        mock_auth.return_value.async_addwebhook = AsyncMock(
            side_effect=TimeoutError("Response never arrived")
        )

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()

    mock_auth.return_value.async_dropwebhook.assert_called_once()


async def test_an_unloaded_entry_cancels_a_pending_registration(
    hass: HomeAssistant, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Test that a retry armed without a cloud subscription dies with the entry."""
    with (
        _patched_retry_delays(),
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", []),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url",
            return_value="https://example.com/api/webhook/ABCD",
        ) as mock_generate_url,
    ):
        mock_auth.return_value.async_post_api_request.side_effect = partial(
            fake_post_request, hass
        )
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_addwebhook = AsyncMock(
            side_effect=pyatmo.ApiError("Webhook listing timed out")
        )

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        # The failure armed a retry, which the unload below has to take with it
        assert mock_auth.return_value.async_addwebhook.call_count == 1

        assert await hass.config_entries.async_unload(config_entry.entry_id)
        await hass.async_block_till_done()

        freezer.tick(timedelta(seconds=TEST_RETRY_DELAY * 2))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    # Counted before the entry is touched, so a retry that fires is seen even
    # though it dies on the runtime data the unload took away
    assert mock_generate_url.call_count == 1


async def test_a_failed_registration_is_retried_with_backoff(
    hass: HomeAssistant, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Test that a webhook the API refused is registered once it stops refusing."""
    with (
        _patched_retry_delays(),
        _cloud_subscribed(hass),
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", []),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = partial(
            fake_post_request, hass
        )
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_addwebhook = AsyncMock(
            side_effect=pyatmo.ApiError("Webhook listing timed out")
        )

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        assert mock_auth.return_value.async_addwebhook.call_count == 1

        first, second = _attempt_delays(2)

        # Nothing is attempted before the first delay elapses
        freezer.tick(timedelta(seconds=first - 1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert mock_auth.return_value.async_addwebhook.call_count == 1

        freezer.tick(timedelta(seconds=2))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert mock_auth.return_value.async_addwebhook.call_count == 2

        # The delay doubled, so half of it is not enough for a third
        freezer.tick(timedelta(seconds=second // 2 + 1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert mock_auth.return_value.async_addwebhook.call_count == 2

        mock_auth.return_value.async_addwebhook.side_effect = None

        # The other half crosses it
        freezer.tick(timedelta(seconds=second // 2 + 1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert mock_auth.return_value.async_addwebhook.call_count == 3

        # Registered, so the loop stops
        freezer.tick(timedelta(seconds=TEST_MAX_RETRY_DELAY))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert mock_auth.return_value.async_addwebhook.call_count == 3


async def test_a_webhook_url_that_cannot_work_is_not_retried(
    hass: HomeAssistant, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Test that a cloud install without https gives up instead of looping."""
    with (
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", []),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url",
            return_value="http://example.com",
        ) as mock_generate_url,
    ):
        mock_auth.return_value.async_post_api_request.side_effect = partial(
            fake_post_request, hass
        )
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        freezer.tick(timedelta(seconds=3600))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    mock_auth.return_value.async_addwebhook.assert_not_called()
    # The bail happens before async_addwebhook, so only the URL build shows a retry
    mock_generate_url.assert_called_once()


async def test_the_loop_registers_when_the_reconnect_goes_unnoticed(
    hass: HomeAssistant, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Test that recovery does not depend on the cloud connection event arriving."""
    connected = True

    def is_connected(_: HomeAssistant) -> bool:
        return connected

    with (
        _patched_retry_delays(),
        _cloud_subscribed(hass),
        patch.object(cloud, "async_is_connected", is_connected),
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", []),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = partial(
            fake_post_request, hass
        )
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        mock_auth.return_value.async_addwebhook.reset_mock()

        connected = False
        async_dispatcher_send(
            hass,
            SIGNAL_CLOUD_CONNECTION_STATE,
            cloud.CloudConnectionState.CLOUD_DISCONNECTED,
        )
        await hass.async_block_till_done()

        freezer.tick(timedelta(seconds=TEST_RETRY_DELAY * 2))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        mock_auth.return_value.async_addwebhook.assert_not_called()

        # The cloud comes back without the connection change being delivered
        connected = True

        freezer.tick(timedelta(seconds=TEST_RETRY_DELAY * 4))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    mock_auth.return_value.async_addwebhook.assert_called_once()


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(pyatmo.ApiError("boom"), id="api_error"),
        pytest.param(TimeoutError, id="timeout"),
        pytest.param(
            aiohttp.ClientConnectorError(Mock(), OSError("unreachable")),
            id="cannot_connect",
        ),
    ],
)
async def test_an_unreachable_api_does_not_block_unloading(
    hass: HomeAssistant, config_entry: MockConfigEntry, error: Exception
) -> None:
    """Test that the entry unloads when the webhook cannot be dropped."""
    with (
        _cloud_subscribed(hass),
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", []),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = partial(
            fake_post_request, hass
        )
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook = AsyncMock(side_effect=error)

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        assert await hass.config_entries.async_unload(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.NOT_LOADED


async def test_a_reconnect_without_a_disconnect_keeps_the_registration(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test that a webhook already registered is not dropped and added again."""
    with (
        _cloud_subscribed(hass),
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", []),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = partial(
            fake_post_request, hass
        )
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        mock_auth.return_value.async_addwebhook.reset_mock()

        # Nothing was dropped in between, so the registration made at setup stands
        for _ in range(2):
            async_dispatcher_send(
                hass,
                SIGNAL_CLOUD_CONNECTION_STATE,
                cloud.CloudConnectionState.CLOUD_CONNECTED,
            )
            await hass.async_block_till_done()

    mock_auth.return_value.async_addwebhook.assert_not_called()


async def test_a_disconnect_waits_for_a_registration_in_flight(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test that a drop cannot overtake the registration it has to undo."""
    calls: list[str] = []
    registering = asyncio.Event()
    release = asyncio.Event()

    async def _blocking_addwebhook(*args: Any) -> None:
        registering.set()
        await release.wait()
        calls.append("add")

    async def _dropwebhook(*args: Any) -> None:
        calls.append("drop")

    with (
        _cloud_subscribed(hass),
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", []),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = partial(
            fake_post_request, hass
        )
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook = AsyncMock(side_effect=_dropwebhook)

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        mock_auth.return_value.async_addwebhook = AsyncMock(
            side_effect=_blocking_addwebhook
        )
        calls.clear()

        # The disconnect drops the webhook and arms the re-registration below
        async_dispatcher_send(
            hass,
            SIGNAL_CLOUD_CONNECTION_STATE,
            cloud.CloudConnectionState.CLOUD_DISCONNECTED,
        )
        await hass.async_block_till_done()

        async_dispatcher_send(
            hass,
            SIGNAL_CLOUD_CONNECTION_STATE,
            cloud.CloudConnectionState.CLOUD_CONNECTED,
        )
        async with asyncio.timeout(10):
            await registering.wait()

        # A cloud that drops out again while the registration is still in flight
        async_dispatcher_send(
            hass,
            SIGNAL_CLOUD_CONNECTION_STATE,
            cloud.CloudConnectionState.CLOUD_DISCONNECTED,
        )
        await asyncio.sleep(0)
        release.set()
        await hass.async_block_till_done()

    # A drop that overtakes the add leaves the registration live at Netatmo
    assert calls == ["drop", "add", "drop"]


async def test_an_unload_waits_for_a_registration_in_flight(
    hass: HomeAssistant, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Test that unloading cannot drop a webhook the retry is still adding."""
    calls: list[str] = []
    registering = asyncio.Event()
    release = asyncio.Event()

    async def _blocking_addwebhook(*args: Any) -> None:
        registering.set()
        await release.wait()
        calls.append("add")

    async def _dropwebhook(*args: Any) -> None:
        calls.append("drop")

    with (
        _patched_retry_delays(),
        _cloud_subscribed(hass),
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", []),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = partial(
            fake_post_request, hass
        )
        mock_auth.return_value.async_dropwebhook = AsyncMock(side_effect=_dropwebhook)
        # The registration at setup fails, so a retry is armed to run below
        mock_auth.return_value.async_addwebhook = AsyncMock(
            side_effect=pyatmo.ApiError("Webhook listing timed out")
        )

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        mock_auth.return_value.async_addwebhook = AsyncMock(
            side_effect=_blocking_addwebhook
        )
        calls.clear()

        freezer.tick(timedelta(seconds=TEST_RETRY_DELAY))
        async_fire_time_changed(hass)
        async with asyncio.timeout(10):
            await registering.wait()

        unloading = hass.async_create_task(
            hass.config_entries.async_unload(config_entry.entry_id)
        )
        await asyncio.sleep(0)
        release.set()
        assert await unloading

    # A drop that overtakes the add leaves the registration live at Netatmo
    assert calls == ["add", "drop"]


async def test_the_register_action_settles_the_registration(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test that a webhook the action registered is not registered again."""
    with (
        _cloud_subscribed(hass),
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", []),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = partial(
            fake_post_request, hass
        )
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        # Drop what setup registered, so the action is what registers again
        async_dispatcher_send(
            hass,
            SIGNAL_CLOUD_CONNECTION_STATE,
            cloud.CloudConnectionState.CLOUD_DISCONNECTED,
        )
        await hass.async_block_till_done()

        await hass.services.async_call(DOMAIN, "register_webhook", blocking=True)
        await hass.async_block_till_done()

        mock_auth.return_value.async_addwebhook.reset_mock()

        # The action left the webhook registered, so the reconnect has nothing to do
        async_dispatcher_send(
            hass,
            SIGNAL_CLOUD_CONNECTION_STATE,
            cloud.CloudConnectionState.CLOUD_CONNECTED,
        )
        await hass.async_block_till_done()

    mock_auth.return_value.async_addwebhook.assert_not_called()


@pytest.mark.parametrize(
    ("home_disabled", "expected_success"),
    [
        pytest.param(True, False, id="a_disabled_home_keeps_its_child"),
        pytest.param(False, True, id="a_polled_home_releases_a_stale_child"),
    ],
)
async def test_a_child_device_walks_up_to_its_home(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    netatmo_auth: AsyncMock,
    home_disabled: bool,
    expected_success: bool,
) -> None:
    """Test the walk to a home reaches it from a child device."""
    assert await async_setup_component(hass, "config", {})

    device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, HOME_ID)},
        disabled_by=dr.DeviceEntryDisabler.USER if home_disabled else None,
    )

    with selected_platforms([Platform.CLIMATE]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

    home_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, HOME_ID), config_entry.entry_id
    )
    assert home_device is not None

    # A child reports through parent_device_id, where a module reports through
    # via_device_id, so the walk up to the home has to follow both
    child_device = device_registry.async_get_or_create_child(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, f"{HOME_ID}-child")},
        name="Child",
        parent_device_id=home_device.id,
    )
    assert child_device.parent_device_id == home_device.id

    client = await hass_ws_client(hass)
    response = await client.remove_device(child_device.id)
    assert response["success"] is expected_success


async def test_a_cloudhook_the_cloud_refuses_is_retried(
    hass: HomeAssistant, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Test that losing the cloud while building the URL still arms a retry."""
    with (
        _patched_retry_delays(),
        patch("homeassistant.components.cloud.async_is_logged_in", return_value=True),
        patch.object(cloud, "async_is_connected", return_value=True),
        patch.object(cloud, "async_active_subscription", return_value=True),
        patch(
            "homeassistant.components.cloud.async_get_or_create_cloudhook",
            side_effect=[
                cloud.CloudNotConnected,
                "https://hooks.nabu.casa/ABCD",
            ],
        ) as mock_cloudhook,
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", []),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = partial(
            fake_post_request, hass
        )
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()

        # The cloud dropped out between the connection check and the cloudhook
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        mock_auth.return_value.async_addwebhook.assert_not_called()

        freezer.tick(timedelta(seconds=TEST_RETRY_DELAY))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert mock_cloudhook.call_count == 2
    mock_auth.return_value.async_addwebhook.assert_called_once_with(
        "https://hooks.nabu.casa/ABCD"
    )


async def test_a_webhook_never_registered_is_still_dropped(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test that teardown clears a registration an earlier run left behind."""
    hass.config.components.add("cloud")
    with (
        patch(
            "homeassistant.helpers.network.get_url",
            return_value="http://example.nabu.casa",
        ),
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", []),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url",
            return_value="http://example.com",
        ),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = partial(
            fake_post_request, hass
        )
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()

        # An http URL is refused before anything is registered
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        mock_auth.return_value.async_addwebhook.assert_not_called()

        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()

    # Netatmo keeps a registration across restarts, so one is dropped regardless
    mock_auth.return_value.async_dropwebhook.assert_called_once()


@contextmanager
def _webhook_mocks(hass: HomeAssistant) -> Iterator[Mock]:
    """Mock the Netatmo auth, yielding it with the webhook calls stubbed."""
    with (
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", []),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
    ):
        auth = mock_auth.return_value
        auth.async_post_api_request.side_effect = partial(fake_post_request, hass)
        auth.async_addwebhook = AsyncMock(
            return_value=pyatmo.WebhookRegistration.REGISTERED
        )
        auth.async_dropwebhook = AsyncMock()
        auth.async_list_webhooks = AsyncMock(return_value=[])
        yield auth


def _own_webhook_listing(config_entry: MockConfigEntry) -> AsyncMock:
    """Return a listing of the one webhook that belongs to the entry."""
    return AsyncMock(
        side_effect=lambda: [
            f"https://example.com/api/webhook/{config_entry.data[CONF_WEBHOOK_ID]}"
        ]
    )


async def _advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: int
) -> None:
    """Move time forward and run whatever came due."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_an_unchanged_registration_is_re_armed_once(
    hass: HomeAssistant, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Test that a registration Netatmo kept is dropped and added after a grace."""
    with _patched_retry_delays(), _cloud_subscribed(hass), _webhook_mocks(hass) as auth:
        auth.async_addwebhook.return_value = (
            pyatmo.WebhookRegistration.ALREADY_REGISTERED
        )
        auth.async_list_webhooks = _own_webhook_listing(config_entry)

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        assert auth.async_addwebhook.call_count == 1

        # No activation can have arrived yet
        await _advance(hass, freezer, TEST_REARM_GRACE - 1)
        auth.async_dropwebhook.assert_not_called()

        await _advance(hass, freezer, 2)
        auth.async_dropwebhook.assert_called_once()
        assert auth.async_addwebhook.call_count == 1

        # Netatmo refuses an add that follows the drop too closely
        await _advance(hass, freezer, TEST_REARM_PAUSE - 2)
        assert auth.async_addwebhook.call_count == 1

        await _advance(hass, freezer, 2)
        assert auth.async_addwebhook.call_count == 2

        # It is registered again, so there is nothing left to re-arm
        await _advance(hass, freezer, TEST_REARM_GRACE * 2)
        auth.async_dropwebhook.assert_called_once()
        assert auth.async_addwebhook.call_count == 2


async def test_a_delivering_webhook_is_not_re_armed(
    hass: HomeAssistant, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Test that an activation inside the grace period cancels the re-arm."""
    with _patched_retry_delays(), _cloud_subscribed(hass), _webhook_mocks(hass) as auth:
        auth.async_addwebhook.return_value = (
            pyatmo.WebhookRegistration.ALREADY_REGISTERED
        )

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        await simulate_webhook(
            hass, config_entry.data[CONF_WEBHOOK_ID], FAKE_WEBHOOK_ACTIVATION
        )

        await _advance(hass, freezer, TEST_REARM_GRACE + TEST_REARM_PAUSE + 1)

    auth.async_dropwebhook.assert_not_called()
    assert auth.async_addwebhook.call_count == 1


async def test_a_push_inside_the_grace_period_cancels_the_re_arm(
    hass: HomeAssistant, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Test that any push proves delivery, though it is no activation."""
    with _patched_retry_delays(), _cloud_subscribed(hass), _webhook_mocks(hass) as auth:
        auth.async_addwebhook.return_value = (
            pyatmo.WebhookRegistration.ALREADY_REGISTERED
        )

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        await simulate_webhook(hass, config_entry.data[CONF_WEBHOOK_ID], FAKE_WEBHOOK)

        await _advance(hass, freezer, TEST_REARM_GRACE + TEST_REARM_PAUSE + 1)

    assert config_entry.runtime_data.webhook_delivering
    auth.async_dropwebhook.assert_not_called()
    assert auth.async_addwebhook.call_count == 1


async def test_a_new_registration_is_not_re_armed(
    hass: HomeAssistant, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Test that only a registration Netatmo already had is re-armed."""
    with _patched_retry_delays(), _cloud_subscribed(hass), _webhook_mocks(hass) as auth:
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        await _advance(hass, freezer, TEST_REARM_GRACE + TEST_REARM_PAUSE + 1)

    auth.async_dropwebhook.assert_not_called()
    assert auth.async_addwebhook.call_count == 1


@pytest.mark.parametrize(
    ("unload_after", "drops", "adds"),
    [
        pytest.param(TEST_REARM_GRACE // 2, 1, 1, id="unload_during_the_grace_period"),
        pytest.param(
            TEST_REARM_GRACE + TEST_REARM_PAUSE // 2, 2, 1, id="unload_during_the_pause"
        ),
    ],
)
async def test_an_unload_cancels_the_re_arm(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    unload_after: int,
    drops: int,
    adds: int,
) -> None:
    """Test that unloading leaves nothing registering the webhook again."""
    with _patched_retry_delays(), _cloud_subscribed(hass), _webhook_mocks(hass) as auth:
        auth.async_addwebhook.return_value = (
            pyatmo.WebhookRegistration.ALREADY_REGISTERED
        )
        auth.async_list_webhooks = _own_webhook_listing(config_entry)

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        await _advance(hass, freezer, unload_after)
        assert await hass.config_entries.async_unload(config_entry.entry_id)
        await hass.async_block_till_done()

        await _advance(hass, freezer, TEST_REARM_GRACE * 2)

    # The unload's own drop, and the re-arm's when it had already run
    assert auth.async_dropwebhook.call_count == drops
    assert auth.async_addwebhook.call_count == adds


@pytest.mark.parametrize(
    ("entry_data", "stale_url"),
    [
        pytest.param(
            {CONF_CLOUDHOOK_URL: OLD_CLOUDHOOK_URL},
            OLD_CLOUDHOOK_URL,
            id="cloudhook_from_before_the_subscription_ended",
        ),
        pytest.param(
            {},
            OLD_LOCAL_WEBHOOK_URL,
            id="local_url_from_before_the_external_url_changed",
        ),
    ],
)
async def test_a_stale_webhook_of_this_entry_is_replaced(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entry_data: dict[str, str],
    stale_url: str,
) -> None:
    """Test that a registration this entry made earlier gives way to the new URL."""
    hass.config_entries.async_update_entry(
        config_entry,
        data={**config_entry.data, CONF_WEBHOOK_ID: TEST_WEBHOOK_ID, **entry_data},
    )

    with (
        _webhook_mocks(hass) as auth,
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url",
            return_value=LOCAL_WEBHOOK_URL,
        ),
    ):
        auth.async_addwebhook.side_effect = [
            pyatmo.ApiError("Conflict", status=409, code="WH009"),
            pyatmo.WebhookRegistration.REPLACED,
        ]
        auth.async_list_webhooks.return_value = [stale_url]

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert auth.async_addwebhook.call_args_list == [
        call(LOCAL_WEBHOOK_URL),
        call(LOCAL_WEBHOOK_URL, replace=True),
    ]


@pytest.mark.parametrize(
    "listing",
    [
        pytest.param(
            {"return_value": [FOREIGN_WEBHOOK_URL]}, id="another_webhook_is_registered"
        ),
        pytest.param({"return_value": []}, id="nothing_is_registered_any_more"),
        pytest.param(
            {"side_effect": pyatmo.ApiError("Webhook listing timed out")},
            id="the_listing_fails",
        ),
    ],
)
async def test_a_conflict_that_is_not_ours_to_resolve_is_retried(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    listing: dict[str, Any],
) -> None:
    """Test that a conflict we cannot resolve leaves the registration alone."""
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, CONF_WEBHOOK_ID: TEST_WEBHOOK_ID}
    )

    with (
        _patched_retry_delays(),
        _webhook_mocks(hass) as auth,
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url",
            return_value=LOCAL_WEBHOOK_URL,
        ),
    ):
        auth.async_addwebhook.side_effect = pyatmo.ApiError(
            "Conflict", status=409, code="WH009"
        )
        auth.async_list_webhooks = AsyncMock(**listing)

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        await _advance(hass, freezer, TEST_RETRY_DELAY + 1)

    assert auth.async_addwebhook.call_args_list == [call(LOCAL_WEBHOOK_URL)] * 2


async def test_a_foreign_webhook_is_warned_about_once(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a webhook of someone else is reported once, without its URL."""
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, CONF_WEBHOOK_ID: TEST_WEBHOOK_ID}
    )

    with (
        _patched_retry_delays(),
        _webhook_mocks(hass) as auth,
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url",
            return_value=LOCAL_WEBHOOK_URL,
        ),
    ):
        auth.async_addwebhook.side_effect = pyatmo.ApiError(
            "Conflict", status=409, code="WH009"
        )
        auth.async_list_webhooks.return_value = [FOREIGN_WEBHOOK_URL]

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        await _advance(hass, freezer, TEST_RETRY_DELAY + 1)
        await _advance(hass, freezer, TEST_RETRY_DELAY * 2 + 1)

    assert auth.async_addwebhook.call_count == 3
    assert caplog.text.count("Another webhook is registered") == 1
    assert FOREIGN_WEBHOOK_URL not in caplog.text


async def test_a_failed_drop_does_not_use_up_the_re_arm(
    hass: HomeAssistant, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Test that the re-arm is tried again when dropping the registration failed."""
    with _patched_retry_delays(), _cloud_subscribed(hass), _webhook_mocks(hass) as auth:
        auth.async_addwebhook.return_value = (
            pyatmo.WebhookRegistration.ALREADY_REGISTERED
        )
        auth.async_list_webhooks = _own_webhook_listing(config_entry)
        auth.async_dropwebhook.side_effect = [pyatmo.ApiError("Unavailable"), None]

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        await _advance(hass, freezer, TEST_REARM_GRACE + 1)
        assert auth.async_dropwebhook.call_count == 1

        # The old URL is still registered, so the next add finds it again
        await _advance(hass, freezer, TEST_RETRY_DELAY + 1)
        assert auth.async_addwebhook.call_count == 2

        await _advance(hass, freezer, TEST_REARM_GRACE + 1)
        assert auth.async_dropwebhook.call_count == 2

        await _advance(hass, freezer, TEST_REARM_PAUSE + 1)
        assert auth.async_addwebhook.call_count == 3


async def test_a_webhook_replaced_during_the_grace_period_is_not_dropped(
    hass: HomeAssistant, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Test that the re-arm leaves a registration that is no longer ours alone."""
    with _patched_retry_delays(), _cloud_subscribed(hass), _webhook_mocks(hass) as auth:
        auth.async_addwebhook.return_value = (
            pyatmo.WebhookRegistration.ALREADY_REGISTERED
        )
        auth.async_list_webhooks.return_value = [FOREIGN_WEBHOOK_URL]

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        await _advance(hass, freezer, TEST_REARM_GRACE + 1)
        await _advance(hass, freezer, TEST_RETRY_DELAY + 1)

    auth.async_dropwebhook.assert_not_called()
    assert auth.async_addwebhook.call_count == 2


async def test_a_foreign_webhook_is_not_dropped_on_unload(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test that tearing down leaves a registration of someone else in place."""
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, CONF_WEBHOOK_ID: TEST_WEBHOOK_ID}
    )

    with (
        _patched_retry_delays(),
        _webhook_mocks(hass) as auth,
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url",
            return_value=LOCAL_WEBHOOK_URL,
        ),
    ):
        auth.async_addwebhook.side_effect = pyatmo.ApiError(
            "Conflict", status=409, code="WH009"
        )
        auth.async_list_webhooks.return_value = [FOREIGN_WEBHOOK_URL]

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        assert await hass.config_entries.async_unload(config_entry.entry_id)
        await hass.async_block_till_done()

    auth.async_dropwebhook.assert_not_called()


async def test_a_failed_retry_does_not_forget_a_foreign_webhook(
    hass: HomeAssistant, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Test that an error after a foreign conflict keeps teardown from dropping it."""
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, CONF_WEBHOOK_ID: TEST_WEBHOOK_ID}
    )

    with (
        _patched_retry_delays(),
        _webhook_mocks(hass) as auth,
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url",
            return_value=LOCAL_WEBHOOK_URL,
        ),
    ):
        auth.async_addwebhook.side_effect = pyatmo.ApiError(
            "Conflict", status=409, code="WH009"
        )
        auth.async_list_webhooks.side_effect = [
            [FOREIGN_WEBHOOK_URL],
            pyatmo.ApiError("Webhook listing timed out"),
        ]

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        await _advance(hass, freezer, TEST_RETRY_DELAY + 1)
        assert auth.async_list_webhooks.call_count == 2

        assert await hass.config_entries.async_unload(config_entry.entry_id)
        await hass.async_block_till_done()

    auth.async_dropwebhook.assert_not_called()


async def _drive_scheduled_updates(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: int
) -> None:
    """Fire every scheduled update falling in the given span."""
    for _ in range(seconds // 30):
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)


async def test_the_startup_burst_does_not_throttle_the_poll_schedule(
    hass: HomeAssistant, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Test that the calls made while subscribing cannot breach the rate limit."""
    request_times: list[float] = []

    async def fake_post(*args: Any, **kwargs: Any):
        if (
            kwargs.get("endpoint", "").endswith("homestatus")
            and kwargs.get("params", {}).get("home_id") == HOME_ID
        ):
            request_times.append(time())
        return await fake_post_request(hass, *args, **kwargs)

    # Comfortably above the handful of calls subscribing makes, but far below what
    # those same calls extrapolate to when spread over only the first minute
    with patch.object(coordinator, "CLOUD_LIMIT", 10):
        await _setup_switch_platform(hass, config_entry, fake_post)
        await _drive_scheduled_updates(hass, freezer, 600)

    gaps = [round(later - earlier) for earlier, later in pairwise(request_times)]

    # Throttling adds 60s to every publisher on every scheduled update, so any
    # would stretch these gaps well past the base cadence
    assert len(gaps) >= 2
    assert set(gaps) == {180}


async def test_calls_stop_counting_once_they_leave_the_window(
    hass: HomeAssistant, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Test that the counter only reports the calls made in the trailing hour."""
    await _setup_switch_platform(hass, config_entry, partial(fake_post_request, hass))
    data_handler = config_entry.runtime_data

    assert data_handler._calls_in_the_last_hour() > 0

    # Advanced without firing the scheduled updates, so nothing is added back
    freezer.tick(timedelta(seconds=coordinator.RATE_LIMIT_WINDOW + 1))

    assert data_handler._calls_in_the_last_hour() == 0


async def _remove_publisher(
    data_handler: NetatmoDataHandler, publisher: NetatmoPublisher
) -> None:
    """Unsubscribe every subscriber of a publisher, which drops it."""
    for update_callback in list(publisher.subscriptions):
        await data_handler.unsubscribe(publisher.name, update_callback)


async def _subscribe_new_publisher(
    data_handler: NetatmoDataHandler, batch: list[NetatmoPublisher]
) -> None:
    await data_handler.subscribe(WEATHER, WEATHER, None)


async def _unsubscribe_fetching_publisher(
    data_handler: NetatmoDataHandler, batch: list[NetatmoPublisher]
) -> None:
    await _remove_publisher(data_handler, batch[0])


async def _unsubscribe_pending_publisher(
    data_handler: NetatmoDataHandler, batch: list[NetatmoPublisher]
) -> None:
    await _remove_publisher(data_handler, batch[-1])


async def _force_update(
    data_handler: NetatmoDataHandler, batch: list[NetatmoPublisher]
) -> None:
    data_handler.async_force_update(batch[-1].name)


@pytest.mark.parametrize(
    ("mutate_queue", "skipped"),
    [
        pytest.param(_subscribe_new_publisher, [], id="subscribe"),
        pytest.param(_unsubscribe_fetching_publisher, [], id="unsubscribe_fetching"),
        pytest.param(_unsubscribe_pending_publisher, [-1], id="unsubscribe_pending"),
        pytest.param(_force_update, [], id="force_update"),
    ],
)
async def test_queue_changes_while_a_fetch_is_awaited(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mutate_queue: Callable[
        [NetatmoDataHandler, list[NetatmoPublisher]], Coroutine[Any, Any, None]
    ],
    skipped: list[int],
) -> None:
    """Test that an update polls its whole batch when the queue changes meanwhile."""
    mutate = False

    async def fake_post(*args: Any, **kwargs: Any):
        nonlocal mutate
        if mutate:
            mutate = False
            await mutate_queue(data_handler, batch)
        return await fake_post_request(hass, *args, **kwargs)

    await _setup_switch_platform(hass, config_entry, fake_post)
    data_handler = config_entry.runtime_data
    batch = list(data_handler._queue)

    assert len(batch) >= 2
    for publisher in batch:
        publisher.next_scan = 0

    mutate = True
    await data_handler.async_update(dt_util.utcnow())

    assert not mutate
    assert [publisher for publisher in batch if publisher.next_scan <= time()] == [
        batch[index] for index in skipped
    ]
    assert sorted(publisher.name for publisher in data_handler._queue) == sorted(
        data_handler.publisher
    )
