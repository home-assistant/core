"""Fixtures for cloud tests."""

from collections.abc import AsyncGenerator, Callable, Coroutine, Generator
from pathlib import Path
from typing import Any
from unittest.mock import DEFAULT, AsyncMock, MagicMock, PropertyMock, patch

from hass_nabucasa import (
    AutoLoginController,
    Cloud,
    CloudEventBus,
    LoginEvent,
    LogoutEvent,
    payments_api,
)
from hass_nabucasa.alexa_api import AlexaApi
from hass_nabucasa.auth import AlreadyLoggedIn, CognitoAuth
from hass_nabucasa.cloudhooks import Cloudhooks
from hass_nabucasa.const import DEFAULT_SERVERS, DEFAULT_VALUES, STATE_CONNECTED
from hass_nabucasa.files import Files
from hass_nabucasa.google_report_state import GoogleReportState
from hass_nabucasa.ice_servers import IceServers
from hass_nabucasa.iot import CloudIoT
from hass_nabucasa.remote import RemoteUI
from hass_nabucasa.stt_v2 import SpeechToTextV2
from hass_nabucasa.voice import Voice
import jwt
import pytest

from homeassistant.components.cloud.client import CloudClient
from homeassistant.components.cloud.const import DATA_CLOUD
from homeassistant.components.cloud.prefs import (
    PREF_ALEXA_DEFAULT_EXPOSE,
    PREF_GOOGLE_DEFAULT_EXPOSE,
    CloudPreferences,
)
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util.dt import utcnow

from . import mock_cloud, mock_cloud_prefs

ID_TOKEN_SIGNING_KEY = "cloud-test-id-token-signing-key-0"


@pytest.fixture(autouse=True)
async def load_homeassistant(hass: HomeAssistant) -> None:
    """Load the homeassistant integration.

    This is needed for the cloud integration to work.
    """
    assert await async_setup_component(hass, "homeassistant", {})


@pytest.fixture(name="cloud")
async def cloud_fixture() -> AsyncGenerator[MagicMock]:
    """Mock the cloud object.

    See the real hass_nabucasa.Cloud class for how to configure the mock.
    """
    with patch(
        "homeassistant.components.cloud.Cloud", autospec=True
    ) as mock_cloud_class:
        mock_cloud = mock_cloud_class.return_value

        # Attributes set in the constructor without parameters.
        # We spec the mocks with the real classes
        # and set constructor attributes or mock properties as needed.
        mock_cloud.google_report_state = MagicMock(
            spec=GoogleReportState,
            request_sync=AsyncMock(),
        )
        mock_cloud.cloudhooks = MagicMock(spec=Cloudhooks)
        mock_cloud.remote = MagicMock(
            spec=RemoteUI,
            certificate=None,
            certificate_status=None,
            instance_domain=None,
            is_connected=False,
            latency_by_location={},
        )
        mock_cloud.auth = MagicMock(spec=CognitoAuth)
        mock_cloud.events = CloudEventBus()
        mock_cloud.iot = MagicMock(
            spec=CloudIoT, last_disconnect_reason=None, state=STATE_CONNECTED, tries=0
        )
        mock_cloud.stt_v2 = MagicMock(
            spec=SpeechToTextV2,
            resolve_language=SpeechToTextV2.resolve_language,
        )
        mock_cloud.alexa_api = MagicMock(
            spec=AlexaApi,
            access_token=AsyncMock(
                return_value={
                    "access_token": "mock-token",
                    "event_endpoint": "http://example.com/alexa_endpoint",
                    "expires_in": 30,
                }
            ),
        )
        mock_cloud.voice = MagicMock(spec=Voice)
        mock_cloud.files = MagicMock(spec=Files)
        mock_cloud.started = None
        mock_cloud.payments = MagicMock(
            spec=payments_api.PaymentsApi,
            subscription_info=AsyncMock(return_value={"provider": None}),
            migrate_paypal_agreement=AsyncMock(),
        )
        mock_cloud.ice_servers = MagicMock(
            spec=IceServers,
            async_register_ice_servers_listener=AsyncMock(
                return_value=lambda: "mock-unregister"
            ),
        )
        mock_cloud.llm = MagicMock(async_ensure_token=AsyncMock())

        def mock_register_and_auto_login(
            email: str,
            password: str,
            *,
            client_metadata: dict[str, str] | None = None,
        ) -> AutoLoginController:
            """Mock registering, handing back a freshly started controller.

            A distinct controller per call, like the real Cloud, so a test can tell a
            replaced registration from one that was left in place.
            """
            if mock_cloud.is_logged_in:
                raise AlreadyLoggedIn(
                    "Cannot register and auto-login while already logged in."
                )
            return AutoLoginController(
                email=email.lower(),
                cancel=MagicMock(),
                attempt_now=MagicMock(),
                resend=AsyncMock(),
            )

        mock_cloud.register_and_auto_login.side_effect = mock_register_and_auto_login

        def set_up_mock_cloud(
            cloud_client: CloudClient, mode: str, **kwargs: Any
        ) -> DEFAULT:
            """Set up mock cloud with a mock constructor."""

            # Attributes set in the constructor with parameters.
            cloud_client.cloud = mock_cloud
            mock_cloud.client = cloud_client
            default_values = DEFAULT_VALUES[mode]
            servers = {
                f"{name}_server": server
                for name, server in DEFAULT_SERVERS[mode].items()
            }
            mock_cloud.configure_mock(**default_values, **servers)
            mock_cloud.configure_mock(**kwargs)
            mock_cloud.mode = mode

            # Properties that we mock as attributes from the constructor.
            mock_cloud.websession = cloud_client.websession

            return DEFAULT

        mock_cloud_class.side_effect = set_up_mock_cloud

        # Attributes that we mock with default values.

        mock_cloud.id_token = None
        mock_cloud.access_token = None
        mock_cloud.refresh_token = None

        # Properties that we keep as properties.

        def mock_is_logged_in() -> bool:
            """Mock is logged in."""
            return mock_cloud.id_token is not None

        is_logged_in = PropertyMock(side_effect=mock_is_logged_in)
        type(mock_cloud).is_logged_in = is_logged_in

        def mock_claims() -> dict[str, Any]:
            """Mock claims."""
            return Cloud._decode_claims(mock_cloud.id_token)

        claims = PropertyMock(side_effect=mock_claims)
        type(mock_cloud).claims = claims

        def mock_is_connected() -> bool:
            """Return True if we are connected."""
            return mock_cloud.iot.state == STATE_CONNECTED

        is_connected = PropertyMock(side_effect=mock_is_connected)
        type(mock_cloud).is_connected = is_connected
        type(mock_cloud.iot).connected = is_connected

        def mock_username() -> bool:
            """Return the subscription username."""
            return "abcdefghjkl"

        username = PropertyMock(side_effect=mock_username)
        type(mock_cloud).username = username

        # Properties that we mock as attributes.
        mock_cloud.expiration_date = utcnow()
        mock_cloud.subscription_expired = False

        # Methods that we mock with a custom side effect.

        async def mock_login(
            email: str,
            password: str,
            *,
            check_connection: bool = False,
            auto: bool = False,
        ) -> None:
            """Mock login.

            When called, it should call the on_start callback.
            """
            mock_cloud.id_token = jwt.encode(
                {
                    "email": "hello@home-assistant.io",
                    "custom:sub-exp": "2018-01-03",
                    "cognito:username": "abcdefghjkl",
                },
                ID_TOKEN_SIGNING_KEY,
            )
            mock_cloud.access_token = "test_access_token"
            mock_cloud.refresh_token = "test_refresh_token"
            on_start_callback = mock_cloud.register_on_start.call_args[0][0]
            await on_start_callback()
            await mock_cloud.events.publish(LoginEvent(auto=auto))

        mock_cloud.login.side_effect = mock_login

        async def mock_login_verify_totp(
            email: str,
            code: str,
            mfa_tokens: dict[str, Any],
            *,
            check_connection: bool = False,
        ) -> None:
            """Mock verifying a TOTP code, which logs in like a password does."""
            await mock_login(email, "mock-password", check_connection=check_connection)

        mock_cloud.login_verify_totp.side_effect = mock_login_verify_totp

        async def mock_logout() -> None:
            """Mock logout."""
            # The real Cloud publishes LOGOUT before clearing state.
            await mock_cloud.events.publish(LogoutEvent())
            mock_cloud.id_token = None
            mock_cloud.access_token = None
            mock_cloud.refresh_token = None
            await mock_cloud.stop()
            await mock_cloud.client.logout_cleanups()

        mock_cloud.logout.side_effect = mock_logout

        yield mock_cloud


@pytest.fixture(name="set_cloud_prefs")
def set_cloud_prefs_fixture(
    cloud: MagicMock,
) -> Callable[[dict[str, Any]], Coroutine[Any, Any, None]]:
    """Fixture for cloud component."""

    async def set_cloud_prefs(prefs_settings: dict[str, Any]) -> None:
        """Set cloud prefs."""
        prefs_to_set = cloud.client.prefs.as_dict()
        prefs_to_set.pop(PREF_ALEXA_DEFAULT_EXPOSE)
        prefs_to_set.pop(PREF_GOOGLE_DEFAULT_EXPOSE)
        prefs_to_set.update(prefs_settings)
        await cloud.client.prefs.async_update(**prefs_to_set)

    return set_cloud_prefs


@pytest.fixture(autouse=True)
def mock_tts_cache_dir_autouse(mock_tts_cache_dir: Path) -> None:
    """Mock the TTS cache dir with empty dir."""


@pytest.fixture(autouse=True)
def tts_mutagen_mock_fixture_autouse(tts_mutagen_mock: MagicMock) -> None:
    """Mock writing tags."""


@pytest.fixture(autouse=True)
def mock_user_data() -> Generator[MagicMock]:
    """Mock os module."""
    with patch("hass_nabucasa.Cloud._write_user_info") as writer:
        yield writer


@pytest.fixture
async def mock_cloud_fixture(hass: HomeAssistant) -> CloudPreferences:
    """Fixture for cloud component."""
    await mock_cloud(hass)
    return mock_cloud_prefs(hass, {})


@pytest.fixture
async def cloud_prefs(hass: HomeAssistant) -> CloudPreferences:
    """Fixture for cloud preferences."""
    cloud_prefs = CloudPreferences(hass)
    await cloud_prefs.async_initialize()
    return cloud_prefs


@pytest.fixture
async def mock_cloud_setup(hass: HomeAssistant) -> None:
    """Set up the cloud."""
    await mock_cloud(hass)
    await hass.async_block_till_done()


@pytest.fixture
def mock_cloud_login(hass: HomeAssistant, mock_cloud_setup: None) -> Generator[None]:
    """Mock cloud is logged in."""
    hass.data[DATA_CLOUD].id_token = jwt.encode(
        {
            "email": "hello@home-assistant.io",
            "custom:sub-exp": "2300-01-03",
            "cognito:username": "abcdefghjkl",
        },
        ID_TOKEN_SIGNING_KEY,
    )
    with patch.object(hass.data[DATA_CLOUD].auth, "async_check_token"):
        yield


@pytest.fixture(name="mock_auth")
def mock_auth_fixture() -> Generator[None]:
    """Mock check token."""
    with (
        patch("hass_nabucasa.auth.CognitoAuth.async_check_token"),
        patch("hass_nabucasa.auth.CognitoAuth.async_renew_access_token"),
    ):
        yield


@pytest.fixture
def mock_expired_cloud_login(hass: HomeAssistant, mock_cloud_setup: None) -> None:
    """Mock cloud is logged in."""
    hass.data[DATA_CLOUD].id_token = jwt.encode(
        {
            "email": "hello@home-assistant.io",
            "custom:sub-exp": "2018-01-01",
            "cognito:username": "abcdefghjkl",
        },
        ID_TOKEN_SIGNING_KEY,
    )
