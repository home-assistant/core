"""Config flow for Collection Image integration."""

from typing import Any, override

import probatio

from homeassistant.components.image import DOMAIN as IMAGE_DOMAIN
from homeassistant.components.media_player import BrowseError, MediaClass
from homeassistant.components.media_source import URI_SCHEME, async_browse_media
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import MediaSelector, TextSelector

from .const import CONF_MEDIA, DOMAIN

IMAGE_MEDIA_URI = f"{URI_SCHEME}{IMAGE_DOMAIN}"

MEDIA_SELECTOR = MediaSelector({"accept": ["directory", "image/*"], "multiple": True})

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_NAME): TextSelector(),
        probatio.Required(CONF_MEDIA): MEDIA_SELECTOR,
    }
)

STEP_RECONFIGURE_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_MEDIA): MEDIA_SELECTOR,
    }
)


async def _async_validate_media(
    hass: HomeAssistant,
    user_input: dict[str, Any],
    own_media_id: str | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    """Validate selected directories and images and return form errors."""
    errors: dict[str, str] = {}
    placeholders: dict[str, str] = {}
    found_pictures = False
    found_image_pick = False

    for user_media in user_input[CONF_MEDIA]:
        media_id = user_media["media_content_id"]
        # A collection must not include itself, directly or through another
        # collection.
        if media_id in (IMAGE_MEDIA_URI, own_media_id) or media_id.startswith(
            f"{URI_SCHEME}{DOMAIN}/"
        ):
            errors[CONF_MEDIA] = "invalid_selection"
            placeholders["error"] = media_id
            break

        # Media sources cannot browse a single image.
        if user_media.get("media_content_type", "").startswith("image/"):
            found_image_pick = True
            continue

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

    if not errors and not found_pictures and not found_image_pick:
        errors[CONF_MEDIA] = "selected_media_no_images"

    return errors, placeholders


class CollectionImageConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Collection Image."""

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration."""
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}
        entry = self._get_reconfigure_entry()
        if user_input is not None:
            own_entity_id = er.async_get(self.hass).async_get_entity_id(
                IMAGE_DOMAIN, DOMAIN, entry.entry_id
            )
            errors, placeholders = await _async_validate_media(
                self.hass,
                user_input,
                f"{IMAGE_MEDIA_URI}/{own_entity_id}" if own_entity_id else None,
            )
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates=user_input
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                STEP_RECONFIGURE_DATA_SCHEMA,
                user_input
                or {CONF_MEDIA: probatio.EnsureList()(entry.data[CONF_MEDIA])},
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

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
                    data={CONF_MEDIA: user_input[CONF_MEDIA]},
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
