"""Async client to read and update AVM FRITZ!Box device access profiles via REST API."""

import asyncio
import hashlib
import json
import logging
import ssl
from typing import Any, TypedDict
from xml.etree import ElementTree as ET

import aiohttp

_LOGGER = logging.getLogger(__name__)

INVALID_SID = "0000000000000000"
DEFAULT_PROFILE_UID = "filtprof1"
GUEST_PROFILE_UID = "filtprof2"
UNRESTRICTED_PROFILE_UID = "filtprof3"
BLOCKED_PROFILE_UID = "filtprof4996"
BUILTIN_PROFILE_UIDS = (
    DEFAULT_PROFILE_UID,
    GUEST_PROFILE_UID,
    UNRESTRICTED_PROFILE_UID,
)
HTTP_FORBIDDEN = 403
HTTP_NOT_FOUND = 404
UNSUPPORTED_STATUS_CODES = {404, 405, 501}

DEFAULT_PROFILE_NAMES = {
    DEFAULT_PROFILE_UID: "standard",
    GUEST_PROFILE_UID: "guest",
    UNRESTRICTED_PROFILE_UID: "unrestricted",
}


class FritzProfileUnsupportedError(Exception):
    """Raised when the FRITZ!Box does not support the profile REST API."""


class FritzProfileBlockedError(Exception):
    """Raised when FRITZ!Box login is temporarily blocked before authentication."""

    def __init__(self, block_time: int, target_url: str) -> None:
        """Initialize blocked login error."""
        super().__init__(
            f"Authentication for {target_url} is temporarily blocked for {block_time}s."
        )
        self.block_time = block_time


class FritzProfileData(TypedDict):
    """Structured profile data returned by the FRITZ!OS REST API."""

    profiles: dict[str, str]
    mac_to_landevice: dict[str, str]
    mac_to_profile: dict[str, str]
    guest_macs: set[str]


def _normalize_mac(mac: str) -> str:
    """Normalize a MAC address to lowercase colon-separated format."""
    cleaned = mac.strip().lower().replace("-", ":")
    if ":" not in cleaned and len(cleaned) == 12:
        return ":".join(cleaned[i : i + 2] for i in range(0, 12, 2))
    return cleaned


def _format_host(host: str) -> str:
    """Bracket IPv6 literals for URL construction."""
    if ":" in host and not host.startswith("["):
        return f"[{host}]"
    return host


class FritzProfileClient:
    """Async client for reading and updating device profiles via REST API."""

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        session: aiohttp.ClientSession | None = None,
        ssl_context: ssl.SSLContext | bool = False,
    ) -> None:
        """Initialize the FRITZ!Box HTTPS REST API client."""
        formatted_host = _format_host(host)
        if port != 443:
            self.url = f"https://{formatted_host}:{port}"
        else:
            self.url = f"https://{formatted_host}"
        self.username = username
        self.password = password
        self._sid = INVALID_SID
        self._lock = asyncio.Lock()
        self._owns_session = session is None
        self._session = session or aiohttp.ClientSession()
        self._ssl: ssl.SSLContext | bool = ssl_context
        self._landevice_to_user_uid: dict[str, str] = {}

    async def async_close(self) -> None:
        """Log out active SID (best-effort) and close owned HTTP session."""
        async with self._lock:
            await self._async_logout_sid()
            if self._owns_session:
                await self._session.close()

    async def _async_logout_sid(self) -> None:
        """Best-effort logout of the active SID on the FRITZ!Box."""
        if self._sid == INVALID_SID:
            return
        try:
            async with self._session.post(
                f"{self.url}/login_sid.lua",
                data={"version": "2", "logout": "1", "sid": self._sid},
                ssl=self._ssl,
                timeout=aiohttp.ClientTimeout(total=5),
            ):
                pass
        except aiohttp.ClientError, TimeoutError:
            _LOGGER.debug("Failed to log out FRITZ!Box REST session")
        self._sid = INVALID_SID

    def _headers(self) -> dict[str, str]:
        """Build HTTP headers including active AVM-SID."""
        return {
            "AUTHORIZATION": f"AVM-SID {self._sid}",
            "Client-Name": "WebGUI",
            "Content-Type": "application/json",
            "Accept": "*/*",
            "Origin": self.url,
            "Referer": f"{self.url}/",
        }

    async def _async_ensure_login(self) -> None:
        """Reuse existing SID or authenticate via challenge-response if needed."""
        if self._sid != INVALID_SID:
            return

        timeout = aiohttp.ClientTimeout(total=10)
        async with self._session.get(
            f"{self.url}/login_sid.lua",
            params={"version": "2"},
            ssl=self._ssl,
            timeout=timeout,
        ) as resp:
            resp.raise_for_status()
            content = await resp.read()
        sid, challenge, block_time = self._parse_login_response(content)

        if sid == INVALID_SID:
            if block_time > 0:
                raise FritzProfileBlockedError(block_time, self.url)
            response = await asyncio.to_thread(
                self._build_challenge_response, challenge, self.password
            )
            async with self._session.post(
                f"{self.url}/login_sid.lua",
                data={"username": self.username, "response": response},
                ssl=self._ssl,
                timeout=timeout,
            ) as login_resp:
                if login_resp.status >= 400:
                    raise aiohttp.ClientError(
                        f"FRITZ!Box login failed with HTTP {login_resp.status}"
                    )
                login_content = await login_resp.read()
            sid, _, block_time = self._parse_login_response(login_content)

        if sid == INVALID_SID:
            if block_time > 0:
                raise PermissionError(
                    f"Authentication failed for {self.url} using provided "
                    f"credentials (blocked for {block_time}s)."
                )
            raise PermissionError(
                f"Authentication failed for {self.url} using provided credentials."
            )

        self._sid = sid

    async def _async_send_with_retry(
        self,
        method: str,
        endpoint: str,
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, str, bytes, aiohttp.ClientResponse]:
        """Execute an HTTPS request and retry once with a fresh SID on 403."""
        await self._async_ensure_login()
        url = f"{self.url}/api/v0/generic/{endpoint}"
        timeout = aiohttp.ClientTimeout(total=30)

        async with self._session.request(
            method,
            url,
            json=payload,
            headers=self._headers(),
            ssl=self._ssl,
            timeout=timeout,
        ) as resp:
            status = resp.status
            content_type = resp.headers.get("Content-Type", "")
            body = await resp.read()
            has_2fa = "x-avm-2fa" in {k.lower() for k in resp.headers}
            last_resp = resp

        if status == HTTP_FORBIDDEN:
            if has_2fa:
                raise PermissionError(
                    f"FRITZ!Box requires 2FA confirmation for {method} {endpoint}."
                )
            _LOGGER.debug("Session expired on FRITZ!Box, re-authenticating")
            self._sid = INVALID_SID
            await self._async_ensure_login()
            async with self._session.request(
                method,
                url,
                json=payload,
                headers=self._headers(),
                ssl=self._ssl,
                timeout=timeout,
            ) as resp:
                status = resp.status
                content_type = resp.headers.get("Content-Type", "")
                body = await resp.read()
                has_2fa = "x-avm-2fa" in {k.lower() for k in resp.headers}
                last_resp = resp

            if status == HTTP_FORBIDDEN:
                if has_2fa:
                    raise PermissionError(
                        f"FRITZ!Box requires 2FA confirmation for {method} {endpoint}."
                    )
                raise PermissionError(
                    f"FRITZ!Box denied access for {method} {endpoint} (HTTP 403)."
                )

        return status, content_type, body, last_resp

    async def _async_request_api(
        self,
        method: str,
        endpoint: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute an HTTPS request against the REST API with 403 session retry."""
        status, content_type, body, resp = await self._async_send_with_retry(
            method, endpoint, payload
        )

        if (
            method == "GET"
            and endpoint == "filter_profile"
            and status in UNSUPPORTED_STATUS_CODES
        ):
            raise FritzProfileUnsupportedError(
                f"FRITZ!OS REST profile API is not supported (HTTP {status})"
            )

        resp.raise_for_status()

        if not body:
            return {}

        if "json" not in content_type.lower() and not body.lstrip().startswith(
            (b"{", b"[")
        ):
            if method == "GET" and endpoint == "filter_profile":
                raise FritzProfileUnsupportedError(
                    "FRITZ!OS REST profile API returned non-JSON response"
                )
            raise ValueError(f"Unexpected non-JSON response for {endpoint}")

        try:
            parsed: Any = json.loads(body)
        except json.JSONDecodeError as ex:
            if method == "GET" and endpoint == "filter_profile":
                raise FritzProfileUnsupportedError(
                    "FRITZ!OS REST profile API returned invalid JSON"
                ) from ex
            raise
        if not isinstance(parsed, dict):
            if method == "GET" and endpoint == "filter_profile":
                raise FritzProfileUnsupportedError(
                    "FRITZ!OS REST profile API returned non-object JSON response"
                )
            raise TypeError(f"Unexpected non-object JSON response for {endpoint}")
        return parsed

    def _parse_filter_profiles(self, profiles_raw: dict[str, Any]) -> dict[str, str]:
        """Parse filter profiles in canonical order (built-ins first, then sorted customs)."""
        raw_by_uid: dict[str, str] = {}
        for profile in profiles_raw.get("profile", []):
            uid = profile.get("UID")
            if not uid or uid == BLOCKED_PROFILE_UID:
                continue
            if uid in DEFAULT_PROFILE_NAMES:
                raw_by_uid[uid] = DEFAULT_PROFILE_NAMES[uid]
            else:
                raw_by_uid[uid] = profile.get("name") or uid

        ordered: dict[str, str] = {}
        used_names: set[str] = set()

        # Built-in defaults always appear first in canonical order (1, 2, 3)
        for uid in BUILTIN_PROFILE_UIDS:
            if uid in raw_by_uid:
                name = raw_by_uid[uid]
                ordered[uid] = name
                used_names.add(name)

        # Custom profiles appear alphabetically, disambiguated if colliding with defaults
        custom_items = sorted(
            (
                (uid, name)
                for uid, name in raw_by_uid.items()
                if uid not in BUILTIN_PROFILE_UIDS
            ),
            key=lambda item: (item[1].casefold(), item[0]),
        )
        for uid, name in custom_items:
            display_name = f"{name} ({uid})" if name in used_names else name
            ordered[uid] = display_name
            used_names.add(display_name)

        return ordered

    def _parse_user_mappings(
        self, user_list: list[dict[str, Any]]
    ) -> tuple[str, str, dict[str, str], dict[str, str]]:
        """Extract default/guest profile UIDs, device profile map, and user UID map."""
        default_profile = DEFAULT_PROFILE_UID
        guest_profile = GUEST_PROFILE_UID
        for user_entry in user_list:
            entry_type = user_entry.get("type")
            entry_name = user_entry.get("name")
            if entry_type == "3" or entry_name == "(default)":
                default_profile = user_entry.get(
                    "filter_profile_UID", DEFAULT_PROFILE_UID
                )
            elif entry_type == "4" or entry_name == "(guest)":
                guest_profile = user_entry.get("filter_profile_UID", GUEST_PROFILE_UID)

        device_to_profile: dict[str, str] = {}
        landevice_to_user_uid: dict[str, str] = {}
        for user_entry in user_list:
            dev_uid = user_entry.get("landeviceUID")
            if dev_uid:
                if user_uid := user_entry.get("UID"):
                    landevice_to_user_uid[dev_uid] = user_uid
                if profile_uid := user_entry.get("filter_profile_UID"):
                    device_to_profile[dev_uid] = profile_uid

        return default_profile, guest_profile, device_to_profile, landevice_to_user_uid

    async def async_load_device_profiles(self) -> FritzProfileData:
        """Fetch all filter profiles, active user mappings, and network devices."""
        async with self._lock:
            return await self._async_load_device_profiles_locked()

    async def _async_load_device_profiles_locked(self) -> FritzProfileData:
        """Fetch profile data while holding the operation lock."""
        profiles_raw = await self._async_request_api("GET", "filter_profile")
        profiles_by_id = self._parse_filter_profiles(profiles_raw)

        user_raw = await self._async_request_api("GET", "user")
        (
            default_profile,
            guest_profile,
            device_to_profile,
            landevice_to_user_uid,
        ) = self._parse_user_mappings(user_raw.get("user", []))
        self._landevice_to_user_uid = landevice_to_user_uid

        devices_raw = await self._async_request_api("GET", "landevice")
        mac_to_landevice: dict[str, str] = {}
        mac_to_profile: dict[str, str] = {}
        mac_is_active: dict[str, bool] = {}
        guest_macs: set[str] = set()
        device_count = 0

        for dev in devices_raw.get("landevice", []):
            dev_uid = dev.get("UID")
            if not dev_uid:
                continue

            device_count += 1
            mac_address = dev.get("mac")
            if not mac_address:
                continue

            formatted_mac = _normalize_mac(mac_address)
            is_active = dev.get("active") == "1"
            if (
                formatted_mac in mac_to_landevice
                and mac_is_active[formatted_mac]
                and not is_active
            ):
                continue

            flags = {
                flag.strip().lower()
                for flag in (dev.get("flags") or "").split(",")
                if flag.strip()
            }
            is_guest = "guest" in flags
            if is_guest:
                guest_macs.add(formatted_mac)
            else:
                guest_macs.discard(formatted_mac)

            fallback_profile = guest_profile if is_guest else default_profile
            mac_to_landevice[formatted_mac] = dev_uid
            mac_is_active[formatted_mac] = is_active
            mac_to_profile[formatted_mac] = device_to_profile.get(
                dev_uid, fallback_profile
            )

        _LOGGER.debug(
            "Loaded %d profiles and %d devices via FRITZ!OS REST API",
            len(profiles_by_id),
            device_count,
        )

        return {
            "profiles": profiles_by_id,
            "mac_to_landevice": mac_to_landevice,
            "mac_to_profile": mac_to_profile,
            "guest_macs": guest_macs,
        }

    async def _async_refresh_user_uids(self) -> None:
        """Refresh the cached landeviceUID -> user UID mapping."""
        user_raw = await self._async_request_api("GET", "user")
        _, _, _, landevice_to_user_uid = self._parse_user_mappings(
            user_raw.get("user", [])
        )
        self._landevice_to_user_uid = landevice_to_user_uid

    async def async_set_device_profile(self, device_id: str, profile_id: str) -> None:
        """Assign an access profile to a device UID (landeviceUID)."""
        async with self._lock:
            await self._async_set_device_profile_locked(device_id, profile_id)

    async def _async_set_device_profile_locked(
        self, device_id: str, profile_id: str
    ) -> None:
        """Assign an access profile while holding the operation lock."""
        _LOGGER.debug("Setting device %s to profile %s", device_id, profile_id)

        # FRITZ!OS rejects filtprof2 (Guest) in PUT/POST (error 13138).
        # Assigning filtprof1 resets/deletes the per-device override so a guest
        # device falls back to the built-in (guest) / filtprof2 profile.
        api_profile_id = (
            DEFAULT_PROFILE_UID if profile_id == GUEST_PROFILE_UID else profile_id
        )

        user_uid = self._landevice_to_user_uid.get(device_id)
        if user_uid is None:
            await self._async_refresh_user_uids()
            user_uid = self._landevice_to_user_uid.get(device_id)

        if user_uid:
            endpoint = f"user/user/{user_uid}"
            payload: dict[str, Any] = {"filter_profile_UID": api_profile_id}
            try:
                await self._async_request_api("PUT", endpoint, payload=payload)
            except aiohttp.ClientResponseError as ex:
                if ex.status != HTTP_NOT_FOUND:
                    raise
                await self._async_refresh_user_uids()
                user_uid = self._landevice_to_user_uid.get(device_id)
                if user_uid:
                    await self._async_request_api(
                        "PUT", f"user/user/{user_uid}", payload=payload
                    )
                    if api_profile_id == DEFAULT_PROFILE_UID:
                        self._landevice_to_user_uid.pop(device_id, None)
                    return
            else:
                if api_profile_id == DEFAULT_PROFILE_UID:
                    self._landevice_to_user_uid.pop(device_id, None)
                return

        if profile_id == GUEST_PROFILE_UID:
            # Already using default (guest) profile with no per-device override
            return

        resp = await self._async_request_api(
            "POST",
            "user/user",
            payload={
                "landeviceUID": device_id,
                "disallowed": "0",
                "type": "1",
                "filter_profile_UID": api_profile_id,
            },
        )
        if new_uid := resp.get("UID"):
            self._landevice_to_user_uid[device_id] = new_uid

    @staticmethod
    def _build_challenge_response(challenge: str, password: str) -> str:
        """Compute PBKDF2 (FRITZ!OS 7.24+/8+) or legacy MD5 challenge response."""
        if challenge.startswith("2$"):
            _, iter1, salt1, iter2, salt2 = challenge.split("$")
            hash1 = hashlib.pbkdf2_hmac(
                "sha256",
                password.encode("utf-8"),
                bytes.fromhex(salt1),
                int(iter1),
            )
            hash2 = hashlib.pbkdf2_hmac(
                "sha256",
                hash1,
                bytes.fromhex(salt2),
                int(iter2),
            )
            return f"{salt2}${hash2.hex()}"

        md5 = hashlib.md5(f"{challenge}-{password}".encode("utf-16le"))
        return f"{challenge}-{md5.hexdigest()}"

    @staticmethod
    def _parse_login_response(content: bytes) -> tuple[str, str, int]:
        """Extract SID, Challenge, and BlockTime from login_sid.lua XML response."""
        data = ET.fromstring(content)  # noqa: S314
        sid_element = data.find(".//SID")
        challenge_element = data.find(".//Challenge")
        block_time_element = data.find(".//BlockTime")
        sid = (
            sid_element.text or INVALID_SID if sid_element is not None else INVALID_SID
        )
        challenge = (
            challenge_element.text or "" if challenge_element is not None else ""
        )
        try:
            block_time = (
                int(block_time_element.text)
                if block_time_element is not None and block_time_element.text
                else 0
            )
        except ValueError:
            block_time = 0
        return sid, challenge, block_time
