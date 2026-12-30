"""Tests for the Daikin config flow."""

import asyncio
from collections.abc import Generator
from ipaddress import ip_address
import threading
import time
from unittest.mock import ANY, AsyncMock, MagicMock, PropertyMock, patch

from aiohttp import ClientError, web_exceptions
from pydaikin.exceptions import DaikinException, DaikinUnsupportedError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.daikin.const import DOMAIN, KEY_MAC
from homeassistant.config_entries import SOURCE_USER, SOURCE_ZEROCONF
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


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a Daikin config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=HOST,
        unique_id=MAC,
        data={
            CONF_HOST: HOST,
            KEY_MAC: MAC,
            CONF_API_KEY: None,
            CONF_UUID: None,
            CONF_PASSWORD: None,
        },
    )


@pytest.mark.usefixtures("mock_daikin")
async def test_reconfigure(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test reconfiguring the Daikin device."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: "127.0.0.2", CONF_API_KEY: "secret"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data == {
        CONF_HOST: "127.0.0.2",
        KEY_MAC: MAC,
        CONF_API_KEY: "secret",
        CONF_UUID: ANY,
        CONF_PASSWORD: None,
    }


@pytest.mark.parametrize(
    ("side_effect", "reason"),
    [
        pytest.param(TimeoutError, "cannot_connect", id="timeout"),
        pytest.param(ClientError, "cannot_connect", id="client_error"),
        pytest.param(web_exceptions.HTTPForbidden, "invalid_auth", id="invalid_auth"),
        pytest.param(DaikinException, "cannot_connect", id="daikin_exception"),
        pytest.param(Exception, "unknown", id="unknown"),
    ],
)
async def test_reconfigure_errors(
    hass: HomeAssistant,
    mock_daikin: MagicMock,
    mock_config_entry: MockConfigEntry,
    side_effect: type[Exception],
    reason: str,
) -> None:
    """Test reconfigure errors are shown and the flow can recover."""
    mock_config_entry.add_to_hass(hass)
    original_side_effect = mock_daikin.side_effect
    mock_daikin.side_effect = side_effect

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_HOST: "127.0.0.2"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": reason}

    mock_daikin.side_effect = original_side_effect
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_HOST: "127.0.0.2"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_HOST] == "127.0.0.2"


@pytest.mark.usefixtures("mock_daikin")
async def test_reconfigure_api_password(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test reconfiguring with both an API key and a password shows an error."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: "127.0.0.2", CONF_API_KEY: "aa", CONF_PASSWORD: "aa"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": "api_password"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_HOST: "127.0.0.2", CONF_PASSWORD: "aa"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_PASSWORD] == "aa"


@pytest.mark.usefixtures("mock_daikin")
async def test_reconfigure_unique_id_mismatch(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test reconfiguring to a different device aborts."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, unique_id="other")

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_HOST: "127.0.0.2"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert mock_config_entry.data[CONF_HOST] == HOST


@pytest.mark.parametrize(
    ("device_mac", "user_input"),
    [
        pytest.param(MAC, {CONF_HOST: "127.0.0.2"}, id="new_host"),
        # The device can report its host as MAC, which matches this entry itself
        pytest.param(
            HOST,
            {CONF_HOST: HOST, CONF_PASSWORD: "password"},
            id="mac_falls_back_to_host",
        ),
    ],
)
async def test_reconfigure_host_based_unique_id(
    hass: HomeAssistant,
    mock_daikin: MagicMock,
    device_mac: str,
    user_input: dict[str, str],
) -> None:
    """Test reconfiguring an entry with a host based unique ID keeps it."""
    type(mock_daikin).mac = PropertyMock(return_value=device_mac)
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=HOST, data={CONF_HOST: HOST, KEY_MAC: HOST}
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=user_input
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_HOST] == user_input[CONF_HOST]
    # Left for the migration on setup, which renames the entities
    assert entry.unique_id == HOST
    assert entry.data[KEY_MAC] == HOST


@pytest.mark.usefixtures("mock_daikin")
async def test_reconfigure_host_based_unique_id_already_configured(
    hass: HomeAssistant,
) -> None:
    """Test reconfiguring a host based entry to the host of another entry aborts."""
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=HOST, data={CONF_HOST: HOST, KEY_MAC: HOST}
    )
    entry.add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN, unique_id=MAC, data={CONF_HOST: "127.0.0.2", KEY_MAC: MAC}
    ).add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_HOST: "127.0.0.2"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == HOST


@pytest.mark.usefixtures("mock_daikin")
async def test_reconfigure_host_based_unique_id_mac_already_configured(
    hass: HomeAssistant,
) -> None:
    """Test reconfiguring a host based entry to a device owned by another entry aborts."""
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=HOST, data={CONF_HOST: HOST, KEY_MAC: HOST}
    )
    entry.add_to_hass(hass)
    # The other entry stores a stale host, so only the MAC identifies the device
    MockConfigEntry(
        domain=DOMAIN, unique_id=MAC, data={CONF_HOST: "daikin.local", KEY_MAC: MAC}
    ).add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_HOST: "127.0.0.2"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == HOST
