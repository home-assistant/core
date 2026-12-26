"""The tests for Evohome."""

from copy import deepcopy
from http import HTTPStatus
from typing import Any, Final
from unittest.mock import AsyncMock, Mock, PropertyMock, patch

import aiohttp
import evohomeasync2 as ec2
import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.components.evohome.const import CONF_LOCATION_IDX, DOMAIN, EvoService
from homeassistant.components.water_heater import DOMAIN as WATER_HEATER_DOMAIN
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    CONF_USERNAME,
    EVENT_STATE_CHANGED,
    Platform,
)
from homeassistant.core import Event, EventStateChangedData, HomeAssistant
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.typing import ConfigType
from homeassistant.setup import async_setup_component

from .conftest import (
    get_evo_data,
    mock_evohome_api,
    mock_make_request,
    mock_post_request,
    setup_evohome,
)
from .const import CACHED_TOKENS, TOKEN_STORE_KEY, USER_ID

OTHER_TOKEN_STORE_KEY: Final = f"{DOMAIN}.1234567"  # of another account

EXC_BAD_CONNECTION = aiohttp.ClientConnectionError(
    "Connection error",
)


def _mock_response(status: HTTPStatus, body: dict | list) -> Mock:
    """Return a mock of a response from the vendor's server (JSON, an HTTP error)."""
    rsp = Mock(spec=aiohttp.ClientResponse, status=status, headers={})
    rsp.content_type = "application/json"
    rsp.json = AsyncMock(return_value=body)
    rsp.raise_for_status.side_effect = aiohttp.ClientResponseError(
        Mock(), (), status=status, message=status.phrase
    )
    return rsp


# the vendor's response to a bad username/password is not an exception (v2, then v1)
RSP_BAD_CREDENTIALS = Mock(
    return_value=_mock_response(HTTPStatus.BAD_REQUEST, {"error": "invalid_grant"})
)
RSP_BAD_CREDENTIALS_V1 = Mock(
    return_value=_mock_response(
        HTTPStatus.UNAUTHORIZED,
        [{"code": "EmailOrPasswordIncorrect", "message": "..."}],
    )
)
EXC_TOO_MANY_REQUESTS = aiohttp.ClientResponseError(
    Mock(),
    (),
    status=HTTPStatus.TOO_MANY_REQUESTS,
    message=HTTPStatus.TOO_MANY_REQUESTS.phrase,
)
EXC_BAD_GATEWAY = aiohttp.ClientResponseError(
    Mock(), (), status=HTTPStatus.BAD_GATEWAY, message=HTTPStatus.BAD_GATEWAY.phrase
)

SETUP_FAILURE_TESTS: Final = [
    pytest.param(
        EXC_BAD_CONNECTION,
        ConfigEntryState.SETUP_RETRY,
        "api_connection_failed",
        id="connection_failed",
    ),
    pytest.param(
        EXC_BAD_GATEWAY,
        ConfigEntryState.SETUP_RETRY,
        "api_server_error",
        id="bad_gateway",
    ),
    pytest.param(
        EXC_TOO_MANY_REQUESTS,
        ConfigEntryState.SETUP_RETRY,
        "api_rate_limited",
        id="too_many_requests",
    ),
]


@pytest.mark.parametrize(
    ("exception", "state", "translation_key"),
    [
        *SETUP_FAILURE_TESTS,
        pytest.param(
            RSP_BAD_CREDENTIALS,
            ConfigEntryState.SETUP_ERROR,
            "api_credentials_invalid",
            id="credentials_invalid",
        ),
    ],
)
async def test_authentication_failure_v2(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    exception: Exception | Mock,
    state: ConfigEntryState,
    translation_key: str,
) -> None:
    """Test a failed authentication (v2 API) fails the setup, by its reason."""

    mock_config_entry.add_to_hass(hass)

    with patch(
        "_evohome.credentials.CredentialsManagerBase._request",
        side_effect=exception,
    ):
        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert mock_config_entry.state is state
    assert mock_config_entry.error_reason_translation_key == translation_key


@pytest.mark.parametrize(("exception", "state", "translation_key"), SETUP_FAILURE_TESTS)
async def test_client_request_failure_v2(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    exception: Exception,
    state: ConfigEntryState,
    translation_key: str,
) -> None:
    """Test a failed request (v2 API) fails the setup, by its reason."""

    mock_config_entry.add_to_hass(hass)

    with (
        patch(
            "evohomeasync2.auth.CredentialsManagerBase._post_request",
            mock_post_request("default"),
        ),
        patch("_evohome.auth.AbstractAuth._request", side_effect=exception),
    ):
        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert mock_config_entry.state is state
    assert mock_config_entry.error_reason_translation_key == translation_key


async def test_bad_credentials_v1(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test high-precision temps are disabled if the v1 API refuses the credentials."""

    mock_config_entry.add_to_hass(hass)

    with (
        patch(
            "evohomeasync2.auth.AbstractTokenManager._post_access_token_request",
            mock_post_request("default"),
        ),
        patch(
            "_evohome.credentials.CredentialsManagerBase._request",
            side_effect=RSP_BAD_CREDENTIALS_V1,
        ),
        patch("_evohome.auth.AbstractAuth._make_request", mock_make_request("default")),
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert get_evo_data(hass).account.client_v1 is None
    assert "The feature will be disabled until the next reload" in caplog.text


async def test_no_location_with_tcs(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup fails if no location of the account has a TCS."""

    mock_config_entry.add_to_hass(hass)

    with (
        mock_evohome_api("default"),
        patch.object(ec2.Location, "tcs", new_callable=PropertyMock, return_value=None),
    ):
        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.error_reason_translation_key == "no_systems"


async def test_location_first_refresh_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a failed first refresh of a location is retried, by its reason."""

    mock_config_entry.add_to_hass(hass)

    with (
        mock_evohome_api("default"),
        patch.object(
            ec2.Location,
            "get_status",
            side_effect=ec2.ApiCallFailedError("API call failed"),
        ),
    ):
        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.error_reason_translation_key == "api_request_failed"


async def test_services_registered_if_setup_fails(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the actions are registered even if setup fails."""

    mock_config_entry.add_to_hass(hass)

    with patch.object(
        ec2.EvohomeClient, "setup", side_effect=ec2.ApiCallFailedError("API failed")
    ):
        assert await async_setup_component(hass, DOMAIN, {})
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert set(hass.services.async_services_for_domain(DOMAIN)) == set(EvoService)


@pytest.mark.parametrize("install", ["default"])
async def test_first_state_has_attributes(
    hass: HomeAssistant,
    config: dict[str, str],
    install: str,
) -> None:
    """Test each entity writes one state at startup, with its evohome attributes."""

    events: list[Event[EventStateChangedData]] = []
    hass.bus.async_listen(EVENT_STATE_CHANGED, events.append)

    async for _ in setup_evohome(hass, config, install=install):
        pass

    states = hass.states.async_all((CLIMATE_DOMAIN, WATER_HEATER_DOMAIN))
    assert states

    for state in states:
        writes = [e for e in events if e.data["entity_id"] == state.entity_id]
        assert len(writes) == 1, state.entity_id
        assert writes[0].data["new_state"] == state
        assert state.attributes["status"], state.entity_id


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.usefixtures("evohome")
async def test_setup(hass: HomeAssistant, snapshot: SnapshotAssertion) -> None:
    """Test services after setup of evohome.

    Registered services vary by the type of system.
    """

    assert hass.services.async_services_for_domain(DOMAIN).keys() == snapshot


@pytest.mark.parametrize("install", ["sys_004", "sys_006"])
@pytest.mark.usefixtures("evohome")
async def test_setup_multiple_locations(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
) -> None:
    """Test every location of an account that has a TCS is set up."""

    evo = get_evo_data(hass)
    assert [c.loc.id for c in evo.locations] == [
        loc.id for loc in evo.account.client.locations if loc.tcs
    ]

    assert sorted(hass.states.async_entity_ids()) == snapshot


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.usefixtures("evohome")
async def test_unload_and_remove(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
) -> None:
    """Test an entry can be unloaded, and only its token cache is removed with it."""

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert TOKEN_STORE_KEY in hass_storage
    hass_storage[OTHER_TOKEN_STORE_KEY] = deepcopy(CACHED_TOKENS) | {
        "key": OTHER_TOKEN_STORE_KEY
    }

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert TOKEN_STORE_KEY not in hass_storage
    assert OTHER_TOKEN_STORE_KEY in hass_storage


async def test_shared_token_cache_removed(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the token cache once shared by every account is removed at setup."""

    hass_storage[DOMAIN] = deepcopy(CACHED_TOKENS) | {"key": DOMAIN}
    mock_config_entry.add_to_hass(hass)

    with mock_evohome_api("default"):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert DOMAIN not in hass_storage
    assert TOKEN_STORE_KEY in hass_storage


async def _async_setup_yaml(
    hass: HomeAssistant, config: ConfigType, install: str = "default"
) -> None:
    """Set up evohome from YAML (i.e. import it), with a mocked vendor's API."""

    with mock_evohome_api(install):
        assert await async_setup_component(hass, DOMAIN, {DOMAIN: config})
        await hass.async_block_till_done()


async def test_import_yaml(
    hass: HomeAssistant,
    config: ConfigType,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the YAML configuration is imported, and is flagged as deprecated."""

    await _async_setup_yaml(hass, config)

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].state is ConfigEntryState.LOADED
    assert entries[0].data == config
    assert entries[0].unique_id == USER_ID

    issue = issue_registry.async_get_issue(DOMAIN, "deprecated_yaml")
    assert issue is not None
    assert issue.breaks_in_ha_version == "2027.7.0"


async def test_import_yaml_keeps_registry_entries(
    hass: HomeAssistant,
    config: ConfigType,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the import keeps the entities that YAML created, as the user left them."""

    renamed = entity_registry.async_get_or_create(
        Platform.CLIMATE, DOMAIN, "3432578", suggested_object_id="cuisine"
    )
    disabled = entity_registry.async_get_or_create(
        Platform.BUTTON,
        DOMAIN,
        "3432578_reset",
        suggested_object_id="reset_cuisine",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    assert renamed.config_entry_id is None  # as created by the YAML platform

    await _async_setup_yaml(hass, config)

    entry = hass.config_entries.async_entries(DOMAIN)[0]

    entity = entity_registry.async_get(renamed.entity_id)
    assert entity is not None
    assert entity.config_entry_id == entry.entry_id
    assert hass.states.get(renamed.entity_id) is not None

    entity = entity_registry.async_get(disabled.entity_id)
    assert entity is not None
    assert entity.config_entry_id == entry.entry_id
    assert entity.disabled_by is er.RegistryEntryDisabler.USER


@pytest.mark.parametrize(
    ("changes", "client_setups"),
    [
        pytest.param({CONF_PASSWORD: "changed"}, 1, id="same_username"),
        pytest.param({CONF_USERNAME: "changed@gmail.com"}, 2, id="same_user_id"),
    ],
)
async def test_import_yaml_already_configured(
    hass: HomeAssistant,
    config: ConfigType,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    changes: dict[str, str],
    client_setups: int,
) -> None:
    """Test the YAML configuration is imported only once, but is still deprecated.

    The import logs in only if no entry has its username.
    """

    mock_config_entry.add_to_hass(hass)

    with patch.object(
        ec2.EvohomeClient, "setup", wraps=ec2.EvohomeClient.setup, autospec=True
    ) as mock_setup:
        await _async_setup_yaml(hass, config | changes)

    assert hass.config_entries.async_entries(DOMAIN) == [mock_config_entry]
    assert mock_config_entry.data == config
    assert mock_setup.await_count == client_setups
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, "deprecated_yaml")


async def test_import_yaml_already_in_progress(
    hass: HomeAssistant,
    config: ConfigType,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the import gives way to a UI flow for the account, but is deprecated."""

    await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER, "unique_id": USER_ID}
    )

    await _async_setup_yaml(hass, config)

    assert not hass.config_entries.async_entries(DOMAIN)
    assert not issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_already_in_progress"
    )
    assert issue_registry.async_get_issue(DOMAIN, "deprecated_yaml")


async def test_import_yaml_scan_interval_dropped(
    hass: HomeAssistant,
    config: ConfigType,
) -> None:
    """Test a scan_interval in the YAML is accepted, but not imported."""

    await _async_setup_yaml(hass, config | {CONF_SCAN_INTERVAL: 600})

    entries = hass.config_entries.async_entries(DOMAIN)
    assert entries[0].data == config


@pytest.mark.parametrize(
    "options",
    [
        pytest.param({}, id="omitted"),
        pytest.param({CONF_LOCATION_IDX: 0}, id="default"),
        pytest.param({CONF_LOCATION_IDX: 1}, id="other"),
    ],
)
async def test_import_yaml_location_idx_ignored(
    hass: HomeAssistant,
    config: ConfigType,
    options: ConfigType,
) -> None:
    """Test location_idx is accepted, but not imported."""

    await _async_setup_yaml(hass, config | options)

    entries = hass.config_entries.async_entries(DOMAIN)
    assert entries[0].data == config


@pytest.mark.parametrize(
    ("exception", "reason"),
    [
        pytest.param(
            ec2.BadUserCredentialsError("Bad credentials"),
            "invalid_auth",
            id="invalid_auth",
        ),
        pytest.param(
            ec2.ApiConnectionFailedError("Connection failed"),
            "cannot_connect",
            id="cannot_connect",
        ),
        pytest.param(
            ec2.ApiRateLimitExceededError("Rate limit exceeded"),
            "cannot_connect",
            id="rate_limited",
        ),
        pytest.param(ValueError("Unexpected"), "unknown", id="unknown"),
    ],
)
async def test_import_yaml_failed(
    hass: HomeAssistant,
    config: ConfigType,
    exception: Exception,
    reason: str,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a failed import of the YAML configuration raises an issue, by its reason."""

    with patch.object(ec2.EvohomeClient, "setup", side_effect=exception):
        assert await async_setup_component(hass, DOMAIN, {DOMAIN: config})
        await hass.async_block_till_done()

    assert not hass.config_entries.async_entries(DOMAIN)
    assert issue_registry.async_get_issue(
        DOMAIN, f"deprecated_yaml_import_issue_{reason}"
    )
    assert not issue_registry.async_get_issue(DOMAIN, "deprecated_yaml")


async def test_import_yaml_no_systems(
    hass: HomeAssistant,
    config: ConfigType,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the YAML configuration is not imported if no location has a TCS."""

    with patch.object(
        ec2.Location, "tcs", new_callable=PropertyMock, return_value=None
    ):
        await _async_setup_yaml(hass, config)

    assert not hass.config_entries.async_entries(DOMAIN)
    assert issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_no_systems"
    )


async def test_import_yaml_ignores_cached_tokens(
    hass: HomeAssistant,
    config: ConfigType,
    hass_storage: dict[str, Any],
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the import checks the password, even if valid tokens are cached."""

    hass_storage[TOKEN_STORE_KEY] = deepcopy(CACHED_TOKENS)

    with (
        patch(
            "_evohome.credentials.CredentialsManagerBase._request",
            side_effect=RSP_BAD_CREDENTIALS,
        ),
        patch("_evohome.auth.AbstractAuth._make_request", mock_make_request("default")),
    ):
        assert await async_setup_component(hass, DOMAIN, {DOMAIN: config})
        await hass.async_block_till_done()

    assert not hass.config_entries.async_entries(DOMAIN)
    assert issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_invalid_auth"
    )
    assert hass_storage[TOKEN_STORE_KEY] == CACHED_TOKENS


async def test_import_yaml_rejected_keeps_cached_tokens(
    hass: HomeAssistant,
    config: ConfigType,
    hass_storage: dict[str, Any],
) -> None:
    """Test an import that is rejected after its login doesn't save its tokens."""

    hass_storage[TOKEN_STORE_KEY] = deepcopy(CACHED_TOKENS)

    with patch.object(
        ec2.Location, "tcs", new_callable=PropertyMock, return_value=None
    ):
        await _async_setup_yaml(hass, config)  # rejected, as no location has a TCS

    assert not hass.config_entries.async_entries(DOMAIN)
    assert hass_storage[TOKEN_STORE_KEY] == CACHED_TOKENS


async def test_import_yaml_logs_in_once(
    hass: HomeAssistant,
    config: ConfigType,
    mock_token_request: AsyncMock,
) -> None:
    """Test the import logs in, and the setup then uses its tokens."""

    with mock_evohome_api("default"):
        assert await async_setup_component(hass, DOMAIN, {DOMAIN: config})
        await hass.async_block_till_done()

    assert hass.config_entries.async_entries(DOMAIN)[0].state is ConfigEntryState.LOADED
    assert mock_token_request.call_count == 1  # by the import


_STALE_ISSUES = {  # issue_id: translation_key
    "deprecated_clear_zone_override_service": "deprecated_clear_zone_override_service",
    "deprecated_preset_reset": "deprecated_preset_reset",
    "deprecated_refresh_system_service": "deprecated_refresh_system_service",
    "deprecated_reset_system_service": "deprecated_reset_system_service",
    "deprecated_set_system_mode_service": "deprecated_controller_service",
}


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.parametrize(
    "ignore_missing_translations",
    [
        [
            f"component.evohome.issues.{translation_key}.{key}"
            for translation_key in _STALE_ISSUES.values()
            for key in ("title", "description")
        ]
    ],
)
async def test_stale_deprecation_issues_removed(
    hass: HomeAssistant,
    config: dict[str, str],
    install: str,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test persistent repair issues of completed deprecations are removed."""

    for issue_id, translation_key in _STALE_ISSUES.items():
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            is_persistent=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key=translation_key,
        )
        assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    async for _ in setup_evohome(hass, config, install=install):
        pass

    for issue_id in _STALE_ISSUES:
        assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


OTHER_USER_ID: Final = "1234567"  # of another account with access to the same locations


async def _async_setup_shared_locations(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> tuple[MockConfigEntry, MockConfigEntry]:
    """Set up two accounts with access to the same locations, at the same time.

    Return the entry that provides the locations, then the one that skips them.
    """

    other_entry = MockConfigEntry(
        domain=DOMAIN,
        title="other_user@gmail.com",
        data={**mock_config_entry.data, CONF_USERNAME: "other_user@gmail.com"},
        unique_id=OTHER_USER_ID,
    )
    mock_config_entry.add_to_hass(hass)
    other_entry.add_to_hass(hass)

    with mock_evohome_api("default"):
        assert await async_setup_component(hass, DOMAIN, {})
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert other_entry.state is ConfigEntryState.LOADED

    provider, skipper = sorted(
        (mock_config_entry, other_entry), key=lambda e: not e.runtime_data.locations
    )
    return provider, skipper


def _shared_location_issue_ids(entry: MockConfigEntry, tcs_ids: set[str]) -> set[str]:
    """Return the IDs of the shared-location issues of an entry."""
    return {f"shared_location_{entry.entry_id}_{tcs_id}" for tcs_id in tcs_ids}


async def test_shared_location_skipped(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a location already provided by another account is skipped, with an issue."""

    provider, skipper = await _async_setup_shared_locations(hass, mock_config_entry)

    tcs_ids = {c.loc.tcs.id for c in provider.runtime_data.locations}
    assert tcs_ids
    assert skipper.runtime_data.locations == []
    assert er.async_entries_for_config_entry(entity_registry, skipper.entry_id) == []
    assert "does not generate unique IDs" not in caplog.text

    issue_ids = _shared_location_issue_ids(skipper, tcs_ids)
    assert {
        issue_id
        for (domain, issue_id) in issue_registry.issues
        if domain == DOMAIN and issue_id.startswith("shared_location_")
    } == issue_ids

    await hass.config_entries.async_remove(skipper.entry_id)
    await hass.async_block_till_done()

    for issue_id in issue_ids:
        assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_shared_location_taken_over(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a reloaded account sets up a location once no other account provides it."""

    provider, skipper = await _async_setup_shared_locations(hass, mock_config_entry)

    tcs_ids = {c.loc.tcs.id for c in provider.runtime_data.locations}
    entity_ids = {
        e.entity_id
        for e in er.async_entries_for_config_entry(entity_registry, provider.entry_id)
    }

    assert await hass.config_entries.async_unload(provider.entry_id)
    with mock_evohome_api("default"):
        assert await hass.config_entries.async_reload(skipper.entry_id)
        await hass.async_block_till_done()

    assert {c.loc.tcs.id for c in skipper.runtime_data.locations} == tcs_ids
    assert {
        e.entity_id
        for e in er.async_entries_for_config_entry(entity_registry, skipper.entry_id)
    } == entity_ids
    for issue_id in _shared_location_issue_ids(skipper, tcs_ids):
        assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
