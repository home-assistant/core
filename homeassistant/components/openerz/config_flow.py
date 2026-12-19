"""Config flow for the Open ERZ integration."""

from collections.abc import Mapping
import logging
from typing import Any, override

from openerz_api_async import OpenERZClient, OpenERZError
import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_NAME
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    CONF_WASTE_TYPE,
    CONF_ZIP,
    DEFAULT_WASTE_TYPE,
    DOMAIN,
    WASTE_TYPE_NAMES,
    ZIP_CODES,
)
from .coordinator import async_get_next_pickup

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_ZIP): SelectSelector(
            SelectSelectorConfig(
                options=[str(zip_code) for zip_code in ZIP_CODES],
                mode=SelectSelectorMode.DROPDOWN,
            )
        ),
        probatio.Required(CONF_WASTE_TYPE, default=DEFAULT_WASTE_TYPE): SelectSelector(
            SelectSelectorConfig(
                options=list(WASTE_TYPE_NAMES),
                mode=SelectSelectorMode.DROPDOWN,
                translation_key=CONF_WASTE_TYPE,
            )
        ),
    }
)


def _default_title(zip_code: int, waste_type: str) -> str:
    """Return the default entry title, e.g. 'Paper 8001'."""
    name = WASTE_TYPE_NAMES.get(waste_type, waste_type.replace("_", " ").capitalize())
    return f"{name} {zip_code}"


class OpenERZConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Open ERZ."""

    VERSION = 1

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            zip_code = int(user_input[CONF_ZIP])
            waste_type = user_input[CONF_WASTE_TYPE]
            await self.async_set_unique_id(f"{zip_code}_{waste_type}")
            self._abort_if_unique_id_configured()
            client = OpenERZClient(async_get_clientsession(self.hass))
            try:
                # No pickup (None) is accepted: the next year's calendar is
                # published only toward the end of the year
                await async_get_next_pickup(client, zip_code, waste_type)
            except OpenERZError:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                return self.async_create_entry(
                    title=_default_title(zip_code, waste_type),
                    data={CONF_ZIP: zip_code, CONF_WASTE_TYPE: waste_type},
                )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, user_input
            ),
            errors=errors,
        )

    async def async_step_import(
        self, import_config: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle import from configuration.yaml."""
        zip_code = import_config[CONF_ZIP]
        waste_type = import_config[CONF_WASTE_TYPE]
        unique_id = f"{zip_code}_{waste_type}"
        # YAML allowed several sensors with the same postcode and waste type
        # under different names; give each named sensor its own entry
        if name := import_config.get(CONF_NAME):
            unique_id = f"{unique_id}_{name}"
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured()
        # The YAML sensor did not validate its configuration, so neither does
        # the import: any postcode and waste type is imported as before.
        return self.async_create_entry(
            title=name or _default_title(zip_code, waste_type),
            data={CONF_ZIP: zip_code, CONF_WASTE_TYPE: waste_type},
        )
