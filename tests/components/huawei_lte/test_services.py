"""Tests for the Huawei LTE SMS actions."""

from typing import Any
from unittest.mock import MagicMock, call, patch

from huawei_lte_api.exceptions import (
    ResponseErrorException,
    ResponseErrorLoginRequiredException,
)
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser
from requests.exceptions import ReadTimeout
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.huawei_lte.const import CONF_UNAUTHENTICATED_MODE, DOMAIN
from homeassistant.components.huawei_lte.services import (
    HuaweiLteService,
    HuaweiLteServiceArgument,
)
from homeassistant.const import CONF_URL, CommonServiceArgument
from homeassistant.core import Context, HomeAssistant, ServiceResponse
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)

from . import magic_client

MOCK_CONF_URL = "http://huawei-lte.example.com"

MODIFY_ACTIONS = [
    pytest.param(
        HuaweiLteService.MARK_SMS_READ, "set_read", "sms_mark_read_failed", id="read"
    ),
    pytest.param(
        HuaweiLteService.DELETE_SMS, "delete_sms", "sms_delete_failed", id="delete"
    ),
]


@pytest.fixture
def client() -> MagicMock:
    """Return a mocked router client."""
    return magic_client()


@pytest.fixture
def options() -> dict[str, Any]:
    """Return the config entry options."""
    return {}


@pytest.fixture
async def entry(
    hass: HomeAssistant, client: MagicMock, options: dict[str, Any]
) -> MockConfigEntry:
    """Set up the integration."""
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_URL: MOCK_CONF_URL}, options=options
    )
    entry.add_to_hass(hass)
    with (
        patch("homeassistant.components.huawei_lte.Connection", MagicMock()),
        patch("homeassistant.components.huawei_lte.Client", return_value=client),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def _call(
    hass: HomeAssistant,
    action: HuaweiLteService,
    entry_id: str,
    data: dict[str, Any] | None = None,
    context: Context | None = None,
) -> ServiceResponse:
    return await hass.services.async_call(
        DOMAIN,
        action,
        {CommonServiceArgument.CONFIG_ENTRY_ID: entry_id, **(data or {})},
        blocking=True,
        context=context,
        return_response=action is HuaweiLteService.GET_SMS_LIST,
    )


def _assert_inbox_untouched(client: MagicMock) -> None:
    client.sms.get_sms_list.assert_not_called()
    client.sms.set_read.assert_not_called()
    client.sms.delete_sms.assert_not_called()


@pytest.mark.parametrize(
    ("data", "page", "count"),
    [
        pytest.param({}, 1, 20, id="defaults"),
        pytest.param(
            {HuaweiLteServiceArgument.PAGE: 2, HuaweiLteServiceArgument.COUNT: 5},
            2,
            5,
            id="paged",
        ),
    ],
)
async def test_get_sms_list(
    hass: HomeAssistant,
    client: MagicMock,
    entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    data: dict[str, int],
    page: int,
    count: int,
) -> None:
    """Test listing messages."""
    response = await _call(hass, HuaweiLteService.GET_SMS_LIST, entry.entry_id, data)

    assert response == snapshot
    client.sms.get_sms_list.assert_called_once_with(page=page, read_count=count)


async def test_get_sms_list_empty(
    hass: HomeAssistant, client: MagicMock, entry: MockConfigEntry
) -> None:
    """Test listing an empty inbox."""
    client.sms.get_sms_list.return_value = {"Count": "0", "Messages": {"Message": []}}

    response = await _call(hass, HuaweiLteService.GET_SMS_LIST, entry.entry_id)

    assert response == {"messages": []}


def _message(
    index: int, content: str, sms_type: str = "2", **fields: str
) -> dict[str, str]:
    return {
        "Index": str(index),
        "Smstat": "1",
        "Phone": "+1234567890",
        "Content": content,
        "Date": "2026-01-01 10:00:00",
        "SmsType": sms_type,
        **fields,
    }


@pytest.mark.parametrize(
    ("messages", "expected"),
    [
        pytest.param(
            [_message(2, "world"), _message(1, "Hello ")],
            [([1, 2], "Hello world", True)],
            id="index_order",
        ),
        pytest.param(
            [_message(1, "Hello "), _message(2, "world", Smstat="0")],
            [([1, 2], "Hello world", False)],
            id="unread_part",
        ),
        pytest.param(
            [
                _message(4, "Newest", "1"),
                _message(3, "world"),
                _message(9, "Unknown type", "99"),
                _message(2, "Hello "),
                _message(1, "Oldest", "1"),
            ],
            [
                ([4], "Newest", True),
                ([2, 3], "Hello world", True),
                ([9], "Unknown type", True),
                ([1], "Oldest", True),
            ],
            id="order_kept",
        ),
        pytest.param(
            [_message(1, "One", Date=""), _message(2, "Two", Date="")],
            [([1], "One", True), ([2], "Two", True)],
            id="undated",
        ),
        pytest.param(
            [_message(1, "One", Date="   "), _message(2, "Two", Date="   ")],
            [([1], "One", True), ([2], "Two", True)],
            id="blank_date",
        ),
        pytest.param(
            [_message(1, "One"), _message(2, "Two", Phone="+0987654321")],
            [([1], "One", True), ([2], "Two", True)],
            id="other_sender",
        ),
    ],
)
async def test_get_sms_list_multipart(
    hass: HomeAssistant,
    client: MagicMock,
    entry: MockConfigEntry,
    messages: list[dict[str, str]],
    expected: list[tuple[list[int], str, bool]],
) -> None:
    """Test the parts of long messages are merged."""
    client.sms.get_sms_list.return_value = {
        "Count": str(len(messages)),
        "Messages": {"Message": messages},
    }

    response = await _call(hass, HuaweiLteService.GET_SMS_LIST, entry.entry_id)

    assert [
        (message["sms_ids"], message["content"], message["read"])
        for message in response["messages"]
    ] == expected
    assert all(
        message["sms_id"] == message["sms_ids"][0] for message in response["messages"]
    )


@pytest.mark.parametrize(
    ("action", "method"),
    [
        pytest.param(HuaweiLteService.MARK_SMS_READ, "set_read", id="read"),
        pytest.param(HuaweiLteService.DELETE_SMS, "delete_sms", id="delete"),
    ],
)
@pytest.mark.parametrize(
    ("sms_id", "expected_ids"),
    [
        pytest.param(40000, [40000], id="single"),
        pytest.param([40000, 40001], [40000, 40001], id="list"),
        pytest.param(["40000", 40001.0], [40000, 40001], id="whole_numbers"),
    ],
)
async def test_modify_sms(
    hass: HomeAssistant,
    client: MagicMock,
    entry: MockConfigEntry,
    action: HuaweiLteService,
    method: str,
    sms_id: int | list[int],
    expected_ids: list[int],
) -> None:
    """Test marking messages read and deleting them."""
    await _call(hass, action, entry.entry_id, {HuaweiLteServiceArgument.SMS_ID: sms_id})

    assert getattr(client.sms, method).call_args_list == [
        call(expected_id) for expected_id in expected_ids
    ]


@pytest.mark.parametrize(("action", "method", "translation_key"), MODIFY_ACTIONS)
@pytest.mark.parametrize(
    "error",
    [
        pytest.param(ResponseErrorException("Failed", 100), id="api"),
        pytest.param(ReadTimeout(), id="timeout"),
    ],
)
async def test_modify_sms_error(
    hass: HomeAssistant,
    client: MagicMock,
    entry: MockConfigEntry,
    action: HuaweiLteService,
    method: str,
    translation_key: str,
    error: Exception,
) -> None:
    """Test the first failing message stops the action and is named."""
    getattr(client.sms, method).side_effect = ["OK", error, "OK"]

    with pytest.raises(HomeAssistantError) as exc_info:
        await _call(
            hass,
            action,
            entry.entry_id,
            {HuaweiLteServiceArgument.SMS_ID: [1, 2, 3]},
        )

    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == {"sms_id": "2"}
    assert getattr(client.sms, method).call_count == 2


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(ResponseErrorException("Failed", 100), id="api"),
        pytest.param(ReadTimeout(), id="timeout"),
    ],
)
async def test_get_sms_list_error(
    hass: HomeAssistant,
    client: MagicMock,
    entry: MockConfigEntry,
    error: Exception,
) -> None:
    """Test a failing list raises a translated error."""
    client.sms.get_sms_list.side_effect = error

    with pytest.raises(HomeAssistantError) as exc_info:
        await _call(hass, HuaweiLteService.GET_SMS_LIST, entry.entry_id)

    assert exc_info.value.translation_key == "sms_list_failed"


async def test_login_again(
    hass: HomeAssistant, client: MagicMock, entry: MockConfigEntry
) -> None:
    """Test an expired session is renewed."""
    client.sms.delete_sms.side_effect = [
        ResponseErrorLoginRequiredException("Login required", 100003),
        "OK",
    ]

    await _call(
        hass,
        HuaweiLteService.DELETE_SMS,
        entry.entry_id,
        {HuaweiLteServiceArgument.SMS_ID: 1},
    )

    client.user.login.assert_called_once()
    assert client.sms.delete_sms.call_count == 2


@pytest.mark.parametrize("options", [{CONF_UNAUTHENTICATED_MODE: True}])
async def test_unauthenticated(
    hass: HomeAssistant, client: MagicMock, entry: MockConfigEntry
) -> None:
    """Test no login is attempted in unauthenticated mode."""
    client.sms.get_sms_list.side_effect = ResponseErrorLoginRequiredException(
        "Login required", 100003
    )

    with pytest.raises(HomeAssistantError):
        await _call(hass, HuaweiLteService.GET_SMS_LIST, entry.entry_id)

    client.user.login.assert_not_called()


async def test_suspended(
    hass: HomeAssistant, client: MagicMock, entry: MockConfigEntry
) -> None:
    """Test the router is not accessed while suspended."""
    await hass.services.async_call(
        DOMAIN, HuaweiLteService.SUSPEND_INTEGRATION, {}, blocking=True
    )

    with pytest.raises(ServiceValidationError) as exc_info:
        await _call(hass, HuaweiLteService.GET_SMS_LIST, entry.entry_id)

    assert exc_info.value.translation_key == "router_suspended"
    client.sms.get_sms_list.assert_not_called()


@pytest.mark.usefixtures("entry")
async def test_unknown_entry(hass: HomeAssistant) -> None:
    """Test an unknown config entry is refused."""
    with pytest.raises(ServiceValidationError):
        await _call(hass, HuaweiLteService.GET_SMS_LIST, "unknown")


@pytest.mark.parametrize(
    ("action", "data"),
    [
        pytest.param(
            HuaweiLteService.DELETE_SMS,
            {HuaweiLteServiceArgument.SMS_ID: 40000.9},
            id="fractional_id",
        ),
        pytest.param(
            HuaweiLteService.DELETE_SMS,
            {HuaweiLteServiceArgument.SMS_ID: [40000, True]},
            id="boolean_id",
        ),
        pytest.param(
            HuaweiLteService.MARK_SMS_READ,
            {HuaweiLteServiceArgument.SMS_ID: -1},
            id="negative_id",
        ),
        pytest.param(
            HuaweiLteService.GET_SMS_LIST,
            {HuaweiLteServiceArgument.PAGE: 2.9},
            id="fractional_page",
        ),
        pytest.param(
            HuaweiLteService.GET_SMS_LIST,
            {HuaweiLteServiceArgument.COUNT: 50.9},
            id="fractional_count",
        ),
    ],
)
async def test_invalid_data(
    hass: HomeAssistant,
    client: MagicMock,
    entry: MockConfigEntry,
    action: HuaweiLteService,
    data: dict[str, Any],
) -> None:
    """Test values which are not whole numbers are refused."""
    with pytest.raises(probatio.Invalid):
        await _call(hass, action, entry.entry_id, data)

    _assert_inbox_untouched(client)


@pytest.mark.parametrize(
    "first_result",
    [
        pytest.param("OK", id="between_messages"),
        pytest.param(
            ResponseErrorLoginRequiredException("Login required", 100003),
            id="before_login",
        ),
    ],
)
async def test_suspended_during_batch(
    hass: HomeAssistant,
    client: MagicMock,
    entry: MockConfigEntry,
    first_result: str | Exception,
) -> None:
    """Test suspending stops the remaining requests."""

    def _suspend(sms_id: int) -> str:
        entry.runtime_data.suspended = True
        if isinstance(first_result, Exception):
            raise first_result
        return first_result

    client.sms.delete_sms.side_effect = _suspend

    with pytest.raises(ServiceValidationError) as exc_info:
        await _call(
            hass,
            HuaweiLteService.DELETE_SMS,
            entry.entry_id,
            {HuaweiLteServiceArgument.SMS_ID: [1, 2]},
        )

    assert exc_info.value.translation_key == "router_suspended"
    client.sms.delete_sms.assert_called_once_with(1)
    client.user.login.assert_not_called()


async def test_suspended_during_login(
    hass: HomeAssistant, client: MagicMock, entry: MockConfigEntry
) -> None:
    """Test suspending during a login stops the retry and logs out."""

    def _suspend(username: str, password: str) -> bool:
        entry.runtime_data.suspended = True
        return True

    client.sms.delete_sms.side_effect = ResponseErrorLoginRequiredException(
        "Login required", 100003
    )
    client.user.login.side_effect = _suspend

    with pytest.raises(ServiceValidationError) as exc_info:
        await _call(
            hass,
            HuaweiLteService.DELETE_SMS,
            entry.entry_id,
            {HuaweiLteServiceArgument.SMS_ID: 1},
        )

    assert exc_info.value.translation_key == "router_suspended"
    client.sms.delete_sms.assert_called_once_with(1)
    client.user.logout.assert_called_once()


@pytest.mark.parametrize(
    ("action", "data"),
    [
        pytest.param(HuaweiLteService.GET_SMS_LIST, {}, id="list"),
        pytest.param(
            HuaweiLteService.MARK_SMS_READ,
            {HuaweiLteServiceArgument.SMS_ID: 1},
            id="read",
        ),
        pytest.param(
            HuaweiLteService.DELETE_SMS,
            {HuaweiLteServiceArgument.SMS_ID: 1},
            id="delete",
        ),
    ],
)
async def test_admin_only(
    hass: HomeAssistant,
    client: MagicMock,
    entry: MockConfigEntry,
    hass_read_only_user: MockUser,
    action: HuaweiLteService,
    data: dict[str, int],
) -> None:
    """Test only administrators may access messages."""
    with pytest.raises(Unauthorized):
        await _call(
            hass,
            action,
            entry.entry_id,
            data,
            context=Context(user_id=hass_read_only_user.id),
        )

    _assert_inbox_untouched(client)
