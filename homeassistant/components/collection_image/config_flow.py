"""Config flow for Collection Image integration."""

from typing import Any, override

import probatio

from homeassistant.components.image import DOMAIN as IMAGE_DOMAIN
from homeassistant.components.media_player import BrowseError, MediaClass
from homeassistant.components.media_source import URI_SCHEME, async_browse_media
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.helpers.selector import MediaSelector

from .const import CONF_MEDIA, DOMAIN

IMAGE_MEDIA_URI = f"{URI_SCHEME}{IMAGE_DOMAIN}"
CAMERA_MEDIA_URI = f"{URI_SCHEME}camera"

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_MEDIA): MediaSelector(
            {"accept": ["directory", "image/*"], "multiple": True}
        ),
    }
)


async def _async_validate_media(
    hass: HomeAssistant,
    user_input: dict[str, Any],
) -> tuple[str | None, dict[str, str], dict[str, str]]:
    """Validate selected directories and images and return title and form errors."""
    errors: dict[str, str] = {}
    placeholders: dict[str, str] = {}
    found_pictures = False
    found_image_pick = False
    title = "Unnamed collection"

    for user_media in user_input[CONF_MEDIA]:
        # Image and camera entities resolve to a stream, which the entity
        # cannot show.
        media_content_id = user_media["media_content_id"]
        if media_content_id == IMAGE_MEDIA_URI or media_content_id.startswith(
            (f"{IMAGE_MEDIA_URI}/", f"{CAMERA_MEDIA_URI}/")
        ):
            errors[CONF_MEDIA] = "invalid_selection"
            placeholders["error"] = media_content_id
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

        if (
            not found_pictures
            and browse.children
            and any(item.media_class == MediaClass.IMAGE for item in browse.children)
        ):
            found_pictures = True
            if browse.title:
                title = f"{browse.title} collection"

    if not errors and not found_pictures and not found_image_pick:
        errors[CONF_MEDIA] = "selected_media_no_images"

    return (title if not errors else None), errors, placeholders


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
            title, errors, placeholders = await _async_validate_media(
                self.hass,
                user_input,
            )
            if title is not None:
                return self.async_update_reload_and_abort(
                    entry, data_updates=user_input
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA,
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
            title, errors, placeholders = await _async_validate_media(
                self.hass,
                user_input,
            )
            if title is not None:
                return self.async_create_entry(
                    title=title,
                    data=user_input,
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
