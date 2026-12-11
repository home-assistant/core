"""Config flow for GitHub integration."""

import asyncio
from collections.abc import Mapping
import logging
from typing import Any, override

from aiogithubapi import GitHubAPI, GitHubException
import probatio

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigFlowResult,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_entry_oauth2_flow
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig

from .const import (
    CONF_REPOSITORY,
    DEFAULT_REPOSITORIES,
    DOMAIN,
    LOGGER,
    SUBENTRY_TYPE_REPOSITORY,
)
from .coordinator import GithubConfigEntry


async def get_repositories(hass: HomeAssistant, access_token: str) -> list[str]:
    """Return a list of repositories that the user owns or has starred."""
    client = GitHubAPI(token=access_token, session=async_get_clientsession(hass))
    repositories: set[str] = set()

    async def _get_starred_repositories() -> None:
        response = await client.user.starred(params={"per_page": 100})
        if not response.is_last_page:
            results = await asyncio.gather(
                *(
                    client.user.starred(
                        params={"per_page": 100, "page": page_number},
                    )
                    for page_number in range(
                        response.next_page_number, response.last_page_number + 1
                    )
                )
            )
            for result in results:
                response.data.extend(result.data)

        repositories.update(repo.full_name for repo in response.data)

    async def _get_personal_repositories() -> None:
        response = await client.user.repos(params={"per_page": 100})
        if not response.is_last_page:
            results = await asyncio.gather(
                *(
                    client.user.repos(
                        params={"per_page": 100, "page": page_number},
                    )
                    for page_number in range(
                        response.next_page_number, response.last_page_number + 1
                    )
                )
            )
            for result in results:
                response.data.extend(result.data)

        repositories.update(repo.full_name for repo in response.data)

    try:
        await asyncio.gather(
            *(
                _get_starred_repositories(),
                _get_personal_repositories(),
            )
        )

    except GitHubException:
        repositories.update(DEFAULT_REPOSITORIES)

    if len(repositories) == 0:
        repositories.update(DEFAULT_REPOSITORIES)

    current_repositories = {
        subentry.data[CONF_REPOSITORY]
        for entry in hass.config_entries.async_entries(DOMAIN)
        for subentry in entry.subentries.values()
        if subentry.subentry_type == SUBENTRY_TYPE_REPOSITORY
    }
    repositories = repositories - current_repositories

    return sorted(repositories, key=str.casefold)


class GitHubConfigFlow(
    config_entry_oauth2_flow.AbstractOAuth2DeviceFlowHandler, domain=DOMAIN
):
    """Handle a config flow for GitHub."""

    DOMAIN = DOMAIN
    VERSION = 2

    @property
    @override
    def logger(self) -> logging.Logger:
        """Return logger."""
        return LOGGER

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, config_entry: GithubConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return subentries supported by this handler."""
        return {SUBENTRY_TYPE_REPOSITORY: RepositoryFlowHandler}

    @override
    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        if self._async_current_entries():
            return self.async_abort(reason="already_configured")

        return await super().async_step_user(user_input)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauthentication when the token is no longer valid."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm reauthentication."""
        if user_input is None:
            # The entry has no title to name in the dialog
            return self.async_show_form(
                step_id="reauth_confirm", description_placeholders={"name": "GitHub"}
            )

        return await self.async_step_pick_implementation(
            {"implementation": self._get_reauth_entry().data["auth_implementation"]}
        )

    @override
    async def async_oauth_create_entry(self, data: dict) -> ConfigFlowResult:
        """Create the entry, or update it during reauthentication."""
        if self.source == SOURCE_REAUTH:
            entry = self._get_reauth_entry()
            # A loaded entry has an update listener that reloads it
            if entry.update_listeners:
                return self.async_update_and_abort(entry, data_updates=data)
            return self.async_update_reload_and_abort(entry, data_updates=data)

        return self.async_create_entry(title="", data=data)


class RepositoryFlowHandler(ConfigSubentryFlow):
    """Handle repository subentry flow."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Handle repository subentry flow."""
        if not user_input:
            repositories = await get_repositories(
                self.hass, self._get_entry().data["token"]["access_token"]
            )

            return self.async_show_form(
                step_id="user",
                data_schema=probatio.Schema(
                    {
                        probatio.Required(CONF_REPOSITORY): SelectSelector(
                            SelectSelectorConfig(sort=True, options=repositories)
                        ),
                    }
                ),
            )
        repository = user_input[CONF_REPOSITORY]

        return self.async_create_entry(
            title=repository, data=user_input, unique_id=repository
        )
