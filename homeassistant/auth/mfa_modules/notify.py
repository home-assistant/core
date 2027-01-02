"""HMAC-based One-time Password auth module.

Sending HOTP through notify service
"""

import asyncio
import logging
from typing import Any, cast, override

import attr
import probatio

from homeassistant.const import CONF_EXCLUDE, CONF_INCLUDE, STATE_UNAVAILABLE
from homeassistant.core import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    HomeAssistant,
    callback,
    split_entity_id,
)
from homeassistant.data_entry_flow import FlowResult
from homeassistant.exceptions import HomeAssistantError, ServiceNotFound
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.selector import EntitySelector, EntitySelectorConfig
from homeassistant.helpers.storage import Store

from . import (
    MULTI_FACTOR_AUTH_MODULE_SCHEMA,
    MULTI_FACTOR_AUTH_MODULES,
    MultiFactorAuthModule,
    SetupFlow,
)

REQUIREMENTS = ["pyotp==2.12.5"]

CONF_MESSAGE = "message"

CONFIG_SCHEMA = MULTI_FACTOR_AUTH_MODULE_SCHEMA.extend(
    {
        probatio.Optional(CONF_INCLUDE): probatio.All(
            probatio.EnsureList(), [cv.string]
        ),
        probatio.Optional(CONF_EXCLUDE): probatio.All(
            probatio.EnsureList(), [cv.string]
        ),
        probatio.Optional(
            CONF_MESSAGE, default="{} is your Home Assistant login code"
        ): str,
    },
    extra=probatio.PREVENT_EXTRA,
)

STORAGE_VERSION = 1
STORAGE_KEY = "auth_module.notify"
STORAGE_USERS = "users"
STORAGE_USER_ID = "user_id"

INPUT_FIELD_CODE = "code"

NOTIFY_TIMEOUT = 10

_LOGGER = logging.getLogger(__name__)


def _generate_secret() -> str:
    """Generate a secret."""
    import pyotp  # noqa: PLC0415

    return str(pyotp.random_base32())


def _generate_random() -> int:
    """Generate a 32 digit number."""
    import pyotp  # noqa: PLC0415

    return int(pyotp.random_base32(length=32, chars=list("1234567890")))


def _generate_otp(secret: str, count: int) -> str:
    """Generate one time password."""
    import pyotp  # noqa: PLC0415

    return str(pyotp.HOTP(secret).at(count))


def _verify_otp(secret: str, otp: str, count: int) -> bool:
    """Verify one time password."""
    import pyotp  # noqa: PLC0415

    return bool(pyotp.HOTP(secret).verify(otp, counter=count))


@attr.s(slots=True)
class NotifySetting:
    """Store notify setting for one user."""

    secret: str = attr.ib(factory=_generate_secret)  # not persistent
    counter: int = attr.ib(factory=_generate_random)  # not persistent
    notify_service: str | None = attr.ib(default=None)
    target: str | None = attr.ib(default=None)
    # Entity registry IDs, or entity IDs for entities that are not registered
    entity_ids: list[str] | None = attr.ib(default=None)


type _UsersDict = dict[str, NotifySetting]


def _filter_stored(attribute: attr.Attribute, value: Any) -> bool:
    """Return whether an attribute of NotifySetting should be stored."""
    if attribute.name in ("secret", "counter"):
        return False
    # Omitted when unset so older versions can still load the stored data
    return attribute.name != "entity_ids" or value is not None


@MULTI_FACTOR_AUTH_MODULES.register("notify")
class NotifyAuthModule(MultiFactorAuthModule):
    """Auth module send hmac-based one time password by notify service."""

    DEFAULT_TITLE = "Notify One-Time Password"

    def __init__(self, hass: HomeAssistant, config: dict[str, Any]) -> None:
        """Initialize the user data store."""
        super().__init__(hass, config)
        self._user_settings: _UsersDict | None = None
        self._user_store = Store[dict[str, dict[str, Any]]](
            hass,
            STORAGE_VERSION,
            STORAGE_KEY,
            private=True,
            atomic_writes=True,
            owner=HOMEASSISTANT_DOMAIN,
        )
        self._include = config.get(CONF_INCLUDE, [])
        self._exclude = config.get(CONF_EXCLUDE, [])
        self._message_template = config[CONF_MESSAGE]
        self._init_lock = asyncio.Lock()

    @property
    @override
    def input_schema(self) -> probatio.Schema:
        """Validate login flow input data."""
        return probatio.Schema({probatio.Required(INPUT_FIELD_CODE): str})

    async def _async_load(self) -> None:
        """Load stored data."""
        async with self._init_lock:
            if self._user_settings is not None:
                return

            if (data := await self._user_store.async_load()) is None:
                data = cast(dict[str, dict[str, Any]], {STORAGE_USERS: {}})

            self._user_settings = {
                user_id: NotifySetting(**setting)
                for user_id, setting in data.get(STORAGE_USERS, {}).items()
            }

    async def _async_save(self) -> None:
        """Save data."""
        if self._user_settings is None:
            return

        await self._user_store.async_save(
            {
                STORAGE_USERS: {
                    user_id: attr.asdict(notify_setting, filter=_filter_stored)
                    for user_id, notify_setting in self._user_settings.items()
                }
            }
        )

    @callback
    def aync_get_available_notify_services(self) -> list[str]:
        """Return list of notify services."""
        unordered_services = set()

        for service in self.hass.services.async_services_for_domain("notify"):
            # send_message targets notify entities, which are selected separately
            if service != "send_message" and service not in self._exclude:
                unordered_services.add(service)

        if self._include:
            unordered_services &= set(self._include)

        return sorted(unordered_services)

    @callback
    def async_get_available_notify_entities(self) -> list[str]:
        """Return list of notify entities."""
        unordered_entities = {
            entity_id
            for entity_id in self.hass.states.async_entity_ids("notify")
            if split_entity_id(entity_id)[1] not in self._exclude
        }

        if self._include:
            unordered_entities = {
                entity_id
                for entity_id in unordered_entities
                if split_entity_id(entity_id)[1] in self._include
            }

        return sorted(unordered_entities)

    @override
    async def async_setup_flow(self, user_id: str) -> NotifySetupFlow:
        """Return a data entry flow handler for setup module.

        Mfa module should extend SetupFlow
        """
        return NotifySetupFlow(
            self,
            self.input_schema,
            user_id,
            self.aync_get_available_notify_services(),
            self.async_get_available_notify_entities(),
        )

    @override
    async def async_setup_user(self, user_id: str, setup_data: Any) -> Any:
        """Set up auth module for user."""
        if self._user_settings is None:
            await self._async_load()
            assert self._user_settings is not None

        entity_ids: list[str] | None = setup_data.get("entity_ids")
        if entity_ids is not None:
            # Registry IDs keep working when an entity is renamed
            entity_registry = er.async_get(self.hass)
            entity_ids = [
                entry.id
                if (entry := entity_registry.async_get(entity_id))
                else entity_id
                for entity_id in entity_ids
            ]

        self._user_settings[user_id] = NotifySetting(
            notify_service=setup_data.get("notify_service"),
            target=setup_data.get("target"),
            entity_ids=entity_ids,
        )

        await self._async_save()

    @override
    async def async_depose_user(self, user_id: str) -> None:
        """Depose auth module for user."""
        if self._user_settings is None:
            await self._async_load()
            assert self._user_settings is not None

        if self._user_settings.pop(user_id, None):
            await self._async_save()

    @override
    async def async_is_user_setup(self, user_id: str) -> bool:
        """Return whether user is setup."""
        if self._user_settings is None:
            await self._async_load()
            assert self._user_settings is not None

        return user_id in self._user_settings

    @override
    async def async_validate(self, user_id: str, user_input: dict[str, Any]) -> bool:
        """Return True if validation passed."""
        if self._user_settings is None:
            await self._async_load()
            assert self._user_settings is not None

        if (notify_setting := self._user_settings.get(user_id)) is None:
            return False

        # user_input has been validate in caller
        return await self.hass.async_add_executor_job(
            _verify_otp,
            notify_setting.secret,
            user_input.get(INPUT_FIELD_CODE, ""),
            notify_setting.counter,
        )

    async def async_initialize_login_mfa_step(self, user_id: str) -> None:
        """Generate code and notify user."""
        if self._user_settings is None:
            await self._async_load()
            assert self._user_settings is not None

        if (notify_setting := self._user_settings.get(user_id)) is None:
            raise ValueError("Cannot find user_id")

        def generate_secret_and_one_time_password() -> str:
            """Generate and send one time password."""
            # secret and counter are not persistent
            notify_setting.secret = _generate_secret()
            notify_setting.counter = _generate_random()
            return _generate_otp(notify_setting.secret, notify_setting.counter)

        code = await self.hass.async_add_executor_job(
            generate_secret_and_one_time_password
        )

        await self.async_notify_user(user_id, code)

    async def async_notify_user(self, user_id: str, code: str) -> None:
        """Send code by user's notify service."""
        if self._user_settings is None:
            await self._async_load()
            assert self._user_settings is not None

        if (notify_setting := self._user_settings.get(user_id)) is None:
            _LOGGER.error("Cannot find user %s", user_id)
            return

        await self.async_send_code(
            code,
            notify_setting.notify_service,
            notify_setting.target,
            notify_setting.entity_ids,
        )

    async def async_send_code(
        self,
        code: str,
        notify_service: str | None,
        target: str | None,
        entity_ids: list[str] | None,
    ) -> tuple[str | None, list[str]]:
        """Send code by notify entities and notify service.

        Returns the notify service and the notify entities the code was sent to,
        raises if there are none.
        """
        sent_service: str | None = None
        if notify_service is not None:
            try:
                await self.async_notify(code, notify_service, target)
            except ServiceNotFound:
                _LOGGER.warning("Notify service %s not found", notify_service)
            else:
                sent_service = notify_service
        sent_entity_ids = await self.async_notify_entities(code, entity_ids or [])
        if sent_service is None and not sent_entity_ids:
            raise HomeAssistantError("Failed to send one-time password")
        return sent_service, sent_entity_ids

    async def async_notify(
        self, code: str, notify_service: str, target: str | None = None
    ) -> None:
        """Send code by notify service."""
        data = {"message": self._message_template.format(code)}
        if target:
            data["target"] = [target]

        await self.hass.services.async_call("notify", notify_service, data)

    async def async_notify_entities(
        self, code: str, entity_ids: list[str]
    ) -> list[str]:
        """Send code by notify entities, returning those it was sent to.

        Entities that are still sending after the timeout are included.
        """
        entity_registry = er.async_get(self.hass)
        tasks: dict[str, asyncio.Task[bool]] = {}
        for entity_id_or_uuid in entity_ids:
            entity_id = er.async_resolve_entity_id(entity_registry, entity_id_or_uuid)
            # Entity services only warn about missing entities, so check explicitly
            if (
                entity_id is None
                or (state := self.hass.states.get(entity_id)) is None
                or state.state == STATE_UNAVAILABLE
            ):
                _LOGGER.warning(
                    "Notify entity %s is not available", entity_id or entity_id_or_uuid
                )
                continue
            if entity_id in tasks:
                continue
            tasks[entity_id] = self.hass.async_create_background_task(
                self._async_notify_entity(code, entity_id),
                f"mfa notify {entity_id}",
            )

        if tasks:
            # Not cancelled on timeout, a slow entity can still deliver the code
            await asyncio.wait(tasks.values(), timeout=NOTIFY_TIMEOUT)
        return [
            entity_id
            for entity_id, task in tasks.items()
            if not task.done() or task.result()
        ]

    async def _async_notify_entity(self, code: str, entity_id: str) -> bool:
        """Send code by a notify entity, returning whether it succeeded."""
        try:
            await self.hass.services.async_call(
                "notify",
                "send_message",
                {"message": self._message_template.format(code)},
                blocking=True,
                target={"entity_id": entity_id},
            )
        except HomeAssistantError as err:
            _LOGGER.warning("Failed to notify %s: %s", entity_id, err)
            return False
        except Exception:
            _LOGGER.exception("Unexpected error notifying %s", entity_id)
            return False
        return True


class NotifySetupFlow(SetupFlow[NotifyAuthModule]):
    """Handler for the setup flow."""

    def __init__(
        self,
        auth_module: NotifyAuthModule,
        setup_schema: probatio.Schema,
        user_id: str,
        available_notify_services: list[str],
        available_notify_entities: list[str],
    ) -> None:
        """Initialize the setup flow."""
        super().__init__(auth_module, setup_schema, user_id)
        self._available_notify_services = available_notify_services
        self._available_notify_entities = available_notify_entities
        self._secret: str | None = None
        self._count: int | None = None
        self._notify_service: str | None = None
        self._target: str | None = None
        self._entity_ids: list[str] | None = None
        self._sent_service: str | None = None
        self._sent_entity_ids: list[str] = []

    @override
    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Let user select available notify services."""
        errors: dict[str, str] = {}

        hass = self._auth_module.hass
        if user_input is not None:
            notify_service = user_input.get("notify_service")
            # The selector doesn't check registry IDs against the available entities
            entity_registry = er.async_get(hass)
            entity_ids = [
                entity_id
                for entity_id_or_uuid in user_input.get("entity_ids", [])
                if (
                    entity_id := er.async_resolve_entity_id(
                        entity_registry, entity_id_or_uuid
                    )
                )
                in self._available_notify_entities
            ] or None
            if notify_service is None and entity_ids is None:
                errors["base"] = "select_service_or_entity"
            else:
                self._notify_service = notify_service
                self._entity_ids = entity_ids
                if notify_service is not None:
                    self._target = user_input.get("target")
                self._secret = await hass.async_add_executor_job(_generate_secret)
                self._count = await hass.async_add_executor_job(_generate_random)

                return await self.async_step_setup()

        if not self._available_notify_services and not self._available_notify_entities:
            return self.async_abort(reason="no_available_service")

        # A field is only required when it is the only one shown
        key = (
            probatio.Optional
            if self._available_notify_services and self._available_notify_entities
            else probatio.Required
        )
        fields: dict[probatio.Marker, Any] = {}
        if self._available_notify_entities:
            fields[key("entity_ids")] = EntitySelector(
                EntitySelectorConfig(
                    domain="notify",
                    include_entities=self._available_notify_entities,
                    multiple=True,
                )
            )
        if self._available_notify_services:
            fields[key("notify_service")] = probatio.In(self._available_notify_services)
            fields[probatio.Optional("target")] = str
        schema = probatio.Schema(fields)

        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)

    async def async_step_setup(
        self, user_input: dict[str, str] | None = None
    ) -> FlowResult:
        """Verify user can receive one-time password."""
        errors: dict[str, str] = {}

        hass = self._auth_module.hass
        assert self._secret and self._count
        if user_input:
            verified = await hass.async_add_executor_job(
                _verify_otp, self._secret, user_input["code"], self._count
            )
            if verified:
                # Destinations that didn't get the code are not verified
                await self._auth_module.async_setup_user(
                    self._user_id,
                    {
                        "notify_service": self._sent_service,
                        "target": self._target if self._sent_service else None,
                        "entity_ids": self._sent_entity_ids or None,
                    },
                )
                return self.async_create_entry(data={})

            errors["base"] = "invalid_code"

        # generate code every time, no retry logic
        code = await hass.async_add_executor_job(
            _generate_otp, self._secret, self._count
        )

        try:
            sent_service, sent_entity_ids = await self._auth_module.async_send_code(
                code, self._notify_service, self._target, self._entity_ids
            )
        except HomeAssistantError:
            if self._sent_service is None and not self._sent_entity_ids:
                return self.async_abort(reason="notify_failed")
        else:
            # A retry sends the same code, so earlier destinations stay valid
            self._sent_service = sent_service or self._sent_service
            self._sent_entity_ids = list(
                dict.fromkeys([*self._sent_entity_ids, *sent_entity_ids])
            )

        sent = [*self._sent_entity_ids]
        if self._sent_service is not None:
            sent.append(f"notify.{self._sent_service}")

        return self.async_show_form(
            step_id="setup",
            data_schema=self._setup_schema,
            description_placeholders={"notify_target": ", ".join(sent)},
            errors=errors,
        )
