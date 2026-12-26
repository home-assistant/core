"""Test the Google Wifi config flow."""

import asyncio
from unittest.mock import AsyncMock, patch

from googlewifiapi.const import ENDPOINT
from googlewifiapi.exception import (
    GoogleWifiClientError,
    GoogleWifiConnectionError,
    GoogleWifiDataValidationError,
    GoogleWifiException,
    GoogleWifiHttpError,
    GoogleWifiInvalidHostError,
    GoogleWifiResponseError,
    GoogleWifiSessionError,
    GoogleWifiTimeoutError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, get_schema_suggested_value
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.google_wifi.const import DOMAIN
from homeassistant.config_entries import SOURCE_IMPORT, SOURCE_USER
from homeassistant.const import (
    CONF_ENTITY_NAMESPACE,
    CONF_HOST,
    CONF_MONITORED_CONDITIONS,
    CONF_NAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .const import DEFAULT_RESPONSE

IMPORT_DATA = {
    CONF_HOST: "192.168.86.1",
    CONF_NAME: "Test Wifi",
}
ROUTER_ERRORS = [
    pytest.param(
        GoogleWifiConnectionError(), {"base": "cannot_connect"}, id="connection"
    ),
    pytest.param(GoogleWifiTimeoutError(), {"base": "timeout_connect"}, id="timeout"),
    pytest.param(GoogleWifiHttpError(503), {"base": "cannot_connect"}, id="http"),
    pytest.param(
        GoogleWifiInvalidHostError("not a host"),
        {CONF_HOST: "invalid_host"},
        id="host",
    ),
    pytest.param(
        GoogleWifiResponseError(), {"base": "invalid_response"}, id="response"
    ),
    pytest.param(
        GoogleWifiDataValidationError({"setupState": "bad"}),
        {"base": "invalid_response"},
        id="validation",
    ),
    pytest.param(GoogleWifiSessionError(), {"base": "unknown"}, id="session"),
    pytest.param(
        GoogleWifiClientError("Could not request status from the router."),
        {"base": "unknown"},
        id="request",
    ),
    pytest.param(
        GoogleWifiException("Something went wrong while reading the router status."),
        {"base": "unknown"},
        id="unexpected",
    ),
]
NEW_HOST = "192.168.86.2"
NEW_RESOURCE_URL = f"http://{NEW_HOST}{ENDPOINT}"


@pytest.mark.usefixtures("mock_default_status_response")
async def test_form(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test we get the form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert (
        get_schema_suggested_value(result["data_schema"].schema, CONF_HOST)
        == "192.168.86.1"
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: "192.168.86.1"},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Google Wifi"
    assert result["data"] == {CONF_HOST: "192.168.86.1"}
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("mock_default_status_response")
async def test_import(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test importing a configuration."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={**IMPORT_DATA, CONF_MONITORED_CONDITIONS: ["uptime"]},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Test Wifi"
    assert result["data"] == {CONF_HOST: "192.168.86.1"}
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("mock_default_status_response")
async def test_import_keeps_entity_namespace(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test YAML entity_namespace is stored for entity id migration."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={**IMPORT_DATA, CONF_ENTITY_NAMESPACE: "lab"},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_ENTITY_NAMESPACE] == "lab"
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("mock_default_status_response")
async def test_import_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test we abort if already configured."""
    mock_config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.google_wifi.config_flow.GoogleWifiAPI.async_update"
    ) as mock_update:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_IMPORT},
            data=IMPORT_DATA,
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mock_update.assert_not_awaited()


@pytest.mark.usefixtures("mock_setup_entry")
async def test_import_concurrent_same_host(hass: HomeAssistant) -> None:
    """Test concurrent imports of the same host create a single entry."""
    with patch(
        "homeassistant.components.google_wifi.config_flow.GoogleWifiAPI.async_update",
        side_effect=asyncio.Barrier(2).wait,
    ):
        await asyncio.gather(
            *(
                hass.config_entries.flow.async_init(
                    DOMAIN, context={"source": SOURCE_IMPORT}, data=IMPORT_DATA
                )
                for _ in range(2)
            )
        )

    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_concurrent_same_host(hass: HomeAssistant) -> None:
    """Test concurrent user flows for the same host create a single entry."""
    flows = [
        await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        for _ in range(2)
    ]
    with patch(
        "homeassistant.components.google_wifi.config_flow.GoogleWifiAPI.async_update",
        side_effect=asyncio.Barrier(2).wait,
    ):
        await asyncio.gather(
            *(
                hass.config_entries.flow.async_configure(
                    flow["flow_id"], {CONF_HOST: "192.168.86.1"}
                )
                for flow in flows
            )
        )

    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


@pytest.mark.usefixtures("mock_default_status_response")
async def test_user_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test we abort if already configured."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: "192.168.86.1"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(("exception", "errors"), ROUTER_ERRORS)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_cannot_connect(
    hass: HomeAssistant,
    exception: Exception,
    errors: dict[str, str],
) -> None:
    """Test user flow reports each router failure."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    with patch(
        "homeassistant.components.google_wifi.config_flow.GoogleWifiAPI.async_update",
        side_effect=exception,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: "192.168.86.1"},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == errors

    with patch(
        "homeassistant.components.google_wifi.config_flow.GoogleWifiAPI.async_update",
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: "192.168.86.1"},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_invalid_host(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test a host that cannot form a status URL."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: "not a host"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "invalid_host"}
    assert len(mock_setup_entry.mock_calls) == 0

    with patch(
        "homeassistant.components.google_wifi.config_flow.GoogleWifiAPI.async_update",
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: "192.168.86.1"},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    "exception",
    [
        pytest.param(GoogleWifiConnectionError(), id="connection"),
        pytest.param(GoogleWifiTimeoutError(), id="timeout"),
        pytest.param(GoogleWifiHttpError(503), id="http"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_import_cannot_connect(
    hass: HomeAssistant,
    exception: Exception,
) -> None:
    """Test YAML import creates the entry when the router is unreachable."""
    with patch(
        "homeassistant.components.google_wifi.config_flow.GoogleWifiAPI.async_update",
        side_effect=exception,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_IMPORT},
            data=IMPORT_DATA,
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: "192.168.86.1"}


@pytest.mark.parametrize(
    ("exception", "reason"),
    [
        pytest.param(
            GoogleWifiInvalidHostError("not a host"), "invalid_host", id="host"
        ),
        pytest.param(GoogleWifiResponseError(), "invalid_response", id="response"),
        pytest.param(
            GoogleWifiDataValidationError({"setupState": "bad"}),
            "invalid_response",
            id="validation",
        ),
        pytest.param(GoogleWifiSessionError(), "unknown", id="session"),
        pytest.param(
            GoogleWifiClientError("Could not request status from the router."),
            "unknown",
            id="request",
        ),
        pytest.param(
            GoogleWifiException(
                "Something went wrong while reading the router status."
            ),
            "unknown",
            id="unexpected",
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_import_aborts(
    hass: HomeAssistant,
    exception: Exception,
    reason: str,
) -> None:
    """Test YAML import aborts on errors that a retry will not fix."""
    with patch(
        "homeassistant.components.google_wifi.config_flow.GoogleWifiAPI.async_update",
        side_effect=exception,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_IMPORT},
            data=IMPORT_DATA,
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_reconfigure_success(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test successful reconfiguration."""
    aioclient_mock.get(NEW_RESOURCE_URL, json=DEFAULT_RESPONSE)
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert (
        get_schema_suggested_value(result["data_schema"].schema, CONF_HOST)
        == "192.168.86.1"
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: NEW_HOST}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_HOST] == NEW_HOST
    await hass.async_block_till_done()
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("mock_setup_entry", "mock_default_status_response")
async def test_reconfigure_same_host(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test reconfiguring an entry to its current host succeeds."""
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "192.168.86.1"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"


@pytest.mark.parametrize(("exception", "errors"), ROUTER_ERRORS)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_error_recovery(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    exception: Exception,
    errors: dict[str, str],
) -> None:
    """Test reconfiguration can be retried after validation errors."""
    aioclient_mock.get(NEW_RESOURCE_URL, exc=exception)
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: NEW_HOST}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == errors
    assert mock_config_entry.data[CONF_HOST] == "192.168.86.1"

    aioclient_mock.clear_requests()
    aioclient_mock.get(NEW_RESOURCE_URL, json=DEFAULT_RESPONSE)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: NEW_HOST}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_HOST] == NEW_HOST


async def test_reconfigure_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reconfiguring to a host used by another entry aborts."""
    mock_config_entry.add_to_hass(hass)
    MockConfigEntry(domain=DOMAIN, data={CONF_HOST: NEW_HOST}).add_to_hass(hass)
    result = await mock_config_entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: NEW_HOST}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == "192.168.86.1"
