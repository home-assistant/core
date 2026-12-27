"""Go2rtc server."""

import asyncio
from collections import deque
from contextlib import suppress
from functools import partial
import logging
import os
import re

from aiohttp import ClientSession
from go2rtc_client import Go2RtcRestClient

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.file import write_utf8_file

from .const import HA_MANAGED_API_PORT, HA_MANAGED_URL
from .util import get_go2rtc_unix_socket_path

_LOGGER = logging.getLogger(__name__)
_TERMINATE_TIMEOUT = 5
# Shorter for a cancelled start, which may have to finish within the final shutdown
_CANCELLED_START_TERMINATE_TIMEOUT = 1
_SETUP_TIMEOUT = 30
_SUCCESSFUL_BOOT_MESSAGE = "INF [api] listen addr="
_LOG_BUFFER_SIZE = 512
_RESPAWN_COOLDOWN = 1
_CONFIG_FILE_NAME = "go2rtc.yaml"

# Default configuration for HA
# - Unix socket for secure local communication
# - Basic auth enabled, including local connections
# - HTTP API only enabled when UI is enabled
# - Enable rtsp for localhost only as ffmpeg needs it
# - Clear default ice servers
_GO2RTC_CONFIG_FORMAT = r"""# This file is managed by Home Assistant
# Do not edit it manually

app:
  modules: {app_modules}

api:
  listen: "{listen_config}"
  unix_listen: "{unix_socket}"
  allow_paths: {api_allow_paths}
  local_auth: true
  username: {username}
  password: {password}

# ffmpeg needs the exec module
# Restrict execution to only ffmpeg binary
exec:
  allow_paths:
    - ffmpeg

rtsp:
  listen: "127.0.0.1:18554"

webrtc:
  listen: ":18555/tcp"
  ice_servers: []
"""

_APP_MODULES = (
    "api",
    "exec",  # Execution module for ffmpeg
    "ffmpeg",
    "http",
    "mjpeg",
    "onvif",
    "rtmp",
    "rtsp",
    "srtp",
    "webrtc",
    "ws",
)

_API_ALLOW_PATHS = (
    "/",  # UI static page and version control
    "/api",  # Main API path
    "/api/frame.jpeg",  # Snapshot functionality
    "/api/preload",  # Preload functionality
    "/api/schemes",  # Supported stream schemes
    "/api/streams",  # Stream management
    "/api/webrtc",  # Webrtc functionality
    "/api/ws",  # Websocket functionality (e.g. webrtc candidates)
)

# Additional modules when UI is enabled
_UI_APP_MODULES = (
    *_APP_MODULES,
    "debug",
)
# Additional api paths when UI is enabled
_UI_API_ALLOW_PATHS = (
    *_API_ALLOW_PATHS,
    "/api/config",  # UI config view
    "/api/log",  # UI log view
    "/api/streams.dot",  # UI network view
)

_LOG_LEVEL_MAP = {
    "TRC": logging.DEBUG,
    "DBG": logging.DEBUG,
    "INF": logging.DEBUG,
    "WRN": logging.WARNING,
    "ERR": logging.WARNING,
    "FTL": logging.ERROR,
    "PNC": logging.ERROR,
}


# go2rtc logs stream urls verbatim, which may embed camera credentials.
# Upstream strips the url userinfo since AlexxIT/go2rtc#2051, but no release
# includes it yet (v1.9.14 is the newest). It does not touch query parameters.
_URL_USERINFO = re.compile(r"://[^/?#\s@]+@")
_URL_CREDENTIAL_QUERY = re.compile(
    r"([?&](?:auth|user|password)=)[^&\s]+", re.IGNORECASE
)


def _redact_url_credentials(msg: str) -> str:
    """Redact credentials from urls in a go2rtc log message."""
    msg = _URL_USERINFO.sub("://****@", msg)
    return _URL_CREDENTIAL_QUERY.sub(r"\1****", msg)


class Go2RTCServerStartError(HomeAssistantError):
    """Raised when server does not start."""

    _message = "Go2rtc server didn't start correctly"


class Go2RTCWatchdogError(HomeAssistantError):
    """Raised on watchdog error."""


def _format_list_for_yaml(items: tuple[str, ...]) -> str:
    """Format a list of strings for yaml config."""
    if not items:
        return "[]"
    formatted_items = ",".join(f'"{item}"' for item in items)
    return f"[{formatted_items}]"


def _create_config(
    enable_ui: bool, username: str, password: str, working_dir: str
) -> str:
    """Create the config."""
    app_modules: tuple[str, ...] = _APP_MODULES
    api_paths: tuple[str, ...] = _API_ALLOW_PATHS

    if enable_ui:
        app_modules = _UI_APP_MODULES
        api_paths = _UI_API_ALLOW_PATHS
        # Listen on all interfaces for allowing access from all ips
        listen_config = f":{HA_MANAGED_API_PORT}"
    else:
        # Disable HTTP listening when UI is not enabled
        # as HA does not use it.
        listen_config = ""

    return _GO2RTC_CONFIG_FORMAT.format(
        listen_config=listen_config,
        unix_socket=get_go2rtc_unix_socket_path(working_dir),
        app_modules=_format_list_for_yaml(app_modules),
        api_allow_paths=_format_list_for_yaml(api_paths),
        username=username,
        password=password,
    )


def _remove_config_file(config_file: str) -> None:
    """Remove a config file, which go2rtc also writes stream sources to."""
    with suppress(FileNotFoundError):
        os.remove(config_file)


class Server:
    """Go2rtc server."""

    def __init__(
        self,
        hass: HomeAssistant,
        binary: str,
        session: ClientSession,
        *,
        enable_ui: bool = False,
        username: str,
        password: str,
        working_dir: str,
    ) -> None:
        """Initialize the server."""
        self._hass = hass
        self._binary = binary
        self._session = session
        self._enable_ui = enable_ui
        self._username = username
        self._password = password
        self._working_dir = working_dir
        self._log_buffer: deque[str] = deque(maxlen=_LOG_BUFFER_SIZE)
        self._process: asyncio.subprocess.Process | None = None
        self._startup_complete = asyncio.Event()
        self._watchdog_task: asyncio.Task | None = None
        self._watchdog_tasks: list[asyncio.Task] = []
        self._stopping = False
        # Known before it is written, so stopping always removes it
        self._config_file = os.path.join(working_dir, _CONFIG_FILE_NAME)

    async def start(self) -> None:
        """Start the server."""
        self._stopping = False
        await self._start()
        self._watchdog_task = asyncio.create_task(
            self._watchdog(), name="Go2rtc respawn"
        )

    async def _start(self) -> None:
        """Start the server."""
        _LOGGER.debug("Starting go2rtc server")
        config = _create_config(
            self._enable_ui, self._username, self._password, self._working_dir
        )

        # Not added as a job, which Home Assistant cancels on shutdown, as the
        # cleanup needs to know when the file is written
        write_config_file = self._hass.loop.run_in_executor(
            None, partial(write_utf8_file, self._config_file, config, private=True)
        )
        try:
            await asyncio.shield(write_config_file)

            self._startup_complete.clear()

            self._process = await asyncio.create_subprocess_exec(
                self._binary,
                "-c",
                self._config_file,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                close_fds=False,  # required for posix_spawn on CPython < 3.13
            )

            self._hass.async_create_background_task(
                self._log_output(self._process), "Go2rtc log output"
            )

            try:
                async with asyncio.timeout(_SETUP_TIMEOUT):
                    await self._startup_complete.wait()
            except TimeoutError as err:
                msg = "Go2rtc server didn't start correctly"
                _LOGGER.exception(msg)
                self._log_server_output(logging.WARNING, "Go2rtc server log:")
                raise Go2RTCServerStartError from err

            # Check the server version
            client = Go2RtcRestClient(self._session, HA_MANAGED_URL)
            await client.validate_server_version()
        except (Exception, asyncio.CancelledError) as err:
            if isinstance(err, asyncio.CancelledError):
                # A cancelled start may be the final shutdown, which doesn't
                # wait long enough for a graceful stop
                self._kill()
            # Don't leave the server running, or its config with the API
            # credentials on disk, also when cancelled. A further cancellation
            # of the start doesn't cancel the cleanup, as there may be no later
            # stop to complete it. The cancellation is raised once the cleanup
            # is done.
            cleanup = asyncio.create_task(
                self._clean_up_failed_start(
                    write_config_file,
                    _CANCELLED_START_TERMINATE_TIMEOUT
                    if isinstance(err, asyncio.CancelledError)
                    else _TERMINATE_TIMEOUT,
                )
            )
            cancelled = False
            while not cleanup.done():
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    cancelled = True
            if cleanup.cancelled():
                # The cleanup task itself was cancelled. The working directory
                # is removed once this returns, so a config write in progress
                # must finish first
                self._kill()
                while not write_config_file.done():
                    try:
                        await asyncio.wait([write_config_file])
                    except asyncio.CancelledError:
                        cancelled = True
            if cancelled and not isinstance(err, asyncio.CancelledError):
                raise asyncio.CancelledError from err
            raise

    async def _clean_up_failed_start(
        self, write_config_file: asyncio.Future[None], timeout: float
    ) -> None:
        """Stop the server and remove its config after a failed start."""
        # The config is written even if the start is cancelled, so wait for
        # it before removing it
        await asyncio.wait([write_config_file])
        try:
            await self._stop(timeout)
        except Exception:
            _LOGGER.exception("Could not clean up the go2rtc server")

    async def _log_output(self, process: asyncio.subprocess.Process) -> None:
        """Log the output of the process."""
        assert process.stdout is not None

        async for line in process.stdout:
            msg = _redact_url_credentials(line[:-1].decode().strip())
            self._log_buffer.append(msg)
            loglevel = logging.WARNING
            if len(split_msg := msg.split(" ", 2)) == 3:
                loglevel = _LOG_LEVEL_MAP.get(split_msg[1], loglevel)
            _LOGGER.log(loglevel, msg)
            if not self._startup_complete.is_set() and _SUCCESSFUL_BOOT_MESSAGE in msg:
                self._startup_complete.set()

    def _log_server_output(self, loglevel: int, msg: str) -> None:
        """Log a message with the captured process output, then clear the log buffer."""
        _LOGGER.log(loglevel, "%s\n%s", msg, "\n".join(self._log_buffer))
        self._log_buffer.clear()

    async def _watchdog(self) -> None:
        """Keep respawning go2rtc servers.

        A new go2rtc server is spawned if the process terminates or the API
        stops responding.
        """
        while True:
            try:
                monitor_process_task = asyncio.create_task(self._monitor_process())
                self._watchdog_tasks.append(monitor_process_task)
                monitor_process_task.add_done_callback(self._watchdog_tasks.remove)
                monitor_api_task = asyncio.create_task(self._monitor_api())
                self._watchdog_tasks.append(monitor_api_task)
                monitor_api_task.add_done_callback(self._watchdog_tasks.remove)
                try:
                    await asyncio.gather(monitor_process_task, monitor_api_task)
                except Go2RTCWatchdogError:
                    _LOGGER.debug("Caught Go2RTCWatchdogError")
                    for task in self._watchdog_tasks:
                        if task.done():
                            if not task.cancelled():
                                task.exception()
                            continue
                        task.cancel()
                    # If a stop cancels the watchdog just as a monitor raises,
                    # the cancellation is lost, so check before respawning
                    if self._stopping:
                        return
                    await asyncio.sleep(_RESPAWN_COOLDOWN)
                    try:
                        await self._stop()
                        self._log_server_output(
                            logging.WARNING, "Go2rtc unexpectedly stopped, server log:"
                        )
                        _LOGGER.debug("Spawning new go2rtc server")
                        with suppress(Go2RTCServerStartError):
                            await self._start()
                    except Exception:
                        _LOGGER.exception(
                            "Unexpected error when restarting go2rtc server"
                        )
            except Exception:
                _LOGGER.exception("Unexpected error in go2rtc server watchdog")

    async def _monitor_process(self) -> None:
        """Raise if the go2rtc process terminates."""
        _LOGGER.debug("Monitoring go2rtc server process")
        if self._process:
            await self._process.wait()
        _LOGGER.debug("go2rtc server terminated")
        raise Go2RTCWatchdogError("Process ended")

    async def _monitor_api(self) -> None:
        """Raise if the go2rtc process terminates."""
        client = Go2RtcRestClient(self._session, HA_MANAGED_URL)

        _LOGGER.debug("Monitoring go2rtc API")
        try:
            while True:
                await client.validate_server_version()
                await asyncio.sleep(10)
        except Exception as err:
            _LOGGER.debug("go2rtc API did not reply", exc_info=True)
            raise Go2RTCWatchdogError("API error") from err

    async def _stop_watchdog(self) -> None:
        """Handle watchdog stop request."""
        tasks: list[asyncio.Task] = []
        if watchdog_task := self._watchdog_task:
            self._watchdog_task = None
            tasks.append(watchdog_task)
            watchdog_task.cancel()
        for task in self._watchdog_tasks:
            tasks.append(task)
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def stop(self) -> None:
        """Stop the server and abort the watchdog task."""
        _LOGGER.debug("Server stop requested")
        self._stopping = True
        try:
            await self._stop_watchdog()
        except asyncio.CancelledError:
            # A cancelled stop may not be completed, as when every task is
            # cancelled on a second SIGINT
            self._kill()
            raise
        await self._stop()

    def _kill(self) -> None:
        """Kill the process without waiting for it."""
        if process := self._process:
            with suppress(ProcessLookupError):
                process.kill()

    async def _stop(self, timeout: float | None = None) -> None:
        """Stop the server."""
        if timeout is None:
            timeout = _TERMINATE_TIMEOUT
        # The process is only forgotten once it is gone, so a stop that is
        # cancelled halfway is completed by the next
        if process := self._process:
            _LOGGER.debug("Stopping go2rtc server")
            with suppress(ProcessLookupError):
                process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=timeout)
            except TimeoutError:
                _LOGGER.warning("Go2rtc server didn't terminate gracefully. Killing it")
                with suppress(ProcessLookupError):
                    process.kill()
                # Before Python 3.14.7, waiting also waits for the output pipe to be
                # closed, which is not seen once the log output task is cancelled and
                # its buffer is full
                try:
                    await asyncio.wait_for(process.wait(), timeout=timeout)
                except TimeoutError:
                    _LOGGER.warning("Could not wait for the killed go2rtc server")
            except asyncio.CancelledError:
                # See stop()
                self._kill()
                raise
            else:
                _LOGGER.debug("Go2rtc server has been stopped")
            self._process = None
        # Not added as a job, which Home Assistant cancels on shutdown when it
        # comes from the startup cleanup task
        await self._hass.loop.run_in_executor(
            None, _remove_config_file, self._config_file
        )
