"""Unit tests for the async FRITZ!Box REST API profile client."""

import hashlib
import json

import aiohttp
import pytest
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from homeassistant.components.fritz.profile import (
    DEFAULT_PROFILE_UID,
    GUEST_PROFILE_UID,
    INVALID_SID,
    FritzProfileBlockedError,
    FritzProfileClient,
    FritzProfileUnsupportedError,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

PBKDF2_CHALLENGE = "2$2$01020304$3$05060708"
LEGACY_CHALLENGE = "12345678"
VALID_SID = "0123456789abcdef"


def _login_xml(
    sid: str,
    challenge: str = PBKDF2_CHALLENGE,
    block_time: str = "0",
) -> bytes:
    """Build a login_sid.lua XML payload."""
    return (
        f'<?xml version="1.0" encoding="utf-8"?>'
        f"<SessionInfo><SID>{sid}</SID><Challenge>{challenge}</Challenge>"
        f"<BlockTime>{block_time}</BlockTime></SessionInfo>"
    ).encode()


def _mock_valid_login(
    aioclient_mock: AiohttpClientMocker,
    sid: str = VALID_SID,
) -> None:
    """Mock login_sid.lua returning an already-valid session ID."""
    aioclient_mock.get(
        "https://fritz.box/login_sid.lua?version=2",
        content=_login_xml(sid),
    )


async def test_url_construction_including_ipv6(hass: HomeAssistant) -> None:
    """Test HTTPS URL construction for default, custom ports, and IPv6 literals."""
    session = async_get_clientsession(hass, verify_ssl=False)
    assert (
        FritzProfileClient("fritz.box", 443, "u", "p", session=session).url
        == "https://fritz.box"
    )
    assert (
        FritzProfileClient("fritz.box", 8443, "u", "p", session=session).url
        == "https://fritz.box:8443"
    )
    assert (
        FritzProfileClient("fd00::1", 443, "u", "p", session=session).url
        == "https://[fd00::1]"
    )
    assert (
        FritzProfileClient("fd00::1", 43118, "u", "p", session=session).url
        == "https://[fd00::1]:43118"
    )


def test_pbkdf2_and_md5_challenge_responses() -> None:
    """Test PBKDF2 and legacy MD5 challenge-response calculation."""
    pbkdf2_resp = FritzProfileClient._build_challenge_response(
        PBKDF2_CHALLENGE, "secret"
    )
    hash1 = hashlib.pbkdf2_hmac("sha256", b"secret", bytes.fromhex("01020304"), 2)
    hash2 = hashlib.pbkdf2_hmac("sha256", hash1, bytes.fromhex("05060708"), 3)
    assert pbkdf2_resp == f"05060708${hash2.hex()}"

    md5_resp = FritzProfileClient._build_challenge_response(LEGACY_CHALLENGE, "secret")
    expected_md5 = hashlib.md5(
        f"{LEGACY_CHALLENGE}-secret".encode("utf-16le")
    ).hexdigest()
    assert md5_resp == f"{LEGACY_CHALLENGE}-{expected_md5}"


async def test_load_profiles_ordering_dedup_active_mac_and_guest(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test POST login, canonical profile order, dedup, guest MACs, and POST logout."""
    session = async_get_clientsession(hass, verify_ssl=False)
    client = FritzProfileClient("fritz.box", 443, "test", "secret", session=session)

    aioclient_mock.get(
        "https://fritz.box/login_sid.lua?version=2",
        content=_login_xml(INVALID_SID, PBKDF2_CHALLENGE),
    )
    aioclient_mock.post(
        "https://fritz.box/login_sid.lua",
        content=_login_xml(VALID_SID, PBKDF2_CHALLENGE),
    )
    aioclient_mock.get(
        "https://fritz.box/api/v0/generic/filter_profile",
        json={
            "profile": [
                {"UID": "filtprof2", "name": "Gast"},
                {"UID": "filtprof1", "name": ""},
                {"UID": "filtprof3", "name": ""},
                {"UID": "filtprof4996", "name": "Gesperrt"},
                {"UID": "filtprof20", "name": "Zebra"},
                {"UID": "filtprof10", "name": "Alpha"},
                {"UID": "filtprof99", "name": "standard"},
            ]
        },
    )
    aioclient_mock.get(
        "https://fritz.box/api/v0/generic/user",
        json={
            "user": [
                {"UID": "user_g", "type": "4", "filter_profile_UID": "filtprof2"},
                {"UID": "user_d", "type": "3", "filter_profile_UID": "filtprof1"},
                {
                    "UID": "user1",
                    "landeviceUID": "landevice1_active",
                    "filter_profile_UID": "filtprof10",
                    "disallowed": "1",
                },
            ]
        },
    )
    aioclient_mock.get(
        "https://fritz.box/api/v0/generic/landevice",
        json={
            "landevice": [
                {
                    "UID": "landevice1_active",
                    "mac": "AA:BB:CC:00:11:22",
                    "active": "1",
                    "flags": "wlan",
                },
                {
                    "UID": "landevice1_stale",
                    "mac": "AA-BB-CC-00-11-22",
                    "active": "0",
                    "flags": "wlan",
                },
                {
                    "UID": "landevice_guest",
                    "mac": "AABBCC334455",
                    "active": "0",
                    "flags": "guest,randommac",
                },
                {
                    "UID": "landevice_default",
                    "mac": "AA:BB:CC:66:77:88",
                    "active": "1",
                    "flags": "lan",
                },
                {"UID": "", "mac": "AA:BB:CC:99:99:99"},
                {"UID": "landevice_nomac", "mac": ""},
            ]
        },
    )

    result = await client.async_load_device_profiles()

    # Credentials submitted in POST body, not in URL query string
    login_post = aioclient_mock.mock_calls[1]
    assert login_post[0] == "POST"
    assert login_post[2] == {
        "username": "test",
        "response": FritzProfileClient._build_challenge_response(
            PBKDF2_CHALLENGE, "secret"
        ),
    }

    # Built-ins first (1, 2, 3), filtprof4996 excluded, customs sorted & disambiguated
    assert list(result["profiles"].items()) == [
        ("filtprof1", "standard"),
        ("filtprof2", "guest"),
        ("filtprof3", "unrestricted"),
        ("filtprof10", "Alpha"),
        ("filtprof99", "standard (filtprof99)"),
        ("filtprof20", "Zebra"),
    ]
    # Active landevice wins over stale duplicate
    assert result["mac_to_landevice"] == {
        "aa:bb:cc:00:11:22": "landevice1_active",
        "aa:bb:cc:33:44:55": "landevice_guest",
        "aa:bb:cc:66:77:88": "landevice_default",
    }
    assert result["mac_to_profile"] == {
        "aa:bb:cc:00:11:22": "filtprof10",
        "aa:bb:cc:33:44:55": GUEST_PROFILE_UID,
        "aa:bb:cc:66:77:88": DEFAULT_PROFILE_UID,
    }
    assert result["guest_macs"] == {"aa:bb:cc:33:44:55"}

    # Logout on close uses POST and does not close injected session
    aioclient_mock.clear_requests()
    aioclient_mock.post(
        "https://fritz.box/login_sid.lua",
        content=_login_xml(INVALID_SID),
    )
    await client.async_close()
    assert len(aioclient_mock.mock_calls) == 1
    assert aioclient_mock.mock_calls[0][2] == {
        "version": "2",
        "logout": "1",
        "sid": VALID_SID,
    }
    assert not session.closed


async def test_login_post_http_error_sanitized(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test HTTP errors on login POST do not leak credentials in the exception."""
    session = async_get_clientsession(hass, verify_ssl=False)
    client = FritzProfileClient("fritz.box", 443, "test", "secret", session=session)

    aioclient_mock.get(
        "https://fritz.box/login_sid.lua?version=2",
        content=_login_xml(INVALID_SID, PBKDF2_CHALLENGE),
    )
    aioclient_mock.post(
        "https://fritz.box/login_sid.lua",
        status=500,
    )

    with pytest.raises(aiohttp.ClientError, match="HTTP 500") as exc_info:
        await client.async_load_device_profiles()
    assert "secret" not in str(exc_info.value)
    assert "response=" not in str(exc_info.value)


async def test_set_device_profile_uses_cached_uid_and_handles_404_and_post(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test cached user UID skips GET user, retries on 404, and POSTs new rules."""
    session = async_get_clientsession(hass, verify_ssl=False)
    client = FritzProfileClient("fritz.box", 443, "test", "secret", session=session)
    _mock_valid_login(aioclient_mock)
    client._landevice_to_user_uid = {"landevice1": "user1"}

    # Fast path: cached user_uid -> login + PUT directly without GET user
    aioclient_mock.put(
        "https://fritz.box/api/v0/generic/user/user/user1",
        json={},
    )
    await client.async_set_device_profile("landevice1", "filtprof3")
    assert aioclient_mock.mock_calls[-1][2] == {"filter_profile_UID": "filtprof3"}

    # 404 on stale cached user_uid -> refreshes GET user and retries PUT
    aioclient_mock.clear_requests()
    aioclient_mock.put(
        "https://fritz.box/api/v0/generic/user/user/user1",
        status=404,
    )
    aioclient_mock.get(
        "https://fritz.box/api/v0/generic/user",
        json={"user": [{"UID": "user1_new", "landeviceUID": "landevice1"}]},
    )
    aioclient_mock.put(
        "https://fritz.box/api/v0/generic/user/user/user1_new",
        json={},
    )
    await client.async_set_device_profile("landevice1", "filtprof1")
    # Resetting to filtprof1 clears the cached user UID since FRITZ!OS deletes the rule
    assert "landevice1" not in client._landevice_to_user_uid

    # Moving a guest device back to filtprof2 sends PUT filtprof1 and clears cache
    aioclient_mock.clear_requests()
    client._landevice_to_user_uid = {"landevice_guest": "user_guest_override"}
    aioclient_mock.put(
        "https://fritz.box/api/v0/generic/user/user/user_guest_override",
        json={},
    )
    await client.async_set_device_profile("landevice_guest", GUEST_PROFILE_UID)
    assert aioclient_mock.mock_calls[0][2] == {"filter_profile_UID": "filtprof1"}
    assert "landevice_guest" not in client._landevice_to_user_uid

    # Moving a guest device to filtprof2 when already on default (no user entry) is a no-op
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        "https://fritz.box/api/v0/generic/user",
        json={"user": []},
    )
    await client.async_set_device_profile("landevice_guest", GUEST_PROFILE_UID)
    assert len(aioclient_mock.mock_calls) == 1

    # Unmapped device -> GET user + POST new rule and cache returned UID
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        "https://fritz.box/api/v0/generic/user",
        json={"user": []},
    )
    aioclient_mock.post(
        "https://fritz.box/api/v0/generic/user/user",
        json={"UID": "user_created"},
    )
    await client.async_set_device_profile("landevice_new", "filtprof3")
    assert client._landevice_to_user_uid["landevice_new"] == "user_created"


async def test_session_expiry_2fa_and_persistent_403_handling(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test 403 2FA, persistent 403 after retry, and non-404 error propagation."""
    session = async_get_clientsession(hass, verify_ssl=False)
    client = FritzProfileClient("fritz.box", 443, "test", "secret", session=session)
    _mock_valid_login(aioclient_mock)
    client._landevice_to_user_uid = {"landevice1": "user1"}

    # 2FA 403 raises PermissionError immediately
    aioclient_mock.put(
        "https://fritz.box/api/v0/generic/user/user/user1",
        status=403,
        headers={"X-AVM-2FA": "required"},
    )
    with pytest.raises(PermissionError, match="2FA"):
        await client.async_set_device_profile("landevice1", "filtprof1")

    # Persistent 403 after SID refresh retry raises PermissionError
    aioclient_mock.clear_requests()
    _mock_valid_login(aioclient_mock)
    aioclient_mock.put(
        "https://fritz.box/api/v0/generic/user/user/user1",
        status=403,
    )
    with pytest.raises(PermissionError, match="HTTP 403"):
        await client.async_set_device_profile("landevice1", "filtprof1")

    # 2FA header on the retry response also raises PermissionError
    aioclient_mock.clear_requests()
    _mock_valid_login(aioclient_mock)
    put_calls = 0

    async def _2fa_on_retry(
        method: str, url: str, data: object
    ) -> AiohttpClientMockResponse:
        nonlocal put_calls
        put_calls += 1
        if put_calls == 1:
            return AiohttpClientMockResponse(method, url, status=403)
        return AiohttpClientMockResponse(
            method, url, status=403, headers={"X-AVM-2FA": "required"}
        )

    aioclient_mock.put(
        "https://fritz.box/api/v0/generic/user/user/user1",
        side_effect=_2fa_on_retry,
    )
    with pytest.raises(PermissionError, match="2FA"):
        await client.async_set_device_profile("landevice1", "filtprof1")

    # Non-404 ClientResponseError propagates on PUT
    aioclient_mock.clear_requests()
    aioclient_mock.put(
        "https://fritz.box/api/v0/generic/user/user/user1",
        status=500,
    )
    with pytest.raises(aiohttp.ClientResponseError):
        await client.async_set_device_profile("landevice1", "filtprof1")


@pytest.mark.parametrize(
    ("status", "body", "content_type"),
    [
        pytest.param(404, b"", "text/plain", id="http_404"),
        pytest.param(405, b"", "text/plain", id="http_405"),
        pytest.param(501, b"", "text/plain", id="http_501"),
        pytest.param(200, b"<html>Login</html>", "text/html", id="html_200"),
        pytest.param(200, b"{not json", "application/json", id="invalid_json_200"),
        pytest.param(200, b"[]", "application/json", id="json_array_200"),
        pytest.param(200, b"null", "application/json", id="json_null_200"),
    ],
)
async def test_unsupported_rest_api_detection(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    status: int,
    body: bytes,
    content_type: str,
) -> None:
    """Test unsupported statuses and non-object/non-JSON bodies on filter_profile."""
    session = async_get_clientsession(hass, verify_ssl=False)
    client = FritzProfileClient("fritz.box", 443, "test", "secret", session=session)
    _mock_valid_login(aioclient_mock)

    aioclient_mock.get(
        "https://fritz.box/api/v0/generic/filter_profile",
        status=status,
        content=body,
        headers={"Content-Type": content_type},
    )

    with pytest.raises(FritzProfileUnsupportedError):
        await client.async_load_device_profiles()


async def test_block_time_and_auth_failure(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test initial BlockTime raises transient error and rejected creds raise PermissionError."""
    session = async_get_clientsession(hass, verify_ssl=False)
    client = FritzProfileClient("fritz.box", 443, "test", "secret", session=session)

    # Initial challenge already reports BlockTime > 0 -> transient FritzProfileBlockedError
    aioclient_mock.get(
        "https://fritz.box/login_sid.lua?version=2",
        content=_login_xml(INVALID_SID, PBKDF2_CHALLENGE, block_time="15"),
    )
    with pytest.raises(FritzProfileBlockedError, match="blocked for 15s") as exc_info:
        await client.async_load_device_profiles()
    assert exc_info.value.block_time == 15
    assert len(aioclient_mock.mock_calls) == 1

    # Rejected credentials with block_time > 0 -> PermissionError
    aioclient_mock.clear_requests()
    client2 = FritzProfileClient("fritz.box", 443, "test", "wrong", session=session)
    aioclient_mock.get(
        "https://fritz.box/login_sid.lua?version=2",
        content=_login_xml(INVALID_SID, PBKDF2_CHALLENGE, block_time="bad"),
    )
    aioclient_mock.post(
        "https://fritz.box/login_sid.lua",
        content=_login_xml(INVALID_SID, PBKDF2_CHALLENGE, block_time="4"),
    )
    with pytest.raises(PermissionError, match="blocked for 4s"):
        await client2.async_load_device_profiles()

    # Auth failure with block_time=0 raises generic PermissionError
    aioclient_mock.clear_requests()
    client3 = FritzProfileClient("fritz.box", 443, "test", "wrong", session=session)
    aioclient_mock.get(
        "https://fritz.box/login_sid.lua?version=2",
        content=_login_xml(INVALID_SID, PBKDF2_CHALLENGE, block_time="0"),
    )
    aioclient_mock.post(
        "https://fritz.box/login_sid.lua",
        content=_login_xml(INVALID_SID, PBKDF2_CHALLENGE, block_time="0"),
    )
    with pytest.raises(PermissionError, match="Authentication failed"):
        await client3.async_load_device_profiles()


async def test_403_reauth_retry_and_close_edge_cases(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test 403 re-authentication retry, logout error handling, and owned session close."""
    session = async_get_clientsession(hass, verify_ssl=False)
    client = FritzProfileClient("fritz.box", 443, "test", "secret", session=session)
    _mock_valid_login(aioclient_mock, sid="expired000000000")
    client._landevice_to_user_uid = {"landevice1": "user1"}

    # First PUT returns 403 -> re-login -> second PUT returns 204 empty body
    put_calls = 0

    async def _put_side_effect(
        method: str, url: str, data: object
    ) -> AiohttpClientMockResponse:
        nonlocal put_calls
        put_calls += 1
        if put_calls == 1:
            return AiohttpClientMockResponse(method, url, status=403)
        return AiohttpClientMockResponse(method, url, status=204, response=b"")

    aioclient_mock.put(
        "https://fritz.box/api/v0/generic/user/user/user1",
        side_effect=_put_side_effect,
    )
    await client.async_set_device_profile("landevice1", "filtprof1")
    assert put_calls == 2

    # Best-effort logout swallows ClientError
    aioclient_mock.clear_requests()
    aioclient_mock.post(
        "https://fritz.box/login_sid.lua",
        exc=aiohttp.ClientError("unreachable"),
    )
    await client.async_close()

    # Client that owns its own session closes it on async_close()
    owned_client = FritzProfileClient("fritz.box", 443, "test", "secret")
    await owned_client.async_close()
    assert owned_client._session.closed


@pytest.mark.parametrize(
    ("body", "content_type", "expected_exc"),
    [
        pytest.param(b"<html>err</html>", "text/html", ValueError, id="non_json"),
        pytest.param(
            b"{invalid", "application/json", json.JSONDecodeError, id="bad_json"
        ),
        pytest.param(b"[]", "application/json", TypeError, id="json_array"),
        pytest.param(b"null", "application/json", TypeError, id="json_null"),
    ],
)
async def test_non_filter_endpoint_invalid_body_raises(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    body: bytes,
    content_type: str,
    expected_exc: type[Exception],
) -> None:
    """Test non-JSON, malformed JSON, or non-object JSON on other endpoints raises."""
    session = async_get_clientsession(hass, verify_ssl=False)
    client = FritzProfileClient("fritz.box", 443, "test", "secret", session=session)
    _mock_valid_login(aioclient_mock)

    aioclient_mock.get(
        "https://fritz.box/api/v0/generic/filter_profile",
        json={"profile": [{"UID": "filtprof1", "name": "Standard"}]},
    )
    aioclient_mock.get(
        "https://fritz.box/api/v0/generic/user",
        content=body,
        headers={"Content-Type": content_type},
    )

    with pytest.raises(expected_exc):
        await client.async_load_device_profiles()
