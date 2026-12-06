"""Fixtures for the OpenWrt (ubus) integration tests."""

import asyncio
from collections.abc import Generator
from typing import Any, Self
from unittest.mock import DEFAULT, AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.ubus.const import (
    CONF_DHCP_SOFTWARE,
    DEFAULT_DHCP_SOFTWARE,
    DOMAIN,
    HUB_TITLE,
    SUBENTRY_TYPE_ROUTER,
)
from homeassistant.components.ubus.coordinator import UPDATE_INTERVAL
from homeassistant.components.ubus.poll_queue import poll_queue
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


class _Hold:
    """One host's held client call, and how it settles.

    The client call runs in an executor worker, but the hold is
    signalled through the loop with asyncio primitives: the worker
    bridges with run_coroutine_threadsafe, and every state the test
    waits on is set and awaited on the loop.
    """

    def __init__(
        self,
        method: MagicMock,
        loop: asyncio.AbstractEventLoop,
        cond: asyncio.Condition,
    ) -> None:
        """Hold the host's client-read mock until the test settles it."""
        self.method = method
        self.prev: Any = None
        self.effect: Any = None
        self.loop = loop
        self.cond = cond
        self.starts = 0
        self.awaited = 0
        self.holding = False
        self.released = asyncio.Event()
        self.finished = asyncio.Event()
        self.stamped = asyncio.Event()
        self.stamped_delivered = False

    def install(self) -> None:
        """Hold the client call; remember the mock's prior effect."""
        self.prev = self.method.side_effect
        self.method.side_effect = self._held

    def uninstall(self) -> None:
        """Restore the mock's prior effect."""
        self.method.side_effect = self.prev

    def _held(self, *args: Any, **kwargs: Any) -> Any:
        # A router is never polled twice in parallel, so every client
        # call is held in its worker until the test settles it.
        return asyncio.run_coroutine_threadsafe(
            self._settle(args, kwargs), self.loop
        ).result()

    async def _settle(self, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
        if self.holding:
            # A previous poll of this host still holds the client call,
            # so this one answers immediately instead of holding behind
            # it: a tick polls a host whose older poll has not settled
            # yet only across ticks, and holding here would stall the
            # new tick past its deadline.
            return self._answer(args, kwargs)
        async with self.cond:
            self.starts += 1
            self.holding = True
            self.cond.notify_all()
        try:
            await self.released.wait()
            result = self._answer(args, kwargs)
            # Wrap the delivered table so the worker's first read of it
            # marks that it has passed the poll's sighting stamp.
            if isinstance(result, dict):
                result = _DeliveredTable(result, self)
                self.stamped_delivered = True
            return result
        finally:
            async with self.cond:
                self.holding = False
                self.cond.notify_all()
            self.finished.set()

    def _mark_stamped(self) -> None:
        """Record that the worker has read the delivered table past the stamp."""
        self.stamped.set()

    def _answer(self, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
        """Answer with the mock's configured value or effect."""
        effect = self.effect if self.effect is not None else self.prev
        self.effect = None
        if effect is not None:
            if isinstance(effect, BaseException):
                raise effect
            if isinstance(effect, type) and issubclass(effect, BaseException):
                raise effect()
            if (result := effect(*args, **kwargs)) is not DEFAULT:
                return result
        return self.method.return_value


class _DeliveredTable(dict):
    """The delivered hostapd table, signalling when the worker reads it.

    The worker stamps the poll's sighting immediately after the held call
    returns, then reads this table.  Signalling on the first read marks that
    the worker has passed the stamp, so settle can wait for it on the clock
    the test froze, without reaching into the poll's executor job.
    """

    def __init__(self, data: dict, hold: _Hold) -> None:
        super().__init__(data)
        self._hold = hold
        self._signaled = False

    def _signal(self) -> None:
        if not self._signaled:
            self._signaled = True
            self._hold.loop.call_soon_threadsafe(self._hold._mark_stamped)

    def __getitem__(self, key: Any) -> Any:
        self._signal()
        return super().__getitem__(key)

    def get(self, key: Any, default: Any = None) -> Any:
        self._signal()
        return super().get(key, default)


class HeldPolls:
    """Hold the tick's polls in each router's mocked Ubus client.

    A tick's poll reads a router's clients through that router's own
    mocked Ubus client, so holding the client call holds the poll in
    its executor worker: a poll can outlive its tick's deadline, and
    settles in the order and at the time the test wants. settle
    releases the held call, which then answers with whatever the mock
    is configured with, so the poll's result or failure happens when
    the test settles it, not when the tick submitted it. Settle every
    held poll before leaving the context, as a router is never polled
    twice in parallel.
    """

    def __init__(self, ubus_by_host: dict[str, MagicMock], hass: HomeAssistant) -> None:
        """Hold the client calls of every mocked router host."""
        self._hass = hass
        loop = asyncio.get_running_loop()
        self._cond = asyncio.Condition()
        self._holds = {
            host: _Hold(ubus_by_host[host].get_hostapd_clients, loop, self._cond)
            for host in ubus_by_host
        }

    def __enter__(self) -> Self:
        """Start holding every host's client call."""
        for hold in self._holds.values():
            hold.install()
        return self

    def __exit__(self, *exc_info: object) -> None:
        """Release the still-held polls and restore the mocks."""
        for hold in self._holds.values():
            hold.released.set()
            hold.uninstall()

    async def await_started(self, host: str) -> None:
        """Yield until the host's poll has reached its held call."""
        hold = self._holds[host]
        async with self._cond:
            await self._cond.wait_for(lambda: hold.starts > hold.awaited)
            hold.awaited = hold.starts

    async def await_started_count(self, count: int) -> None:
        """Yield until at least this many polls are held."""
        async with self._cond:
            await self._cond.wait_for(lambda: len(self.held_hosts()) >= count)

    async def started_host(self) -> str:
        """Yield until any poll starts, returning the host it started on."""
        async with self._cond:
            await self._cond.wait_for(
                lambda: any(hold.starts > hold.awaited for hold in self._holds.values())
            )
            for host, hold in self._holds.items():
                if hold.starts > hold.awaited:
                    hold.awaited = hold.starts
                    return host
            raise AssertionError("no poll started")

    def held_hosts(self) -> list[str]:
        """The hosts whose polls are currently held."""
        return [host for host, hold in self._holds.items() if hold.holding]

    def submission_count(self, host: str) -> int:
        """How many polls the ticks have started for the host."""
        return self._holds[host].starts

    def fail(self, host: str, effect: Any) -> None:
        """Make the host's next settled poll raise or run this effect."""
        self._holds[host].effect = effect

    async def settle(self, host: str) -> None:
        """Release the host's held poll and wait until it has fully settled.

        Waiting for the worker to read the delivered table keeps the poll's
        sighting stamp on the clock the test froze at settle time: the worker
        captures its observation time only after the hold is released, and
        would otherwise read whatever clock the test has advanced to.

        The worker still has to finish the poll after the held call
        answers, and the poll leaves the queue's pending list only
        when its future resolves; waiting for that keeps a tick
        started next from skipping the host as in flight instead of
        re-polling it.
        """
        hold = self._holds[host]
        async with self._cond:
            await self._cond.wait_for(lambda: hold.holding)
        hold.released.set()
        await hold.finished.wait()
        while poll_queue(self._hass).async_pending_poll(host) is not None:
            await asyncio.sleep(0)
        hold.finished.clear()
        hold.released.clear()
        if hold.stamped_delivered:
            await hold.stamped.wait()
            hold.stamped.clear()
            hold.stamped_delivered = False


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
        # The autospec'd instance only offers the class's attributes, so
        # mirror the real Ubus constructor, which stores the timeout.
        instance.timeout = UPDATE_INTERVAL.total_seconds()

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
