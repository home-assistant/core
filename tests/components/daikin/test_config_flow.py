"""Tests for the Daikin config flow."""

import asyncio
from collections.abc import Generator
from ipaddress import ip_address
import threading
import time
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

from aiohttp import ClientError, web_exceptions
from pydaikin.daikin_base import Appliance
from pydaikin.daikin_brp069 import DaikinBRP069
from pydaikin.daikin_brp072c import DaikinBRP072C
from pydaikin.daikin_skyfi import DaikinSkyFi
from pydaikin.exceptions import DaikinException, DaikinUnsupportedError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.daikin.const import DOMAIN, KEY_MAC
from homeassistant.config_entries import SOURCE_USER, SOURCE_ZEROCONF, ConfigEntryState
from homeassistant.const import CONF_API_KEY, CONF_HOST, CONF_PASSWORD, CONF_UUID
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

MAC = "AABBCCDDEEFF"
HOST = "127.0.0.1"
OTHER_MAC = "112233445566"
OTHER_HOST = "127.0.0.2"
UNSUPPORTED_DEVICE = {
    "mac": MAC,
    "type": "GPF",
    "protocol": "DGC",
    "ver": "2_6_3",
    "ip": HOST,
}
ZEROCONF_INFO = ZeroconfServiceInfo(
    ip_address=ip_address(HOST),
    ip_addresses=[ip_address(HOST)],
    hostname="mock_hostname",
    name="mock_name",
    port=None,
    properties={},
    type="mock_type",
)


def _zeroconf_info(host: str) -> ZeroconfServiceInfo:
    """Return zeroconf discovery info for a host."""
    return ZeroconfServiceInfo(
        ip_address=ip_address(host),
        ip_addresses=[ip_address(host)],
        hostname="mock_hostname",
        name="mock_name",
        port=None,
        properties={},
        type="mock_type",
    )


@pytest.fixture(autouse=True)
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.daikin.async_setup_entry", return_value=None
    ) as mock_setup:
        yield mock_setup


@pytest.fixture
def mock_daikin():
    """Mock pydaikin."""

    async def mock_daikin_factory(*args, **kwargs):
        """Mock the init function in pydaikin."""
        return Appliance

    with patch(
        "homeassistant.components.daikin.config_flow.DaikinFactory"
    ) as Appliance:
        type(Appliance).mac = PropertyMock(return_value="AABBCCDDEEFF")
        Appliance.side_effect = mock_daikin_factory
        yield Appliance


@pytest.fixture
def mock_daikin_discovery():
    """Mock pydaikin Discovery."""
    with patch("homeassistant.components.daikin.config_flow.Discovery") as Discovery:
        Discovery().poll.return_value = {
            "127.0.01": {"mac": "AABBCCDDEEFF", "id": "test", "ip": HOST}
        }.values()
        yield Discovery


@pytest.fixture
def mock_daikin_discovery_unsupported() -> Generator[MagicMock]:
    """Mock pydaikin Discovery returning an unsupported device."""
    with patch("homeassistant.components.daikin.config_flow.Discovery") as Discovery:
        Discovery().poll.return_value = {"127.0.0.1": UNSUPPORTED_DEVICE}.values()
        yield Discovery


@pytest.fixture
def mock_daikin_discovery_empty() -> Generator[MagicMock]:
    """Mock pydaikin Discovery returning no devices."""
    with patch("homeassistant.components.daikin.config_flow.Discovery") as Discovery:
        Discovery().poll.return_value = {}.values()
        yield Discovery


async def test_user(hass: HomeAssistant, mock_daikin) -> None:
    """Test user config."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: HOST},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == HOST
    assert result["data"][CONF_HOST] == HOST
    assert result["data"][KEY_MAC] == MAC
    assert result["result"].unique_id == MAC


async def test_abort_if_already_setup(hass: HomeAssistant, mock_daikin) -> None:
    """Test we abort if Daikin is already setup."""
    MockConfigEntry(domain="daikin", unique_id=MAC).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: HOST},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("s_effect", "reason"),
    [
        (TimeoutError, "cannot_connect"),
        (ClientError, "cannot_connect"),
        (web_exceptions.HTTPForbidden, "invalid_auth"),
        (DaikinException("Empty values."), "cannot_connect"),
        (DaikinException, "cannot_connect"),
        (Exception, "unknown"),
    ],
)
async def test_device_abort(
    hass: HomeAssistant,
    mock_daikin: MagicMock,
    s_effect: type[Exception] | Exception,
    reason: str,
) -> None:
    """Test device abort."""
    mock_daikin.side_effect = s_effect

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: HOST},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": reason}
    assert result["step_id"] == "user"

    mock_daikin.side_effect = AsyncMock(return_value=mock_daikin)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: HOST},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_unsupported_device(
    hass: HomeAssistant, mock_daikin: MagicMock
) -> None:
    """Test user flow aborts for a detected but unsupported device."""
    mock_daikin.side_effect = DaikinUnsupportedError("not supported")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: HOST},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unsupported_device"


@pytest.mark.usefixtures("mock_daikin")
async def test_api_password_abort(hass: HomeAssistant) -> None:
    """Test device abort."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: HOST, CONF_API_KEY: "aa", CONF_PASSWORD: "aa"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "api_password"}
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: HOST},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("user_input", "key", "password"),
    [
        ({CONF_API_KEY: "secret"}, "secret", None),
        ({CONF_PASSWORD: "secret"}, None, "secret"),
    ],
)
async def test_user_with_credentials(
    hass: HomeAssistant,
    mock_daikin: MagicMock,
    user_input: dict[str, str],
    key: str | None,
    password: str | None,
) -> None:
    """Test user config with an API key (BRP072C) or a password (SKYFi)."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: HOST, **user_input},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    # A uuid is generated only together with an API key
    uuid = mock_daikin.call_args.kwargs["uuid"]
    assert bool(uuid) is bool(key)
    assert mock_daikin.call_args.kwargs["key"] == key
    assert mock_daikin.call_args.kwargs["password"] == password
    assert result["data"] == {
        CONF_HOST: HOST,
        KEY_MAC: MAC,
        CONF_API_KEY: key,
        CONF_UUID: uuid,
        CONF_PASSWORD: password,
    }
    assert result["result"].unique_id == MAC


def _entry_with_credentials(
    hass: HomeAssistant,
    credentials: dict[str, str],
    state: ConfigEntryState = ConfigEntryState.SETUP_ERROR,
    unique_id: str = MAC,
) -> MockConfigEntry:
    """Add an entry whose adapter uses an API key or a password."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=unique_id,
        title=HOST,
        data={
            CONF_HOST: HOST,
            KEY_MAC: MAC,
            CONF_API_KEY: None,
            CONF_UUID: None,
            CONF_PASSWORD: None,
            **credentials,
        },
        state=state,
    )
    entry.add_to_hass(hass)
    return entry


def _adapter(adapter: type[Appliance], mac: str = MAC) -> AsyncMock:
    """Return a factory that finds an adapter of the given type."""
    return AsyncMock(return_value=MagicMock(spec=adapter, mac=mac))


@pytest.mark.parametrize(
    "state",
    [
        ConfigEntryState.NOT_LOADED,
        ConfigEntryState.SETUP_ERROR,
        ConfigEntryState.SETUP_RETRY,
    ],
)
@pytest.mark.parametrize(
    ("adapter", "credentials", "user_input", "key", "uuid", "password"),
    [
        (
            DaikinBRP072C,
            {CONF_API_KEY: "old", CONF_UUID: "stored-uuid"},
            {CONF_API_KEY: "new"},
            "new",
            "stored-uuid",
            None,
        ),
        (
            DaikinBRP072C,
            {CONF_API_KEY: "old"},
            {CONF_API_KEY: "new"},
            "new",
            "new-uuid",
            None,
        ),
        (
            DaikinBRP072C,
            {CONF_API_KEY: "same", CONF_UUID: "stored-uuid"},
            {CONF_API_KEY: "same"},
            "same",
            "stored-uuid",
            None,
        ),
        (
            DaikinSkyFi,
            {CONF_PASSWORD: "old"},
            {CONF_PASSWORD: "new"},
            None,
            None,
            "new",
        ),
        (
            DaikinSkyFi,
            {CONF_PASSWORD: "same"},
            {CONF_PASSWORD: "same"},
            None,
            None,
            "same",
        ),
    ],
    ids=[
        "api_key",
        "api_key_without_uuid",
        "api_key_unchanged",
        "password",
        "password_unchanged",
    ],
)
async def test_reauth(
    hass: HomeAssistant,
    mock_daikin: MagicMock,
    mock_setup_entry: AsyncMock,
    state: ConfigEntryState,
    adapter: type[Appliance],
    credentials: dict[str, str],
    user_input: dict[str, str],
    key: str | None,
    uuid: str | None,
    password: str | None,
) -> None:
    """Test reauth asks for the stored kind of credential and reloads once."""
    entry = _entry_with_credentials(hass, credentials, state)
    mock_daikin.side_effect = _adapter(adapter)

    result = await entry.start_reauth_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert list(result["data_schema"].schema) == list(user_input)
    assert result["description_placeholders"] == {"host": HOST, "name": HOST}

    with patch(
        "homeassistant.components.daikin.config_flow.uuid4", return_value="new-uuid"
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=user_input
        )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_daikin.call_args.args[0] == HOST
    assert mock_daikin.call_args.kwargs["key"] == key
    assert mock_daikin.call_args.kwargs["uuid"] == uuid
    assert mock_daikin.call_args.kwargs["password"] == password
    assert entry.data == {
        CONF_HOST: HOST,
        KEY_MAC: MAC,
        CONF_API_KEY: key,
        CONF_UUID: uuid,
        CONF_PASSWORD: password,
    }
    assert len(mock_setup_entry.mock_calls) == 1
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    ("credentials", "field", "adapter"),
    [
        ({CONF_API_KEY: "old", CONF_UUID: "uuid"}, CONF_API_KEY, DaikinBRP072C),
        ({CONF_PASSWORD: "old"}, CONF_PASSWORD, DaikinSkyFi),
    ],
    ids=["api_key", "password"],
)
@pytest.mark.parametrize(
    ("s_effect", "reason"),
    [
        (web_exceptions.HTTPForbidden, "invalid_auth"),
        (TimeoutError, "cannot_connect"),
        (ClientError, "cannot_connect"),
        (DaikinException, "cannot_connect"),
        (Exception, "unknown"),
        # The library found an adapter type that takes no credential
        (_adapter(DaikinBRP069), "cannot_connect"),
    ],
    ids=[
        "forbidden",
        "timeout",
        "client_error",
        "daikin_exception",
        "unknown",
        "unauthenticated_fallback",
    ],
)
async def test_reauth_errors(
    hass: HomeAssistant,
    mock_daikin: MagicMock,
    mock_setup_entry: AsyncMock,
    credentials: dict[str, str],
    field: str,
    adapter: type[Appliance],
    s_effect: type[Exception] | AsyncMock,
    reason: str,
) -> None:
    """Test reauth shows the error, keeps the entry and recovers."""
    entry = _entry_with_credentials(hass, credentials)
    data = dict(entry.data)
    result = await entry.start_reauth_flow(hass)

    mock_daikin.side_effect = s_effect
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={field: "wrong"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": reason}
    assert entry.data == data
    assert len(mock_setup_entry.mock_calls) == 0

    mock_daikin.side_effect = _adapter(adapter)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={field: "new"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data == {**data, field: "new"}
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    ("adapter", "credentials", "field"),
    [
        (DaikinBRP072C, {CONF_API_KEY: "old", CONF_UUID: "uuid"}, CONF_API_KEY),
        (DaikinSkyFi, {CONF_PASSWORD: "old"}, CONF_PASSWORD),
    ],
    ids=["api_key", "password"],
)
async def test_reauth_empty_credential(
    hass: HomeAssistant,
    mock_daikin: MagicMock,
    mock_setup_entry: AsyncMock,
    adapter: type[Appliance],
    credentials: dict[str, str],
    field: str,
) -> None:
    """Test reauth rejects an empty credential without contacting the adapter."""
    entry = _entry_with_credentials(hass, credentials)
    data = dict(entry.data)
    result = await entry.start_reauth_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={field: ""}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "invalid_auth"}
    assert len(mock_daikin.mock_calls) == 0
    assert entry.data == data
    assert len(mock_setup_entry.mock_calls) == 0

    mock_daikin.side_effect = _adapter(adapter)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={field: "new"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data == {**data, field: "new"}
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize("stored_uuid", [None, ""])
async def test_reauth_keeps_new_uuid(
    hass: HomeAssistant,
    mock_daikin: MagicMock,
    mock_setup_entry: AsyncMock,
    stored_uuid: str | None,
) -> None:
    """Test reauth uses one new UUID for all attempts of an entry without one."""
    entry = _entry_with_credentials(hass, {CONF_API_KEY: "old", CONF_UUID: stored_uuid})
    result = await entry.start_reauth_flow(hass)

    with patch(
        "homeassistant.components.daikin.config_flow.uuid4",
        side_effect=["first-uuid", "second-uuid"],
    ):
        mock_daikin.side_effect = web_exceptions.HTTPForbidden
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_API_KEY: "wrong"}
        )
        assert result["errors"] == {"base": "invalid_auth"}
        assert entry.data[CONF_UUID] == stored_uuid

        mock_daikin.side_effect = _adapter(DaikinBRP072C)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_API_KEY: "new"}
        )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert [call.kwargs["uuid"] for call in mock_daikin.call_args_list] == [
        "first-uuid",
        "first-uuid",
    ]
    assert entry.data[CONF_UUID] == "first-uuid"


async def test_reauth_host_unique_id(
    hass: HomeAssistant, mock_daikin: MagicMock, mock_setup_entry: AsyncMock
) -> None:
    """Test reauth of a SKYFi entry, which is identified by its host."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=HOST,
        title=HOST,
        data={
            CONF_HOST: HOST,
            KEY_MAC: HOST,
            CONF_API_KEY: None,
            CONF_UUID: None,
            CONF_PASSWORD: "old",
        },
        state=ConfigEntryState.SETUP_ERROR,
    )
    entry.add_to_hass(hass)
    mock_daikin.side_effect = _adapter(DaikinSkyFi, HOST)
    result = await entry.start_reauth_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_PASSWORD: "new"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.unique_id == HOST
    assert entry.data[CONF_PASSWORD] == "new"
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    ("unique_id", "stored_mac"),
    [
        ("aa:bb:cc:dd:ee:ff", "aa:bb:cc:dd:ee:ff"),
        (HOST, MAC),
        (HOST, "aa:bb:cc:dd:ee:ff"),
    ],
    ids=["formatted_mac", "host", "host_and_formatted_mac"],
)
async def test_reauth_unique_id_before_migration(
    hass: HomeAssistant,
    mock_daikin: MagicMock,
    mock_setup_entry: AsyncMock,
    unique_id: str,
    stored_mac: str,
) -> None:
    """Test reauth of an entry whose unique ID setup has not migrated yet."""
    entry = _entry_with_credentials(
        hass,
        {KEY_MAC: stored_mac, CONF_API_KEY: "old", CONF_UUID: "uuid"},
        unique_id=unique_id,
    )
    data = dict(entry.data)
    mock_daikin.side_effect = _adapter(DaikinBRP072C)
    result = await entry.start_reauth_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_KEY: "new"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.unique_id == unique_id
    assert entry.data == {**data, CONF_API_KEY: "new"}
    assert len(mock_setup_entry.mock_calls) == 1


async def test_reauth_unique_id_before_migration_other_device(
    hass: HomeAssistant, mock_daikin: MagicMock, mock_setup_entry: AsyncMock
) -> None:
    """Test reauth of an entry with a host as unique ID rejects another device."""
    entry = _entry_with_credentials(
        hass, {CONF_API_KEY: "old", CONF_UUID: "uuid"}, unique_id=HOST
    )
    data = dict(entry.data)
    mock_daikin.side_effect = _adapter(DaikinBRP072C, "112233445566")
    result = await entry.start_reauth_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_KEY: "new"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert entry.data == data
    assert len(mock_setup_entry.mock_calls) == 0


@pytest.mark.parametrize(
    ("mac", "s_effect", "reason"),
    [
        ("112233445566", None, "unique_id_mismatch"),
        (MAC, DaikinUnsupportedError("not supported"), "unsupported_device"),
    ],
    ids=["other_device", "unsupported_device"],
)
async def test_reauth_abort(
    hass: HomeAssistant,
    mock_daikin: MagicMock,
    mock_setup_entry: AsyncMock,
    mac: str,
    s_effect: Exception | None,
    reason: str,
) -> None:
    """Test reauth aborts and keeps the entry if another device answers."""
    entry = _entry_with_credentials(hass, {CONF_API_KEY: "old", CONF_UUID: "uuid"})
    data = dict(entry.data)
    mock_daikin.side_effect = s_effect or _adapter(DaikinBRP072C, mac)
    result = await entry.start_reauth_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_API_KEY: "new"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert entry.data == data
    assert len(mock_setup_entry.mock_calls) == 0


@pytest.mark.parametrize(
    ("source", "data", "unique_id"),
    [
        (
            SOURCE_ZEROCONF,
            ZEROCONF_INFO,
            MAC,
        ),
    ],
)
async def test_discovery_zeroconf(
    hass: HomeAssistant, mock_daikin, mock_daikin_discovery, source, data, unique_id
) -> None:
    """Test discovery/zeroconf step."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": source},
        data=data,
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    MockConfigEntry(domain="daikin", unique_id=unique_id).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER, "unique_id": unique_id}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: HOST},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": source},
        data=data,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_in_progress"


@pytest.mark.usefixtures("mock_daikin", "mock_daikin_discovery")
async def test_discovery_zeroconf_create_entry(hass: HomeAssistant) -> None:
    """Test a discovered device is added after confirming the form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=ZEROCONF_INFO
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: HOST},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == HOST
    assert result["data"] == {
        CONF_HOST: HOST,
        KEY_MAC: MAC,
        CONF_API_KEY: None,
        CONF_UUID: None,
        CONF_PASSWORD: None,
    }
    assert result["result"].unique_id == MAC


@pytest.mark.parametrize(
    ("user_input", "key", "uuid", "password"),
    [
        ({CONF_API_KEY: "secret"}, "secret", "new-uuid", None),
        ({CONF_PASSWORD: "secret"}, None, None, "secret"),
    ],
    ids=["api_key", "password"],
)
@pytest.mark.usefixtures("mock_daikin_discovery")
async def test_discovery_zeroconf_invalid_auth(
    hass: HomeAssistant,
    mock_daikin: MagicMock,
    user_input: dict[str, str],
    key: str | None,
    uuid: str | None,
    password: str | None,
) -> None:
    """Test a discovered device is added with a credential after a rejection."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=ZEROCONF_INFO
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    mock_daikin.side_effect = web_exceptions.HTTPForbidden
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: HOST},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "invalid_auth"}

    mock_daikin.side_effect = AsyncMock(return_value=mock_daikin)
    with patch(
        "homeassistant.components.daikin.config_flow.uuid4", return_value="new-uuid"
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: HOST, **user_input},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == HOST
    assert result["data"] == {
        CONF_HOST: HOST,
        KEY_MAC: MAC,
        CONF_API_KEY: key,
        CONF_UUID: uuid,
        CONF_PASSWORD: password,
    }
    assert result["result"].unique_id == MAC
    # The credential and the terminal UUID must reach the adapter
    assert mock_daikin.call_count == 2
    assert mock_daikin.call_args.args[0] == HOST
    assert mock_daikin.call_args.kwargs["key"] == key
    assert mock_daikin.call_args.kwargs["uuid"] == uuid
    assert mock_daikin.call_args.kwargs["password"] == password


@pytest.mark.usefixtures("mock_daikin")
async def test_discovery_zeroconf_runs_in_executor(hass: HomeAssistant) -> None:
    """Test the blocking UDP discovery runs off the event loop thread."""
    threads: list[int] = []

    def mock_discovery() -> MagicMock:
        threads.append(threading.get_ident())
        discovery = MagicMock()

        def mock_poll(ip: str) -> list[dict[str, str]]:
            threads.append(threading.get_ident())
            return [{"mac": MAC, "id": "test", "ip": ip}]

        discovery.poll.side_effect = mock_poll
        return discovery

    with patch(
        "homeassistant.components.daikin.config_flow.Discovery",
        side_effect=mock_discovery,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_ZEROCONF}, data=ZEROCONF_INFO
        )

    assert result["type"] is FlowResultType.FORM
    assert len(threads) == 2
    assert threading.get_ident() not in threads


@pytest.mark.usefixtures("mock_daikin")
async def test_discovery_zeroconf_polls_serialized(hass: HomeAssistant) -> None:
    """Test concurrent zeroconf flows do not poll at the same time."""
    lock = threading.Lock()
    active = 0
    max_active = 0

    def mock_poll(ip: str) -> list[dict[str, str]]:
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
        # Keep the poll busy long enough for an unserialized one to overlap
        time.sleep(0.1)
        with lock:
            active -= 1
        return [{"mac": ip, "id": "test", "ip": ip}]

    with patch("homeassistant.components.daikin.config_flow.Discovery") as discovery:
        discovery.return_value.poll.side_effect = mock_poll
        results = await asyncio.gather(
            *(
                hass.config_entries.flow.async_init(
                    DOMAIN,
                    context={"source": SOURCE_ZEROCONF},
                    data=_zeroconf_info(host),
                )
                for host in ("127.0.0.1", "127.0.0.2")
            )
        )

    assert [result["type"] for result in results] == [FlowResultType.FORM] * 2
    assert discovery.return_value.poll.call_count == 2
    assert max_active == 1


@pytest.mark.parametrize(
    "devices",
    [
        pytest.param(
            [
                {"mac": "000000000001", "ip": "127.0.0.3"},
                {"mac": MAC, "ip": HOST},
                {"mac": OTHER_MAC, "ip": OTHER_HOST},
            ],
            id="several_replies",
        ),
        pytest.param(
            [{"mac": OTHER_MAC, "ip": OTHER_HOST}, {"mac": MAC, "ip": HOST}],
            id="unrelated_reply_first",
        ),
        pytest.param(
            [{"mac": OTHER_MAC}, {"mac": MAC, "ip": HOST}],
            id="reply_without_sender_first",
        ),
        pytest.param(
            [
                UNSUPPORTED_DEVICE | {"mac": OTHER_MAC, "ip": OTHER_HOST},
                {"mac": MAC, "ip": HOST},
            ],
            id="unrelated_unsupported_reply_first",
        ),
    ],
)
@pytest.mark.usefixtures("mock_daikin")
async def test_discovery_zeroconf_takes_reply_of_host(
    hass: HomeAssistant,
    mock_daikin_discovery: MagicMock,
    devices: list[dict[str, str]],
) -> None:
    """Test only the reply sent by the discovered host identifies the device."""
    mock_daikin_discovery.return_value.poll.return_value = devices

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=ZEROCONF_INFO
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    flow = hass.config_entries.flow.async_get(result["flow_id"])
    assert flow["context"]["unique_id"] == MAC
    mock_daikin_discovery.return_value.poll.assert_called_once_with(ip=HOST)


@pytest.mark.parametrize(
    "devices",
    [
        pytest.param([{"mac": OTHER_MAC, "ip": OTHER_HOST}], id="reply_of_other_host"),
        pytest.param([{"mac": MAC}], id="reply_without_sender"),
        pytest.param(
            [{"mac": MAC, "ip": HOST}, {"mac": OTHER_MAC, "ip": HOST}],
            id="ambiguous_replies",
        ),
    ],
)
async def test_discovery_zeroconf_no_reply_of_host(
    hass: HomeAssistant,
    mock_daikin: MagicMock,
    mock_daikin_discovery: MagicMock,
    devices: list[dict[str, str]],
) -> None:
    """Test zeroconf aborts without exactly one reply sent by the discovered host."""
    mock_daikin_discovery.return_value.poll.return_value = devices

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=ZEROCONF_INFO
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"
    mock_daikin_discovery.return_value.poll.assert_called_once_with(ip=HOST)
    mock_daikin.assert_not_called()


@pytest.mark.parametrize(
    "devices",
    [
        pytest.param(
            [{"mac": OTHER_MAC, "ip": OTHER_HOST}, UNSUPPORTED_DEVICE],
            id="unrelated_reply_first",
        ),
        pytest.param(
            [UNSUPPORTED_DEVICE, {"mac": OTHER_MAC, "ip": OTHER_HOST}],
            id="unrelated_reply_last",
        ),
    ],
)
async def test_discovery_zeroconf_unsupported_device_with_other_reply(
    hass: HomeAssistant,
    mock_daikin_discovery: MagicMock,
    devices: list[dict[str, str]],
) -> None:
    """Test a supported device answering as well does not hide an unsupported one."""
    mock_daikin_discovery.return_value.poll.return_value = devices

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=ZEROCONF_INFO
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unsupported_device"


async def test_discovery_zeroconf_unsupported_device(
    hass: HomeAssistant, mock_daikin_discovery_unsupported: MagicMock
) -> None:
    """Test zeroconf aborts for a detected but unsupported device."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_ZEROCONF},
        data=ZEROCONF_INFO,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unsupported_device"


async def test_discovery_zeroconf_cannot_connect(
    hass: HomeAssistant, mock_daikin_discovery_empty: MagicMock
) -> None:
    """Test zeroconf aborts when no device is discovered."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_ZEROCONF},
        data=ZEROCONF_INFO,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


@pytest.mark.usefixtures("mock_daikin", "mock_daikin_discovery")
async def test_discovery_zeroconf_updates_host(hass: HomeAssistant) -> None:
    """Test a configured unit found at a new address gets the new host."""
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=MAC, data={CONF_HOST: "10.0.0.9", KEY_MAC: MAC}
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=ZEROCONF_INFO
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == HOST


@pytest.mark.usefixtures("mock_daikin", "mock_daikin_discovery")
@pytest.mark.parametrize("credential", [CONF_API_KEY, CONF_PASSWORD])
async def test_discovery_zeroconf_keeps_host_with_credentials(
    hass: HomeAssistant, credential: str
) -> None:
    """Test a unit with credentials is not moved to a discovered address."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MAC,
        data={CONF_HOST: "10.0.0.9", KEY_MAC: MAC, credential: "secret"},
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=ZEROCONF_INFO
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == "10.0.0.9"


@pytest.mark.usefixtures("mock_daikin", "mock_daikin_discovery")
@pytest.mark.parametrize("credential", [CONF_API_KEY, CONF_PASSWORD])
async def test_discovery_zeroconf_reloads_retrying_entry_with_credentials(
    hass: HomeAssistant, credential: str
) -> None:
    """Test a retrying unit with credentials is reloaded when rediscovered."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MAC,
        data={CONF_HOST: HOST, KEY_MAC: MAC, credential: "secret"},
    )
    entry.add_to_hass(hass)
    entry.mock_state(hass, ConfigEntryState.SETUP_RETRY)

    with patch.object(
        hass.config_entries, "async_schedule_reload"
    ) as async_schedule_reload:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_ZEROCONF}, data=ZEROCONF_INFO
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == HOST
    async_schedule_reload.assert_called_once_with(entry.entry_id)
