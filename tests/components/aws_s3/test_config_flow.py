"""Test the AWS S3 config flow."""

from typing import Any
from unittest.mock import AsyncMock, patch

from botocore.exceptions import (
    ClientError,
    CredentialRetrievalError,
    EndpointConnectionError,
    NoCredentialsError,
    ParamValidationError,
    PartialCredentialsError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.aws_s3.const import (
    CONF_ACCESS_KEY_ID,
    CONF_BUCKET,
    CONF_ENDPOINT_URL,
    CONF_SECRET_ACCESS_KEY,
    DOMAIN,
)
from homeassistant.const import CONF_PREFIX
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .const import (
    CONFIG_ENTRY_DATA,
    CONFIG_ENTRY_DATA_DEFAULT_CREDENTIALS,
    USER_INPUT,
    USER_INPUT_DEFAULT_CREDENTIALS,
)


async def _async_start_flow(
    hass: HomeAssistant,
    user_input: dict[str, Any] | None = None,
) -> FlowResultType:
    """Initialize the config flow."""
    if user_input is None:
        user_input = USER_INPUT

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    return await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input,
    )


@pytest.mark.parametrize(
    ("user_input", "expected_title", "expected_data"),
    [
        (USER_INPUT, "test", CONFIG_ENTRY_DATA),
        (
            USER_INPUT | {CONF_PREFIX: "my-prefix"},
            "test - my-prefix",
            USER_INPUT | {CONF_PREFIX: "my-prefix"},
        ),
        (
            USER_INPUT | {CONF_PREFIX: "/backups/"},
            "test - backups",
            CONFIG_ENTRY_DATA | {CONF_PREFIX: "backups"},
        ),
        (
            USER_INPUT | {CONF_PREFIX: "/"},
            "test",
            CONFIG_ENTRY_DATA,
        ),
        (
            USER_INPUT | {CONF_PREFIX: "my-prefix/"},
            "test - my-prefix",
            CONFIG_ENTRY_DATA | {CONF_PREFIX: "my-prefix"},
        ),
    ],
    ids=[
        "no_prefix",
        "with_prefix",
        "with_leading_and_trailing_slash",
        "only_slash",
        "with_trailing_slash",
    ],
)
async def test_flow(
    hass: HomeAssistant,
    user_input: dict,
    expected_title: str,
    expected_data: dict,
) -> None:
    """Test config flow with and without prefix, including prefix normalization."""
    create_client = AsyncMock(name="create_client")
    create_client.__aenter__.return_value.head_bucket.return_value = {}

    with patch(
        "homeassistant.components.aws_s3.config_flow.AioSession.create_client",
        return_value=create_client,
    ) as patched_create_client:
        result = await _async_start_flow(hass, user_input)

        assert patched_create_client.call_args.kwargs["config"].warm_up_loader_caches

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == expected_title
    assert result["data"] == expected_data


@pytest.mark.parametrize(
    ("user_input", "expected_title", "expected_data"),
    [
        (
            USER_INPUT_DEFAULT_CREDENTIALS,
            "test",
            CONFIG_ENTRY_DATA_DEFAULT_CREDENTIALS,
        ),
        (
            USER_INPUT_DEFAULT_CREDENTIALS
            | {
                CONF_ACCESS_KEY_ID: "TestTestTestTestTest",
                CONF_SECRET_ACCESS_KEY: "TestTestTestTestTestTestTestTestTestTest",
            },
            "test",
            CONFIG_ENTRY_DATA_DEFAULT_CREDENTIALS,
        ),
    ],
    ids=["without_keys", "keys_are_discarded"],
)
async def test_flow_default_credentials(
    hass: HomeAssistant,
    user_input: dict,
    expected_title: str,
    expected_data: dict,
) -> None:
    """Test config flow letting Boto3 resolve the credentials."""
    create_client = AsyncMock(name="create_client")
    create_client.__aenter__.return_value.head_bucket.return_value = {}

    with patch(
        "homeassistant.components.aws_s3.config_flow.AioSession.create_client",
        return_value=create_client,
    ) as patched_create_client:
        result = await _async_start_flow(hass, user_input)

    # The keys are dropped even when they were typed in, so the bucket is
    # validated with the same identity the entry will use later
    assert "aws_access_key_id" not in patched_create_client.call_args.kwargs
    assert "aws_secret_access_key" not in patched_create_client.call_args.kwargs

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == expected_title
    assert result["data"] == expected_data


@pytest.mark.parametrize(
    "user_input",
    [
        {key: value for key, value in USER_INPUT.items() if key != CONF_ACCESS_KEY_ID},
        {
            key: value
            for key, value in USER_INPUT.items()
            if key != CONF_SECRET_ACCESS_KEY
        },
    ],
    ids=["without_access_key_id", "without_secret_access_key"],
)
async def test_flow_missing_credentials(
    hass: HomeAssistant,
    user_input: dict,
) -> None:
    """Test config flow without keys and without using the default credentials."""
    result = await _async_start_flow(hass, user_input)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "credentials_required"}

    # Fix and finish the test
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        USER_INPUT,
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "test"
    assert result["data"] == CONFIG_ENTRY_DATA


@pytest.mark.parametrize(
    ("exception", "errors"),
    [
        (
            ParamValidationError(report="Invalid bucket name"),
            {CONF_BUCKET: "invalid_bucket_name"},
        ),
        (NoCredentialsError(), {"base": "invalid_credentials"}),
        (
            PartialCredentialsError(provider="env", cred_var="AWS_SECRET_ACCESS_KEY"),
            {"base": "invalid_credentials"},
        ),
        (
            CredentialRetrievalError(provider="ECS", error_msg="Endpoint is down"),
            {"base": "cannot_connect"},
        ),
        (
            ClientError(
                error_response={"Error": {"Code": "SlowDown"}},
                operation_name="head_bucket",
            ),
            {"base": "cannot_connect"},
        ),
        (ValueError(), {CONF_ENDPOINT_URL: "invalid_endpoint_url"}),
        (
            EndpointConnectionError(endpoint_url="http://example.com"),
            {CONF_ENDPOINT_URL: "cannot_connect"},
        ),
    ],
)
async def test_flow_create_client_errors(
    hass: HomeAssistant,
    exception: Exception,
    errors: dict[str, str],
) -> None:
    """Test config flow errors."""
    with patch(
        "aiobotocore.session.AioSession.create_client",
        side_effect=exception,
    ):
        result = await _async_start_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == errors

    # Fix and finish the test
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        USER_INPUT,
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "test"
    assert result["data"] == CONFIG_ENTRY_DATA


async def test_flow_head_bucket_error(
    hass: HomeAssistant,
    mock_client: AsyncMock,
) -> None:
    """Test setup_entry error when calling head_bucket."""
    mock_client.head_bucket.side_effect = ClientError(
        error_response={"Error": {"Code": "InvalidAccessKeyId"}},
        operation_name="head_bucket",
    )
    result = await _async_start_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_credentials"}

    # Fix and finish the test
    mock_client.head_bucket.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        USER_INPUT,
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "test"
    assert result["data"] == CONFIG_ENTRY_DATA


async def test_abort_if_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test we abort if the account is already configured."""
    mock_config_entry.add_to_hass(hass)
    result = await _async_start_flow(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("endpoint_url"),
    [
        ("@@@"),
        ("http://example.com"),
    ],
)
async def test_flow_create_not_aws_endpoint(
    hass: HomeAssistant, endpoint_url: str
) -> None:
    """Test config flow with a not aws endpoint should raise an error."""
    result = await _async_start_flow(
        hass, USER_INPUT | {CONF_ENDPOINT_URL: endpoint_url}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_ENDPOINT_URL: "invalid_endpoint_url"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        USER_INPUT,
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "test"
    assert result["data"] == CONFIG_ENTRY_DATA


async def test_abort_if_already_configured_with_same_prefix(
    hass: HomeAssistant,
    mock_client: AsyncMock,
) -> None:
    """Test we abort if same bucket, endpoint, and prefix are already configured."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=CONFIG_ENTRY_DATA | {CONF_PREFIX: "my-prefix"},
    )
    entry.add_to_hass(hass)
    result = await _async_start_flow(hass, USER_INPUT | {CONF_PREFIX: "my-prefix"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_abort_if_entry_without_prefix(
    hass: HomeAssistant,
    mock_client: AsyncMock,
) -> None:
    """Test we abort if an entry without prefix matches bucket and endpoint."""
    # Entry without CONF_PREFIX in data (empty prefix is not persisted)
    entry = MockConfigEntry(domain=DOMAIN, data=CONFIG_ENTRY_DATA)
    entry.add_to_hass(hass)
    # Try to configure the same bucket/endpoint with an empty prefix
    result = await _async_start_flow(hass, USER_INPUT)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_no_abort_if_different_prefix(
    hass: HomeAssistant,
    mock_client: AsyncMock,
) -> None:
    """Test we do not abort when same bucket+endpoint but a different prefix is used."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=CONFIG_ENTRY_DATA | {CONF_PREFIX: "prefix-a"},
    )
    entry.add_to_hass(hass)
    result = await _async_start_flow(hass, USER_INPUT | {CONF_PREFIX: "prefix-b"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_PREFIX] == "prefix-b"
