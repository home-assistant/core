"""Test the exception handling in subprocess version of async_ping."""

import socket
import threading
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.ping.helpers import PingDataICMPLib, PingDataSubProcess
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er


class MockAsyncSubprocess:
    """Minimal mock of asyncio.subprocess.Process for testing."""

    def __init__(self, killsig=ProcessLookupError, **kwargs) -> None:
        """Store provided exception type for later."""
        self.killsig = killsig

    async def communicate(self) -> None:
        """Fails immediately with a timeout."""
        raise TimeoutError

    def kill(self) -> None:
        """Raise preset exception when called."""
        raise self.killsig


@pytest.mark.parametrize("exc", [TypeError, ProcessLookupError])
async def test_async_ping_expected_exceptions(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    exc: Exception,
) -> None:
    """Test PingDataSubProcess.async_ping handles expected exceptions."""
    with patch(
        "asyncio.create_subprocess_exec", return_value=MockAsyncSubprocess(killsig=exc)
    ):
        # Actual parameters irrelevant, as subprocess will not be created
        ping = PingDataSubProcess(hass, host="10.10.10.10", count=3, privileged=False)
        assert await ping.async_ping() is None


async def test_async_ping_unexpected_exceptions(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test PingDataSubProcess.async_ping does not suppress unexpected exceptions."""
    with patch(
        "asyncio.create_subprocess_exec",
        return_value=MockAsyncSubprocess(killsig=KeyboardInterrupt),
    ):
        # Actual parameters irrelevant, as subprocess will not be created
        ping = PingDataSubProcess(hass, host="10.10.10.10", count=3, privileged=False)
        with pytest.raises(KeyboardInterrupt):
            assert await ping.async_ping() is None


class MockCompletedSubprocess:
    """Mock of asyncio.subprocess.Process that finishes with given output."""

    def __init__(self, stdout: bytes, stderr: bytes, returncode: int) -> None:
        """Store the output to return."""
        self._stdout = stdout
        self._stderr = stderr
        self.returncode = returncode

    async def communicate(self) -> tuple[bytes, bytes]:
        """Return the stored output."""
        return self._stdout, self._stderr


@pytest.mark.parametrize(
    ("stdout", "returncode"),
    [
        pytest.param(
            b"PING 10.10.10.10 (10.10.10.10) 56(84) bytes of data.\n\n"
            b"--- 10.10.10.10 ping statistics ---\n"
            b"3 packets transmitted, 0 received, 100% packet loss, time 2040ms\n",
            1,
            id="linux",
        ),
        pytest.param(
            b"PING 10.10.10.10 (10.10.10.10): 56 data bytes\n\n"
            b"--- 10.10.10.10 ping statistics ---\n"
            b"3 packets transmitted, 0 packets received, 100.0% packet loss\n",
            2,
            id="macos",
        ),
        pytest.param(
            b"PING 10.10.10.10 (10.10.10.10): 56 data bytes\n\n"
            b"--- 10.10.10.10 ping statistics ---\n"
            b"3 packets transmitted, 0 packets received, 100% packet loss\n",
            1,
            id="busybox",
        ),
    ],
)
async def test_async_update_no_replies(
    hass: HomeAssistant, stdout: bytes, returncode: int
) -> None:
    """Test a resolvable host without replies reports 100% packet loss."""
    with patch(
        "asyncio.create_subprocess_exec",
        return_value=MockCompletedSubprocess(stdout, b"", returncode),
    ):
        ping = PingDataSubProcess(hass, host="10.10.10.10", count=3, privileged=False)
        await ping.async_update()

    assert ping.is_alive is False
    assert ping.data == {"loss": 100.0}


@pytest.mark.parametrize(
    ("stderr", "returncode"),
    [
        pytest.param(
            b"ping: nohost.invalid: Name or service not known\n", 2, id="linux"
        ),
        pytest.param(
            b"ping: cannot resolve nohost.invalid: Unknown host\n", 68, id="macos"
        ),
        pytest.param(b"ping: bad address 'nohost.invalid'\n", 1, id="busybox"),
    ],
)
async def test_async_update_name_not_resolved(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    stderr: bytes,
    returncode: int,
) -> None:
    """Test an unresolvable host clears stale data and reports no measurement."""
    ping = PingDataSubProcess(hass, host="nohost.invalid", count=3, privileged=False)
    ping.data = {"min": "1.0", "avg": "1.0", "max": "1.0", "loss": 0.0}
    ping.is_alive = True
    with patch(
        "asyncio.create_subprocess_exec",
        return_value=MockCompletedSubprocess(b"", stderr, returncode),
    ):
        await ping.async_update()

    assert ping.is_alive is False
    assert ping.data is None
    # Return code 1 means unreachable, so only higher codes log an error
    assert ("Error running command" in caplog.text) is (returncode > 1)


@pytest.mark.parametrize(
    ("stdout", "expected"),
    [
        pytest.param(
            b"--- 10.10.10.10 ping statistics ---\n"
            b"3 packets transmitted, 2 received, 33.3333% packet loss, time 2003ms\n"
            b"rtt min/avg/max/mdev = 1.100/1.200/1.300/0.100 ms\n",
            {
                "min": "1.100",
                "avg": "1.200",
                "max": "1.300",
                "mdev": "0.100",
                "loss": 33.3333,
            },
            id="linux",
        ),
        pytest.param(
            b"--- 10.10.10.10 ping statistics ---\n"
            b"3 packets transmitted, 3 packets received, 0% packet loss\n"
            b"round-trip min/avg/max = 1.100/1.200/1.300 ms\n",
            {"min": "1.100", "avg": "1.200", "max": "1.300", "loss": 0.0},
            id="busybox",
        ),
    ],
)
async def test_async_update_replies(
    hass: HomeAssistant, stdout: bytes, expected: dict[str, str | float]
) -> None:
    """Test a reachable host reports round trip times and packet loss."""
    with patch(
        "asyncio.create_subprocess_exec",
        return_value=MockCompletedSubprocess(stdout, b"", 0),
    ):
        ping = PingDataSubProcess(hass, host="10.10.10.10", count=3, privileged=False)
        await ping.async_update()

    assert ping.is_alive is True
    assert ping.data == expected


async def test_async_ping_subprocess_uses_c_locale(hass: HomeAssistant) -> None:
    """Test the ping binary runs in the C locale so its output can be parsed."""
    ping = PingDataSubProcess(hass, host="10.10.10.10", count=3, privileged=False)
    with patch(
        "asyncio.create_subprocess_exec",
        return_value=MockCompletedSubprocess(b"", b"", 1),
    ) as mock_exec:
        await ping.async_update()

    assert mock_exec.call_args.kwargs["env"]["LC_ALL"] == "C"


async def test_async_ping_subprocess_unparsable_round_trip(hass: HomeAssistant) -> None:
    """Test output with packet statistics but an unparsable round trip line."""
    ping = PingDataSubProcess(hass, host="10.10.10.10", count=3, privileged=False)
    with patch(
        "asyncio.create_subprocess_exec",
        return_value=MockCompletedSubprocess(
            b"3 packets transmitted, 3 received, 0% packet loss\nrtt min/avg/max/mdev = garbled\n",
            b"",
            0,
        ),
    ):
        await ping.async_update()

    assert ping.is_alive is False
    assert ping.data is None


async def test_icmp_resolves_hostname_before_pinging(hass: HomeAssistant) -> None:
    """Test a hostname is resolved to an IP before being passed to icmplib.

    icmplib performs a blocking getaddrinfo for hostnames its narrow pattern
    does not match, so the integration must resolve them in the executor first.
    """
    addrinfo = [
        (socket.AF_INET, socket.SOCK_DGRAM, 0, "", ("192.168.1.50", 0)),
    ]
    resolver_calls: list[tuple[object, ...]] = []
    resolver_threads: list[threading.Thread] = []

    def resolve(*args: object) -> list[tuple[int, int, int, str, tuple[str, int]]]:
        resolver_calls.append(args)
        resolver_threads.append(threading.current_thread())
        return addrinfo

    # Use a plain function: the test hass fixture runs Mock executor targets
    # inline, which would hide whether the lookup really used the executor.
    with (
        patch("homeassistant.components.ping.helpers.socket.getaddrinfo", new=resolve),
        patch("homeassistant.components.ping.helpers.async_ping") as mock_ping,
    ):
        ping = PingDataICMPLib(hass, host="nas.lan.", count=3, privileged=False)
        await ping.async_update()

    assert resolver_calls == [("nas.lan.", None, socket.AF_UNSPEC, socket.SOCK_DGRAM)]
    # The blocking lookup must not run in the event-loop thread.
    assert len(resolver_threads) == 1
    assert resolver_threads[0] is not threading.current_thread()
    assert mock_ping.call_args.args[0] == "192.168.1.50"


async def test_icmp_skips_resolution_for_ip_address(hass: HomeAssistant) -> None:
    """Test an IP address is passed through without a DNS lookup."""
    with (
        patch(
            "homeassistant.components.ping.helpers.socket.getaddrinfo"
        ) as mock_getaddrinfo,
        patch("homeassistant.components.ping.helpers.async_ping") as mock_ping,
    ):
        ping = PingDataICMPLib(hass, host="10.10.10.10", count=3, privileged=False)
        await ping.async_update()

    mock_getaddrinfo.assert_not_called()
    assert mock_ping.call_args.args[0] == "10.10.10.10"


async def test_icmp_resolution_failure_marks_host_unavailable(
    hass: HomeAssistant,
) -> None:
    """Test a DNS failure marks the host unavailable instead of raising."""
    with (
        patch(
            "homeassistant.components.ping.helpers.socket.getaddrinfo",
            side_effect=socket.gaierror("name resolution failed"),
        ),
        patch("homeassistant.components.ping.helpers.async_ping") as mock_ping,
    ):
        ping = PingDataICMPLib(hass, host="unresolvable.lan", count=3, privileged=False)
        await ping.async_update()

    assert ping.is_alive is False
    assert ping.data is None
    mock_ping.assert_not_called()


async def test_icmp_prefers_ipv4_when_both_families_resolve(
    hass: HomeAssistant,
) -> None:
    """Test IPv4 is preferred, matching icmplib's default family selection."""
    addrinfo = [
        (socket.AF_INET6, socket.SOCK_DGRAM, 0, "", ("2001:db8::1", 0, 0, 0)),
        (socket.AF_INET, socket.SOCK_DGRAM, 0, "", ("192.168.1.60", 0)),
    ]
    with (
        patch(
            "homeassistant.components.ping.helpers.socket.getaddrinfo",
            return_value=addrinfo,
        ),
        patch("homeassistant.components.ping.helpers.async_ping") as mock_ping,
    ):
        ping = PingDataICMPLib(hass, host="dual.lan", count=3, privileged=False)
        await ping.async_update()

    assert mock_ping.call_args.args[0] == "192.168.1.60"


async def test_icmp_empty_resolution_marks_host_unavailable(
    hass: HomeAssistant,
) -> None:
    """Test an empty DNS result marks the host unavailable."""
    with (
        patch(
            "homeassistant.components.ping.helpers.socket.getaddrinfo",
            return_value=[],
        ),
        patch("homeassistant.components.ping.helpers.async_ping") as mock_ping,
    ):
        ping = PingDataICMPLib(hass, host="empty.lan", count=3, privileged=False)
        await ping.async_update()

    assert ping.is_alive is False
    assert ping.data is None
    mock_ping.assert_not_called()


async def test_icmp_falls_back_to_ipv6_address(hass: HomeAssistant) -> None:
    """Test an IPv6-only resolution is passed to icmplib."""
    addrinfo = [
        (socket.AF_INET6, socket.SOCK_DGRAM, 0, "", ("2001:db8::1", 0, 0, 0)),
    ]
    with (
        patch(
            "homeassistant.components.ping.helpers.socket.getaddrinfo",
            return_value=addrinfo,
        ),
        patch("homeassistant.components.ping.helpers.async_ping") as mock_ping,
    ):
        ping = PingDataICMPLib(hass, host="v6.lan", count=3, privileged=False)
        await ping.async_update()

    assert mock_ping.call_args.args[0] == "2001:db8::1"


async def test_icmp_preserves_ipv6_scope_id(hass: HomeAssistant) -> None:
    """Test a link-local IPv6 address keeps its interface zone."""
    addrinfo = [
        (socket.AF_INET6, socket.SOCK_DGRAM, 0, "", ("fe80::1", 0, 0, 2)),
    ]
    with (
        patch(
            "homeassistant.components.ping.helpers.socket.getaddrinfo",
            return_value=addrinfo,
        ),
        patch("homeassistant.components.ping.helpers.async_ping") as mock_ping,
    ):
        ping = PingDataICMPLib(hass, host="link-local.lan", count=3, privileged=False)
        await ping.async_update()

    assert mock_ping.call_args.args[0] == "fe80::1%2"
