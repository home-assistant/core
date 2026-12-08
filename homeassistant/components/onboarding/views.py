"""Onboarding views."""

import asyncio
from http import HTTPStatus
import logging
from typing import TYPE_CHECKING, Any, Protocol, cast

from aiohttp import web
from aiohttp.web_exceptions import HTTPUnauthorized
import probatio

from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.auth.providers.homeassistant import (
    HassAuthProvider,
    InvalidAuth,
    InvalidUsername,
)
from homeassistant.components import person
from homeassistant.components.auth import indieauth
from homeassistant.components.http import (
    KEY_HASS,
    KEY_HASS_REFRESH_TOKEN_ID,
    HomeAssistantView,
)
from homeassistant.components.http.ban import process_wrong_login
from homeassistant.components.http.const import MAX_UNAUTHENTICATED_BODY_SIZE
from homeassistant.components.http.data_validator import RequestDataValidator
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import area_registry as ar, integration_platform
from homeassistant.helpers.system_info import async_get_system_info
from homeassistant.helpers.translation import async_get_translations
from homeassistant.setup import async_setup_component, async_wait_component
from homeassistant.util import json as json_util
from homeassistant.util.file import WriteError

from .const import (
    DEFAULT_AREAS,
    DOMAIN,
    STEP_ANALYTICS,
    STEP_CORE_CONFIG,
    STEP_INTEGRATION,
    STEP_USER,
    STEPS,
)

if TYPE_CHECKING:
    from . import OnboardingData, OnboardingStorage, OnboardingStoreData

_LOGGER = logging.getLogger(__name__)


async def async_setup(
    hass: HomeAssistant, data: OnboardingStoreData, store: OnboardingStorage
) -> None:
    """Set up the onboarding view."""
    await async_process_onboarding_platforms(hass)
    # One lock for all steps: the shared done list is copied into each save
    # snapshot, so interleaved steps must not capture one that later fails
    lock = asyncio.Lock()
    hass.http.register_view(OnboardingStatusView(data, store))
    hass.http.register_view(InstallationTypeOnboardingView(data))
    hass.http.register_view(UserOnboardingView(data, store, lock))
    hass.http.register_view(CoreConfigOnboardingView(data, store, lock))
    hass.http.register_view(IntegrationOnboardingView(data, store, lock))
    hass.http.register_view(AnalyticsOnboardingView(data, store, lock))
    hass.http.register_view(WaitIntegrationOnboardingView(data))


class OnboardingPlatformProtocol(Protocol):
    """Define the format of onboarding platforms."""

    async def async_setup_views(
        self, hass: HomeAssistant, data: OnboardingStoreData
    ) -> None:
        """Set up onboarding views."""


async def async_process_onboarding_platforms(hass: HomeAssistant) -> None:
    """Start processing onboarding platforms."""
    await integration_platform.async_process_integration_platforms(
        hass, DOMAIN, _register_onboarding_platform, wait_for_platforms=False
    )


async def _register_onboarding_platform(
    hass: HomeAssistant, integration_domain: str, platform: OnboardingPlatformProtocol
) -> None:
    """Register a onboarding platform."""
    if not hasattr(platform, "async_setup_views"):
        _LOGGER.debug(
            "'%s.onboarding' is not a valid onboarding platform",
            integration_domain,
        )
        return
    await platform.async_setup_views(hass, hass.data[DOMAIN].steps)


class BaseOnboardingView(HomeAssistantView):
    """Base class for onboarding views."""

    def __init__(self, data: OnboardingStoreData) -> None:
        """Initialize the onboarding view."""
        self._data = data


class NoAuthBaseOnboardingView(BaseOnboardingView):
    """Base class for unauthenticated onboarding views."""

    requires_auth = False


class OnboardingStatusView(NoAuthBaseOnboardingView):
    """Return the onboarding status."""

    url = "/api/onboarding"
    name = "api:onboarding"

    def __init__(self, data: OnboardingStoreData, store: OnboardingStorage) -> None:
        """Initialize the onboarding view."""
        super().__init__(data)
        self._store = store

    async def get(self, request: web.Request) -> web.Response:
        """Return the onboarding status."""
        return self.json(
            [{"step": key, "done": key in self._data["done"]} for key in STEPS]
        )


class InstallationTypeOnboardingView(NoAuthBaseOnboardingView):
    """Return the installation type during onboarding."""

    url = "/api/onboarding/installation_type"
    name = "api:onboarding:installation_type"

    async def get(self, request: web.Request) -> web.Response:
        """Return the onboarding status."""
        if self._data["done"]:
            raise HTTPUnauthorized

        hass = request.app[KEY_HASS]
        # Wait for hassio so Supervisor installations are detected correctly.
        # Shield a hass-owned task so disconnects cannot cancel its setup future.
        await asyncio.shield(
            hass.async_create_task(
                async_wait_component(hass, "hassio"), "onboarding wait hassio"
            )
        )

        # Onboarding may have completed while waiting
        if self._data["done"]:
            raise HTTPUnauthorized

        info = await async_get_system_info(hass)
        return self.json({"installation_type": info["installation_type"]})


class _BaseOnboardingStepView(BaseOnboardingView):
    """Base class for an onboarding step."""

    step: str

    def __init__(
        self, data: OnboardingStoreData, store: OnboardingStorage, lock: asyncio.Lock
    ) -> None:
        """Initialize the onboarding view."""
        super().__init__(data)
        self._store = store
        self._lock = lock

    @callback
    def _async_is_done(self) -> bool:
        """Return if this step is done."""
        return self.step in self._data["done"]

    async def _async_mark_done(self, hass: HomeAssistant) -> None:
        """Mark step as done."""
        self._data["done"].append(self.step)
        try:
            # Save a copy: the store retries failed writes with the object
            # it was given, and the rollback below mutates this one
            await self._store.async_save(
                {**self._data, "done": list(self._data["done"])}
            )
        except json_util.SerializationError, WriteError:
            # Roll back so a retry is not rejected once storage recovers
            self._data["done"].remove(self.step)
            raise

        if set(self._data["done"]) == set(STEPS):
            data: OnboardingData = hass.data[DOMAIN]
            data.onboarded = True
            for listener in data.listeners:
                listener()


class UserOnboardingView(_BaseOnboardingStepView):
    """View to handle create user onboarding step."""

    url = "/api/onboarding/users"
    name = "api:onboarding:users"
    requires_auth = False
    max_body_size = MAX_UNAUTHENTICATED_BODY_SIZE
    step = STEP_USER

    @RequestDataValidator(
        probatio.Schema(
            {
                probatio.Required("name"): str,
                probatio.Required("username"): str,
                probatio.Required("password"): str,
                probatio.Required("client_id"): str,
                probatio.Required("language"): str,
            }
        )
    )
    async def post(self, request: web.Request, data: dict[str, str]) -> web.Response:
        """Handle user creation, area creation."""
        hass = request.app[KEY_HASS]

        async with self._lock:
            if self._async_is_done():
                return self.json_message("User step already done", HTTPStatus.FORBIDDEN)

            provider = _async_get_hass_provider(hass)
            await provider.async_initialize()

            credentials = await provider.async_get_or_create_credentials(
                {"username": data["username"]}
            )
            user = await hass.auth.async_get_user_by_credentials(credentials)

            if user is None:
                # Add the auth before creating the user, as it validates the
                # username, to avoid leaving an orphaned user behind on failure.
                try:
                    await provider.async_add_auth(data["username"], data["password"])
                except InvalidUsername as err:
                    if err.translation_key != "username_already_exists":
                        return self.json_message(
                            str(err), HTTPStatus.BAD_REQUEST, err.translation_key
                        )
                    # An earlier attempt registered the username but failed
                    # before linking it to a user; validated below like a resume
                    resuming = True
                else:
                    resuming = False
            else:
                # An earlier attempt created the account but failed before the
                # step was saved. Resume with the existing user.
                resuming = True

            if resuming:
                # This endpoint is unauthenticated, so the password is the
                # only thing keeping a retry from handing out the account
                try:
                    await provider.async_validate_login(
                        data["username"], data["password"]
                    )
                except InvalidAuth:
                    await process_wrong_login(request)
                    return self.json_message(
                        "Invalid username or password", HTTPStatus.FORBIDDEN
                    )
                # The first attempt may have failed inside the provider's own
                # save, leaving the auth entry in memory only
                if TYPE_CHECKING:
                    assert provider.data is not None
                await provider.data.async_save()

            if user is None:
                user = await hass.auth.async_create_user(
                    data["name"], group_ids=[GROUP_ID_ADMIN]
                )
                await hass.auth.async_link_user(user, credentials)
                if await async_wait_component(hass, "person"):
                    await person.async_create_person(
                        hass, data["name"], user_id=user.id
                    )

            # Create default areas using the users supplied language.
            translations = await async_get_translations(
                hass, data["language"], "area", {DOMAIN}
            )

            area_registry = ar.async_get(hass)

            for area in DEFAULT_AREAS:
                name = translations[f"component.onboarding.area.{area.key}"]
                # Guard because area might have been created by an automatically
                # set up integration.
                if not area_registry.async_get_area_by_name(name):
                    area_registry.async_create(name, icon=area.icon)

            await self._async_mark_done(hass)

            # Return authorization code for fetching tokens and connect
            # during onboarding.
            from homeassistant.components.auth import create_auth_code  # noqa: PLC0415

            auth_code = create_auth_code(hass, data["client_id"], credentials)
            return self.json({"auth_code": auth_code})


class CoreConfigOnboardingView(_BaseOnboardingStepView):
    """View to finish core config onboarding step."""

    url = "/api/onboarding/core_config"
    name = "api:onboarding:core_config"
    step = STEP_CORE_CONFIG

    async def post(self, request: web.Request) -> web.Response:
        """Handle finishing core config step."""
        hass = request.app[KEY_HASS]

        async with self._lock:
            if self._async_is_done():
                return self.json_message(
                    "Core config step already done", HTTPStatus.FORBIDDEN
                )

            await self._async_mark_done(hass)

            # Integrations to set up when finishing onboarding
            onboard_integrations = [
                "google_translate",
                "met",
                "radio_browser",
                "shopping_list",
            ]

            for domain in onboard_integrations:
                # Create tasks so onboarding isn't affected
                # by errors in these integrations.
                hass.async_create_task(
                    hass.config_entries.flow.async_init(
                        domain, context={"source": "onboarding"}
                    ),
                    f"onboarding_setup_{domain}",
                )

            if "analytics" not in hass.config.components:
                # If by some chance that analytics has not finished
                # setting up, wait for it here so its ready for the
                # next step.
                await async_setup_component(hass, "analytics", {})

            return self.json({})


class IntegrationOnboardingView(_BaseOnboardingStepView):
    """View to finish integration onboarding step."""

    url = "/api/onboarding/integration"
    name = "api:onboarding:integration"
    step = STEP_INTEGRATION

    @RequestDataValidator(
        probatio.Schema(
            {
                probatio.Required("client_id"): str,
                probatio.Required("redirect_uri"): str,
            }
        )
    )
    async def post(self, request: web.Request, data: dict[str, Any]) -> web.Response:
        """Handle token creation."""
        hass = request.app[KEY_HASS]
        if not (refresh_token_id := request.get(KEY_HASS_REFRESH_TOKEN_ID)):
            return self.json_message(
                "Refresh token not available", HTTPStatus.FORBIDDEN
            )

        async with self._lock:
            if self._async_is_done():
                return self.json_message(
                    "Integration step already done", HTTPStatus.FORBIDDEN
                )

            await self._async_mark_done(hass)

            # Validate client ID and redirect uri
            if not await indieauth.verify_redirect_uri(
                request.app[KEY_HASS],
                data["client_id"],
                data["redirect_uri"],
                request_scheme=request.scheme,
                request_netloc=request.host,
            ):
                return self.json_message(
                    "invalid client id or redirect uri", HTTPStatus.BAD_REQUEST
                )

            refresh_token = hass.auth.async_get_refresh_token(refresh_token_id)
            if refresh_token is None or refresh_token.credential is None:
                return self.json_message(
                    "Credentials for user not available", HTTPStatus.FORBIDDEN
                )

            # Return authorization code so we can redirect user and log them in
            from homeassistant.components.auth import create_auth_code  # noqa: PLC0415

            auth_code = create_auth_code(
                hass, data["client_id"], refresh_token.credential
            )
            return self.json({"auth_code": auth_code})


class WaitIntegrationOnboardingView(NoAuthBaseOnboardingView):
    """View to wait for an integration."""

    url = "/api/onboarding/integration/wait"
    name = "api:onboarding:integration:wait"
    max_body_size = MAX_UNAUTHENTICATED_BODY_SIZE

    @RequestDataValidator(
        probatio.Schema(
            {
                probatio.Required("domain"): str,
            }
        )
    )
    async def post(self, request: web.Request, data: dict[str, Any]) -> web.Response:
        """Handle wait for integration command."""
        hass = request.app[KEY_HASS]
        domain = data["domain"]
        return self.json(
            {
                "integration_loaded": await async_wait_component(hass, domain),
            }
        )


class AnalyticsOnboardingView(_BaseOnboardingStepView):
    """View to finish analytics onboarding step."""

    url = "/api/onboarding/analytics"
    name = "api:onboarding:analytics"
    step = STEP_ANALYTICS

    async def post(self, request: web.Request) -> web.Response:
        """Handle finishing analytics step."""
        hass = request.app[KEY_HASS]

        async with self._lock:
            if self._async_is_done():
                return self.json_message(
                    "Analytics config step already done", HTTPStatus.FORBIDDEN
                )

            await self._async_mark_done(hass)

            return self.json({})


@callback
def _async_get_hass_provider(hass: HomeAssistant) -> HassAuthProvider:
    """Get the Home Assistant auth provider."""
    for prv in hass.auth.auth_providers:
        if prv.type == "homeassistant":
            return cast(HassAuthProvider, prv)

    raise RuntimeError("No Home Assistant provider found")
