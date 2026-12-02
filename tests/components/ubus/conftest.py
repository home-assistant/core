"""Fixtures for the OpenWrt (ubus) integration tests."""

import asyncio
from collections.abc import Callable, Generator
from typing import Any, Self
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.ubus.const import (
    CONF_DHCP_SOFTWARE,
    DEFAULT_DHCP_SOFTWARE,
    DOMAIN,
    HUB_TITLE,
    SUBENTRY_TYPE_ROUTER,
)
from homeassistant.components.ubus.coordinator import ClientView, _UbusHost
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant

MOCK_HOST = "192.168.1.1"
MOCK_HOST_B = "192.168.1.2"
MOCK_HOST_C = "192.168.1.3"

MOCK_CONFIG = {
    CONF_HOST: MOCK_HOST,
    CONF_USERNAME: "root",
    CONF_PASSWORD: "password",
    CONF_SSL: False,
    CONF_VERIFY_SSL: True,
    CONF_DHCP_SOFTWARE: DEFAULT_DHCP_SOFTWARE,
}

MOCK_HOST_CONFIG_B = {**MOCK_CONFIG, CONF_HOST: MOCK_HOST_B}
MOCK_HOST_CONFIG_C = {**MOCK_CONFIG, CONF_HOST: MOCK_HOST_C}

MAC_PHONE = "aa:bb:cc:dd:ee:ff"
MAC_LAPTOP = "11:22:33:44:55:66"
MAC_GUEST = "99:88:77:66:55:44"


def router_subentry_data(config: dict[str, Any]) -> dict[str, Any]:
    """Return the subentry data for a router configuration."""
    return {
        "data": dict(config),
        "subentry_type": SUBENTRY_TYPE_ROUTER,
        "title": config[CONF_HOST],
        "unique_id": config[CONF_HOST],
    }


class HeldPolls:
    """Hold the tick's poll jobs so the test settles each one itself.

    Each router's poll is submitted to the executor by the tick; this
    intercepts the loop's run_in_executor and returns, for each poll, a
    future the test keeps pending, so a poll can outlive its tick's
    deadline or settle in the order and at the time the test wants,
    without a blocked executor worker. settle runs the poll's function
    and completes the future with the poll's own result or exception, so
    the poll's mock calls and sighting stamps happen when the test
    settles it, not when the tick submitted it. Settle or cancel every
    held poll before the next tick starts, as a router is never polled
    twice in parallel.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Hold the polls the ticks submit while the context is active."""
        self._hass = hass
        self._executor = hass.loop.run_in_executor
        self._submissions: dict[str, int] = {}
        self._polls: dict[
            str,
            tuple[Callable[[_UbusHost], Any], _UbusHost, asyncio.Future[ClientView]],
        ] = {}
        self._patcher: Any

    def __enter__(self) -> Self:
        """Start holding the loop's poll submissions."""
        self._patcher = patch.object(
            self._hass.loop, "run_in_executor", side_effect=self._intercept
        )
        self._patcher.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        """Cancel the still-held polls and restore the executor."""
        for _, _, poll in self._polls.values():
            poll.cancel()
        self._patcher.stop()

    def _intercept(self, *args: Any, **kwargs: Any) -> asyncio.Future:
        if len(args) >= 3 and isinstance(args[2], _UbusHost):
            poll = self._hass.loop.create_future()
            host = args[2].host
            self._submissions[host] = self._submissions.get(host, 0) + 1
            self._polls[host] = (args[1], args[2], poll)
            return poll
        return self._executor(*args, **kwargs)

    def submission_count(self, host: str) -> int:
        """How many polls the ticks have submitted for the host."""
        return self._submissions.get(host, 0)

    def held_hosts(self) -> list[str]:
        """The hosts whose polls are currently held."""
        return list(self._polls)

    async def _await_poll(
        self, host: str
    ) -> tuple[Callable[[_UbusHost], Any], _UbusHost, asyncio.Future[ClientView]]:
        """Yield until a poll for the host is held, failing fast if not."""
        for _ in range(1000):
            if poll := self._polls.get(host):
                return poll
            await asyncio.sleep(0)
        raise AssertionError(f"no poll held for {host}")

    async def await_started(self, host: str) -> None:
        """Yield until the tick has started a poll for the host."""
        await self._await_poll(host)

    async def await_started_count(self, count: int) -> None:
        """Yield until the tick has started at least this many polls."""
        for _ in range(1000):
            if len(self._polls) >= count:
                return
            await asyncio.sleep(0)
        raise AssertionError(f"only {len(self._polls)} polls held, wanted {count}")

    async def settle(self, host: str) -> None:
        """Settle the host's held poll with the poll's own result."""
        run, poll_host, poll = await self._await_poll(host)
        del self._polls[host]
        try:
            result = run(poll_host)
        # The poll's exception must reach the future, not the test's task.
        except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001
            poll.set_exception(exc)
        else:
            poll.set_result(result)

    def cancel(self, host: str) -> None:
        """Cancel the host's held poll, as a cancelled tick would."""
        _, _, poll = self._polls[host]
        del self._polls[host]
        poll.cancel()

    def poll_future(self, host: str) -> asyncio.Future[ClientView]:
        """The host's held poll future."""
        return self._polls[host][2]

    async def was_cancelled(self, host: str) -> None:
        """Yield until the host's held poll has been cancelled."""
        poll = self.poll_future(host)
        for _ in range(1000):
            if poll.cancelled():
                return
            await asyncio.sleep(0)
        raise AssertionError(f"the poll for {host} was not cancelled")


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.ubus.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def dhcp_software() -> str:
    """Return the DHCP software the router subentry is created with."""
    return DEFAULT_DHCP_SOFTWARE


@pytest.fixture
def mock_config_entry(dhcp_software: str) -> MockConfigEntry:
    """Return a mock hub entry with a single router subentry."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data({**MOCK_CONFIG, CONF_DHCP_SOFTWARE: dhcp_software})
        ],
    )


@pytest.fixture
def two_router_hub() -> MockConfigEntry:
    """Return a mock hub entry with two router subentries."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={},
        title=HUB_TITLE,
        subentries_data=[
            router_subentry_data(MOCK_CONFIG),
            router_subentry_data(MOCK_HOST_CONFIG_B),
        ],
    )


@pytest.fixture
def mock_ubus() -> Generator[MagicMock]:
    """Mock the Ubus client with the raw router API responses."""
    with (
        patch("homeassistant.components.ubus.coordinator.Ubus", autospec=True) as mock,
        patch("homeassistant.components.ubus.config_flow.Ubus", new=mock),
    ):
        instance = mock.return_value
        instance.session_id = None

        def _connect() -> str:
            instance.session_id = "session-id"
            return "session-id"

        instance.connect.side_effect = _connect
        instance.get_hostapd.return_value = {
            "hostapd.wlan0": {},
            "hostapd.wlan1": {},
        }

        # Some clients appear only in one WLAN interface.  Others (particularly
        # clients that roam between WLAN interfaces) can appear on more than one.
        # Authorization can be different among interface views of the same client.
        def _hostapd_clients(interface: str):
            if interface == "hostapd.wlan0":
                return {
                    "clients": {
                        MAC_PHONE: {"authorized": True},
                        MAC_LAPTOP: {"authorized": True},
                    }
                }
            return {
                "clients": {
                    MAC_PHONE: {"authorized": False},
                    MAC_GUEST: {"authorized": False},
                }
            }

        instance.get_hostapd_clients.side_effect = _hostapd_clients
        instance.get_uci_config.return_value = {
            "values": {"cfg01": {"leasefile": "/var/dhcp/dnsmasq.leases"}}
        }
        instance.file_read.return_value = {
            "data": (
                "1600000000 aa:bb:cc:dd:ee:ff 192.168.1.10 my-phone *\n"
                "1600000000 11:22:33:44:55:66 192.168.1.11 my-laptop *"
            )
        }
        instance.get_dhcp_method.return_value = {
            "device": {
                "br-lan": {
                    "leases": [
                        {"mac": "aabbccddeeff", "hostname": "my-phone"},
                        {"mac": "112233445566", "hostname": "my-laptop"},
                    ]
                }
            }
        }
        yield mock


@pytest.fixture
def mock_ubus_by_host() -> Generator[tuple[MagicMock, dict[str, MagicMock]]]:
    """Mock the Ubus client with a separate client instance per router host."""
    instances: dict[str, MagicMock] = {}

    def _create(
        url: str, username: str, password: str, verify: bool = True, **kwargs: Any
    ) -> MagicMock:
        host = (
            url.removeprefix("https://").removeprefix("http://").removesuffix("/ubus")
        )
        if host not in instances:
            instance = MagicMock()
            instance.session_id = None

            def _connect() -> str:
                instance.session_id = "session-id"
                return "session-id"

            instance.connect.side_effect = _connect
            instance.get_hostapd.return_value = {"hostapd.wlan0": {}}
            instance.get_hostapd_clients.return_value = {"clients": {}}
            instance.get_uci_config.return_value = {
                "values": {"cfg01": {"leasefile": "/var/dhcp/dnsmasq.leases"}}
            }
            instance.file_read.return_value = {"data": ""}
            instances[host] = instance
        return instances[host]

    with (
        patch(
            "homeassistant.components.ubus.coordinator.Ubus", side_effect=_create
        ) as mock,
        patch("homeassistant.components.ubus.config_flow.Ubus", side_effect=_create),
    ):
        # Pre-create the known hosts so tests can configure the clients
        # before the entry is set up.
        _create(f"http://{MOCK_HOST}/ubus", "root", "password", verify=True)
        _create(f"http://{MOCK_HOST_B}/ubus", "root", "password", verify=True)
        _create(f"http://{MOCK_HOST_C}/ubus", "root", "password", verify=True)
        yield mock, instances
