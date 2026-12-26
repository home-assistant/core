"""Go2rtc test configuration."""

from collections.abc import AsyncGenerator, Generator
from pathlib import Path
import socket
from typing import Any
from unittest.mock import AsyncMock, Mock, create_autospec, patch

from aiohttp import ClientSession, TCPConnector, web
from aiohttp.abc import AbstractResolver
from awesomeversion import AwesomeVersion
from go2rtc_client.exceptions import Go2RtcClientError
from go2rtc_client.rest import (
    _PreloadClient,
    _SchemesClient,
    _StreamClient,
    _WebRTCClient,
)
from go2rtc_client.ws import Go2RtcWsClient
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockModule,
    mock_config_flow,
    mock_integration,
    mock_platform,
    setup_test_component_platform,
)
from yarl import URL

from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.components.go2rtc.const import DOMAIN, RECOMMENDED_VERSION
from homeassistant.components.go2rtc.native_restream import Signal
from homeassistant.components.go2rtc.server import Server
from homeassistant.config_entries import ConfigEntry, ConfigEntryState, ConfigFlow
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from . import MockCamera
from .common import RestreamHarness

GO2RTC_PATH = "homeassistant.components.go2rtc"


@pytest.fixture
def rest_client() -> Generator[AsyncMock]:
    """Mock a go2rtc rest client."""
    with (
        patch(
            "homeassistant.components.go2rtc.Go2RtcRestClient", autospec=True
        ) as mock_client,
        patch("homeassistant.components.go2rtc.server.Go2RtcRestClient", mock_client),
    ):
        client = mock_client.return_value
        client.schemes = schemes = Mock(spec_set=_SchemesClient)
        schemes.list.return_value = {
            "onvif",
            "exec",
            "http",
            "rtmps",
            "https",
            "rtmpx",
            "httpx",
            "rtsps",
            "webrtc",
            "rtmp",
            "tcp",
            "rtsp",
            "rtspx",
            "ffmpeg",
        }
        client.streams = streams = Mock(spec_set=_StreamClient)
        streams.list.return_value = {}
        client.validate_server_version = AsyncMock(
            return_value=AwesomeVersion(RECOMMENDED_VERSION)
        )
        client.webrtc = Mock(spec_set=_WebRTCClient)
        client.preload = preload = Mock(spec_set=_PreloadClient)
        preload.list.return_value = {}
        yield client


@pytest.fixture(
    params=[
        pytest.param("streams.list", id="list_streams"),
        pytest.param("streams.add", id="add_stream"),
        pytest.param("get_jpeg_snapshot", id="get_snapshot"),
    ]
)
def snapshot_error(
    request: pytest.FixtureRequest, rest_client: AsyncMock
) -> Go2RtcClientError:
    """Make a go2rtc request fail while getting a snapshot."""
    error = Go2RtcClientError()
    rest_client.configure_mock(**{f"{request.param}.side_effect": error})
    return error


@pytest.fixture
def ws_client() -> Generator[Mock]:
    """Mock a go2rtc websocket client."""
    with patch(
        "homeassistant.components.go2rtc.Go2RtcWsClient", autospec=True
    ) as ws_client_mock:
        yield ws_client_mock.return_value


@pytest.fixture
def ws_clients() -> Generator[list[Mock]]:
    """Mock go2rtc websocket clients with a separate mock per created client."""
    clients: list[Mock] = []

    def create_client(*args: Any, **kwargs: Any) -> Mock:
        clients.append(client := create_autospec(Go2RtcWsClient, instance=True))
        return client

    with patch(f"{GO2RTC_PATH}.Go2RtcWsClient", side_effect=create_client):
        yield clients


@pytest.fixture
def server_stdout() -> list[str]:
    """Server stdout lines."""
    return [
        "09:00:03.466 INF go2rtc platform=linux/amd64 revision=780f378 version=1.9.5",
        "09:00:03.466 INF config path=/tmp/go2rtc.yaml",
        "09:00:03.467 INF [rtsp] listen addr=:8554",
        "09:00:03.467 INF [api] listen addr=127.0.0.1:1984",
        "09:00:03.467 INF [webrtc] listen addr=:8555/tcp",
    ]


@pytest.fixture
def mock_create_subprocess(server_stdout: list[str]) -> Generator[AsyncMock]:
    """Mock create_subprocess_exec."""
    with patch(f"{GO2RTC_PATH}.server.asyncio.create_subprocess_exec") as mock_subproc:
        subproc = AsyncMock()
        subproc.terminate = Mock()
        subproc.kill = Mock()
        subproc.returncode = None
        # Simulate process output
        subproc.stdout.__aiter__.return_value = iter(
            [f"{entry}\n".encode() for entry in server_stdout]
        )
        mock_subproc.return_value = subproc
        yield mock_subproc


@pytest.fixture
def server_start(mock_create_subprocess: AsyncMock) -> Generator[AsyncMock]:
    """Mock start of a go2rtc server."""
    with patch(
        f"{GO2RTC_PATH}.server.Server.start", wraps=Server.start, autospec=True
    ) as mock_server_start:
        yield mock_server_start


@pytest.fixture
def server_stop() -> Generator[AsyncMock]:
    """Mock stop of a go2rtc server."""
    with (
        patch(
            f"{GO2RTC_PATH}.server.Server.stop", wraps=Server.stop, autospec=True
        ) as mock_server_stop,
    ):
        yield mock_server_stop


@pytest.fixture
def server(server_start: AsyncMock, server_stop: AsyncMock) -> Generator[AsyncMock]:
    """Mock a go2rtc server."""
    with patch(f"{GO2RTC_PATH}.Server", wraps=Server) as mock_server:
        yield mock_server


@pytest.fixture(name="is_docker_env")
def is_docker_env_fixture() -> bool:
    """Fixture to provide is_docker_env return value."""
    return True


@pytest.fixture
def mock_is_docker_env(is_docker_env: bool) -> Generator[Mock]:
    """Mock is_docker_env."""
    with patch(
        "homeassistant.components.go2rtc.is_docker_env",
        return_value=is_docker_env,
    ) as mock_is_docker_env:
        yield mock_is_docker_env


@pytest.fixture(name="go2rtc_binary")
def go2rtc_binary_fixture() -> str:
    """Fixture to provide go2rtc binary name."""
    return "/usr/bin/go2rtc"


@pytest.fixture
def mock_get_binary(go2rtc_binary: str) -> Generator[Mock]:
    """Mock _get_binary."""
    with patch(
        "homeassistant.components.go2rtc.shutil.which",
        return_value=go2rtc_binary,
    ) as mock_which:
        yield mock_which


@pytest.fixture
async def init_integration(
    hass: HomeAssistant,
    rest_client: AsyncMock,
    mock_is_docker_env: Generator[Mock],
    mock_get_binary: Generator[Mock],
    server: Mock,
) -> None:
    """Initialize the go2rtc integration."""
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {}})


TEST_DOMAIN = "test"


@pytest.fixture
def integration_config_entry(hass: HomeAssistant) -> ConfigEntry:
    """Test mock config entry."""
    entry = MockConfigEntry(domain=TEST_DOMAIN)
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def camera_unique_id() -> str | None:
    """Camera unique ID."""
    return "camera_unique_id"


async def _setup_test_integration(
    hass: HomeAssistant,
    integration_config_entry: ConfigEntry,
    cameras: list[MockCamera],
) -> None:
    """Set up the test integration with the given cameras."""

    async def async_setup_entry_init(
        hass: HomeAssistant, config_entry: ConfigEntry
    ) -> None:
        """Set up test config entry."""
        await hass.config_entries.async_forward_entry_setups(
            config_entry, [Platform.CAMERA]
        )

    async def async_unload_entry_init(
        hass: HomeAssistant, config_entry: ConfigEntry
    ) -> None:
        """Unload test config entry."""
        await hass.config_entries.async_forward_entry_unload(
            config_entry, Platform.CAMERA
        )

    mock_integration(
        hass,
        MockModule(
            TEST_DOMAIN,
            async_setup_entry=async_setup_entry_init,
            async_unload_entry=async_unload_entry_init,
        ),
    )
    setup_test_component_platform(hass, CAMERA_DOMAIN, cameras, from_config_entry=True)
    mock_platform(hass, f"{TEST_DOMAIN}.config_flow", Mock())

    with mock_config_flow(TEST_DOMAIN, ConfigFlow):
        assert await hass.config_entries.async_setup(integration_config_entry.entry_id)
        await hass.async_block_till_done()


@pytest.fixture
async def init_test_integration(
    hass: HomeAssistant,
    integration_config_entry: ConfigEntry,
    camera_unique_id: str | None,
) -> MockCamera:
    """Initialize components."""
    camera = MockCamera(camera_unique_id)
    await _setup_test_integration(hass, integration_config_entry, [camera])
    return camera


@pytest.fixture
async def init_test_integration_two_cameras(
    hass: HomeAssistant,
    integration_config_entry: ConfigEntry,
) -> tuple[MockCamera, MockCamera]:
    """Initialize components with two cameras."""
    cameras = (
        MockCamera("camera_unique_id_1"),
        MockCamera("camera_unique_id_2", "Test 2"),
    )
    await _setup_test_integration(hass, integration_config_entry, list(cameras))
    return cameras


@pytest.fixture
def server_dir(tmp_path: Path) -> Generator[Path]:
    """Fixture to provide a temporary directory for the server."""
    server_dir = tmp_path / "go2rtc"
    server_dir.mkdir()
    with patch(
        "homeassistant.components.go2rtc.mkdtemp",
        return_value=str(server_dir),
    ):
        yield server_dir


@pytest.fixture
async def restream() -> AsyncGenerator[RestreamHarness]:
    """Set up a mock go2rtc HTTP API and native camera callbacks."""
    async with ClientSession() as client:
        harness = RestreamHarness(client)

        async def answer(_sdp: str, _session_id: str, emit: Signal) -> None:
            """Emit a candidate before the answer to exercise ordering."""
            emit("candidate", "candidate:remote")
            emit("answer", "fake-answer")

        harness.offer.side_effect = answer
        app = web.Application()
        app.router.add_get("/api", harness.application_info)
        app.router.add_get("/api/schemes", harness.schemes)
        app.router.add_get("/api/preload", harness.preloads)
        app.router.add_put("/api/streams", harness.put)
        app.router.add_delete("/api/streams", harness.delete)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        harness.api_url = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            yield harness
        finally:
            for lease in harness.leases:
                await lease.close()
            await runner.cleanup()


@pytest.fixture
async def mock_managed_go2rtc(
    hass: HomeAssistant,
    restream: RestreamHarness,
    mock_is_docker_env: Mock,
    mock_get_binary: Mock,
) -> AsyncGenerator[None]:
    """Set up managed go2rtc with its external process and transport mocked."""
    resolver = create_autospec(AbstractResolver, instance=True)
    port = URL(restream.api_url).port
    assert port is not None
    resolver.resolve.return_value = [
        {
            "hostname": "localhost",
            "host": "127.0.0.1",
            "port": port,
            "family": socket.AF_INET,
            "proto": socket.IPPROTO_TCP,
            "flags": socket.AI_NUMERICHOST,
        }
    ]
    # Substitute a TCP transport for the external process's Unix socket.
    with (
        patch(f"{GO2RTC_PATH}.Server", autospec=True),
        patch(
            f"{GO2RTC_PATH}.UnixConnector",
            return_value=TCPConnector(resolver=resolver),
        ),
    ):
        assert await async_setup_component(hass, DOMAIN, {DOMAIN: {}})
        await hass.async_block_till_done()
        (entry,) = hass.config_entries.async_entries(DOMAIN)
        assert entry.state is ConfigEntryState.LOADED
        yield
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
