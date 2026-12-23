"""Provides data updates from the Control4 controller for platforms."""

from collections import defaultdict
from json import JSONDecodeError
import logging
from typing import TYPE_CHECKING, Any

from pyControl4.account import C4Account
from pyControl4.director import C4Director
from pyControl4.error_handling import BadToken
from pyControl4.scene import C4AdvancedLighting

from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_TOKEN, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import aiohttp_client

from .const import CONF_CONTROLLER_UNIQUE_ID

if TYPE_CHECKING:
    from . import Control4ConfigEntry

_LOGGER = logging.getLogger(__name__)


async def _update_variables_for_config_entry(
    hass: HomeAssistant, entry: Control4ConfigEntry, variable_names: set[str]
) -> dict[int, dict[str, Any]]:
    """Retrieve data from the Control4 director."""
    director = entry.runtime_data.director
    try:
        data = await director.get_all_item_variable_value(variable_names)
    except JSONDecodeError:
        # A subclass of ValueError: an unreadable response is still a failure.
        raise
    except ValueError:
        # pyControl4 raises ValueError when no item has any of the variables.
        return {}
    result_dict: defaultdict[int, dict[str, Any]] = defaultdict(dict)
    for item in data:
        result_dict[item["id"]][item["varName"]] = item["value"]
    return dict(result_dict)


async def update_variables_for_config_entry(
    hass: HomeAssistant, entry: Control4ConfigEntry, variable_names: set[str]
) -> dict[int, dict[str, Any]]:
    """Try to Retrieve data from the Control4 director for update_coordinator."""
    try:
        return await _update_variables_for_config_entry(hass, entry, variable_names)
    except BadToken:
        _LOGGER.debug("Updating Control4 director token")
        await refresh_tokens(hass, entry)
        return await _update_variables_for_config_entry(hass, entry, variable_names)


async def _get_scenes_for_config_entry(
    hass: HomeAssistant, entry: Control4ConfigEntry, agent_id: int
) -> dict[int, dict[str, Any]]:
    """Retrieve Advanced Lighting scenes from the Control4 director."""
    agent = C4AdvancedLighting(entry.runtime_data.director, agent_id)
    return {scene["scene_id"]: scene for scene in await agent.get_scenes()}


async def get_scenes_for_config_entry(
    hass: HomeAssistant, entry: Control4ConfigEntry, agent_id: int
) -> dict[int, dict[str, Any]]:
    """Try to retrieve scenes from the Control4 director for update_coordinator."""
    try:
        return await _get_scenes_for_config_entry(hass, entry, agent_id)
    except BadToken:
        _LOGGER.debug("Updating Control4 director token")
        await refresh_tokens(hass, entry)
        return await _get_scenes_for_config_entry(hass, entry, agent_id)


async def refresh_tokens(hass: HomeAssistant, entry: Control4ConfigEntry):
    """Store updated authentication and director tokens in runtime_data."""
    config = entry.data
    account_session = aiohttp_client.async_get_clientsession(hass)

    account = C4Account(config[CONF_USERNAME], config[CONF_PASSWORD], account_session)
    await account.get_account_bearer_token()

    controller_unique_id = config[CONF_CONTROLLER_UNIQUE_ID]
    director_token_dict = await account.get_director_bearer_token(controller_unique_id)
    director_session = aiohttp_client.async_get_clientsession(hass, verify_ssl=False)

    director = C4Director(
        config[CONF_HOST], director_token_dict[CONF_TOKEN], director_session
    )

    _LOGGER.debug("Saving new tokens in hass data")
    entry.runtime_data.account = account
    entry.runtime_data.director = director
