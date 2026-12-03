"""Config flow for Collection Image integration."""

from typing import Any, override

import probatio

from homeassistant.components.image import DOMAIN as IMAGE_DOMAIN
from homeassistant.components.media_player import BrowseError, MediaClass
from homeassistant.components.media_source import URI_SCHEME, async_browse_media
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import MediaSelector, TextSelector

from .const import CONF_MEDIA, DOMAIN

IMAGE_MEDIA_URI = f"{URI_SCHEME}{IMAGE_DOMAIN}"

MEDIA_SELECTOR = MediaSelector({"accept": ["directory"], "multiple": True})

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_NAME): TextSelector(),
        probatio.Required(CONF_MEDIA): MEDIA_SELECTOR,
    }
)

OPTIONS_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_MEDIA): MEDIA_SELECTOR,
    }
)


async def _async_validate_media(
    hass: HomeAssistant,
    user_input: dict[str, Any],
) -> tuple[dict[str, str], dict[str, str]]:
    """Validate selected directories and return form errors."""
    errors: dict[str, str] = {}
    placeholders: dict[str, str] = {}
    found_pictures = False

    for user_media in user_input[CONF_MEDIA]:
        media_id = user_media["media_content_id"]
        # A collection must not include itself through another collection.
        if media_id == IMAGE_MEDIA_URI or media_id.startswith(f"{URI_SCHEME}{DOMAIN}/"):
            errors[CONF_MEDIA] = "invalid_selection"
            placeholders["error"] = media_id
            break

        try:
            browse = await async_browse_media(
                hass,
                user_media["media_content_id"],
            )
        except BrowseError as err:
            errors[CONF_MEDIA] = "failed_browse"
            placeholders["error"] = str(err)
            break

        if browse.children and any(
            item.media_class == MediaClass.IMAGE for item in browse.children
        ):
            found_pictures = True

    if not errors and not found_pictures:
        errors[CONF_MEDIA] = "selected_media_no_images"

    return errors, placeholders


class CollectionImageConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Collection Image."""

    VERSION = 2

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: ConfigEntry) -> CollectionImageOptionsFlow:
        """Return the options flow."""
        return CollectionImageOptionsFlow()

    @override
    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Handle initial setup."""
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}

        if user_input is not None:
            errors, placeholders = await _async_validate_media(
                self.hass,
                user_input,
            )
            if not errors:
                return self.async_create_entry(
                    title=user_input[CONF_NAME],
                    data={},
                    options={CONF_MEDIA: user_input[CONF_MEDIA]},
                )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA,
                user_input,
            ),
            errors=errors,
            description_placeholders=placeholders,
        )


class CollectionImageOptionsFlow(OptionsFlowWithReload):
    """Handle Collection Image options."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Update the media selection."""
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}
        if user_input is not None:
            errors, placeholders = await _async_validate_media(
                self.hass,
                user_input,
            )
            if not errors:
                return self.async_create_entry(
                    title="", data={**self.config_entry.options, **user_input}
                )

        suggested_values = user_input or self.config_entry.options
        if CONF_MEDIA not in suggested_values:
            suggested_values = {
                CONF_MEDIA: probatio.EnsureList()(self.config_entry.data[CONF_MEDIA])
            }

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA, suggested_values
            ),
            errors=errors,
            description_placeholders=placeholders,
        )
