"""The OpenAI Conversation integration."""

from types import MappingProxyType

import openai

# The client imports its resources and WebSocket transport lazily on first use,
# which would happen inside the event loop. Import them with the integration.
from openai.lib import _websocket  # noqa: F401
from openai.resources.audio import AsyncAudio  # noqa: F401
from openai.resources.realtime import AsyncRealtime  # noqa: F401
from openai.resources.responses import AsyncResponses  # noqa: F401

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import CONF_API_KEY, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.httpx_client import get_async_client
from homeassistant.helpers.typing import ConfigType, Undefined

from .const import (
    CONF_CHAT_MODEL,
    CONF_IMAGE_MODEL,
    CONF_REASONING_SUMMARY,
    CONF_TTS_SPEED,
    DEFAULT_AI_TASK_NAME,
    DEFAULT_EVALUATION_NAME,
    DEFAULT_NAME,
    DEFAULT_STT_NAME,
    DEFAULT_TTS_NAME,
    DOMAIN,
    LOGGER,
    RECOMMENDED_AI_TASK_OPTIONS,
    RECOMMENDED_EVALUATION_OPTIONS,
    RECOMMENDED_IMAGE_MODEL,
    RECOMMENDED_REASONING_SUMMARY,
    RECOMMENDED_STT_OPTIONS,
    RECOMMENDED_TTS_OPTIONS,
)

PLATFORMS = (
    Platform.AI_TASK,
    Platform.CONVERSATION,
    Platform.SENSOR,
    Platform.STT,
    Platform.TTS,
)
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type OpenAIConfigEntry = ConfigEntry[openai.AsyncClient]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up OpenAI Conversation."""
    await async_migrate_integration(hass)

    return True


async def async_setup_entry(hass: HomeAssistant, entry: OpenAIConfigEntry) -> None:
    """Set up OpenAI Conversation from a config entry."""
    client = openai.AsyncOpenAI(
        api_key=entry.data[CONF_API_KEY],
        http_client=get_async_client(hass),
    )

    # Cache current platform data which gets added to each request
    # (caching done by library)
    _ = await hass.async_add_executor_job(client.platform_headers)

    try:
        await client.models.list(timeout=10.0)
    except openai.AuthenticationError as err:
        raise ConfigEntryAuthFailed(err) from err
    except openai.OpenAIError as err:
        raise ConfigEntryNotReady(err) from err

    entry.runtime_data = client

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    entry.async_on_unload(entry.add_update_listener(async_update_options))


async def async_unload_entry(hass: HomeAssistant, entry: OpenAIConfigEntry) -> None:
    """Unload OpenAI."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_update_options(hass: HomeAssistant, entry: OpenAIConfigEntry) -> None:
    """Update options."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_migrate_integration(hass: HomeAssistant) -> None:
    """Migrate integration entry structure."""

    # Make sure we get enabled config entries first
    entries = sorted(
        hass.config_entries.async_entries(DOMAIN),
        key=lambda e: e.disabled_by is not None,
    )
    if not any(entry.version == 1 for entry in entries):
        return

    api_keys_entries: dict[str, tuple[OpenAIConfigEntry, bool]] = {}
    entity_registry = er.async_get(hass)
    device_registry = dr.async_get(hass)

    for entry in entries:
        use_existing = False
        subentry = ConfigSubentry(
            data=entry.options,
            subentry_type="conversation",
            title=entry.title,
            unique_id=None,
        )
        if entry.data[CONF_API_KEY] not in api_keys_entries:
            use_existing = True
            all_disabled = all(
                e.disabled_by is not None
                for e in entries
                if e.data[CONF_API_KEY] == entry.data[CONF_API_KEY]
            )
            api_keys_entries[entry.data[CONF_API_KEY]] = (entry, all_disabled)

        parent_entry, all_disabled = api_keys_entries[entry.data[CONF_API_KEY]]

        hass.config_entries.async_add_subentry(parent_entry, subentry)
        conversation_entity_id = entity_registry.async_get_entity_id(
            "conversation",
            DOMAIN,
            entry.entry_id,
        )
        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, entry.entry_id), entry.entry_id
        )

        if conversation_entity_id is not None:
            conversation_entity_entry = entity_registry.entities[conversation_entity_id]
            entity_disabled_by = conversation_entity_entry.disabled_by
            if (
                entity_disabled_by is er.RegistryEntryDisabler.CONFIG_ENTRY
                and not all_disabled
            ):
                # Device and entity registries will set the disabled_by flag to None
                # when moving a device or entity disabled by CONFIG_ENTRY to an enabled
                # config entry, but we want to set it to DEVICE or USER instead,
                entity_disabled_by = (
                    er.RegistryEntryDisabler.DEVICE
                    if device
                    else er.RegistryEntryDisabler.USER
                )
            entity_registry.async_update_entity(
                conversation_entity_id,
                config_entry_id=parent_entry.entry_id,
                config_subentry_id=subentry.subentry_id,
                disabled_by=entity_disabled_by,
                new_unique_id=subentry.subentry_id,
            )

        if device is not None:
            # Device and entity registries will set the disabled_by flag to None
            # when moving a device or entity disabled by CONFIG_ENTRY to an enabled
            # config entry, but we want to set it to USER instead,
            device_disabled_by: dr.DeviceEntryDisabler | Undefined = Undefined
            if (
                device.disabled_by is dr.DeviceEntryDisabler.CONFIG_ENTRY
                and not all_disabled
            ):
                device_disabled_by = dr.DeviceEntryDisabler.USER
            device_registry.async_update_device(
                device.id,
                disabled_by=device_disabled_by,
                new_identifiers={(DOMAIN, subentry.subentry_id)},
                new_config_entry_id=parent_entry.entry_id,
                new_config_subentry_id=subentry.subentry_id,
            )

        if not use_existing:
            await hass.config_entries.async_remove(entry.entry_id)
        else:
            _add_ai_task_subentry(hass, entry)
            hass.config_entries.async_update_entry(
                entry,
                title=DEFAULT_NAME,
                options={},
                version=2,
                minor_version=4,
            )


async def async_migrate_entry(hass: HomeAssistant, entry: OpenAIConfigEntry) -> None:
    """Migrate entry."""
    LOGGER.debug("Migrating from version %s:%s", entry.version, entry.minor_version)

    if entry.version == 2 and entry.minor_version == 1:
        # Devices left in both the config entry and its subentry by Home Assistant Core
        # 2025.7.0b0-2025.7.0b1 are collapsed onto the subentry by the device registry
        # migration, so there's nothing to correct here.
        hass.config_entries.async_update_entry(entry, minor_version=2)

    if entry.version == 2 and entry.minor_version == 2:
        _add_ai_task_subentry(hass, entry)
        hass.config_entries.async_update_entry(entry, minor_version=3)

    if entry.version == 2 and entry.minor_version == 3:
        # Fix migration where the disabled_by flag was not set correctly.
        # We can currently only correct this for enabled config entries,
        # because migration does not run for disabled config entries. This
        # is asserted in tests, and if that behavior is changed, we should
        # correct also disabled config entries.
        device_registry = dr.async_get(hass)
        entity_registry = er.async_get(hass)
        devices = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
        entity_entries = er.async_entries_for_config_entry(
            entity_registry, entry.entry_id
        )
        if entry.disabled_by is None:
            # If the config entry is not disabled, we need to set the disabled_by
            # flag on devices to USER, and on entities to DEVICE, if they are set
            # to CONFIG_ENTRY.
            for device in devices:
                if device.disabled_by is not dr.DeviceEntryDisabler.CONFIG_ENTRY:
                    continue
                device_registry.async_update_device(
                    device.id,
                    disabled_by=dr.DeviceEntryDisabler.USER,
                )
            for entity in entity_entries:
                if entity.disabled_by is not er.RegistryEntryDisabler.CONFIG_ENTRY:
                    continue
                entity_registry.async_update_entity(
                    entity.entity_id,
                    disabled_by=er.RegistryEntryDisabler.DEVICE,
                )
        hass.config_entries.async_update_entry(entry, minor_version=4)

    if entry.version == 2 and entry.minor_version == 4:
        _add_tts_subentry(hass, entry)
        hass.config_entries.async_update_entry(entry, minor_version=5)

    if entry.version == 2 and entry.minor_version == 5:
        _add_stt_subentry(hass, entry)
        hass.config_entries.async_update_entry(entry, minor_version=6)

    if entry.version == 2 and entry.minor_version == 6:
        for subentry in entry.subentries.values():
            if subentry.subentry_type in ("conversation", "ai_task_data"):
                data = dict(subentry.data)
                updated = False
                if data.get(CONF_REASONING_SUMMARY) == "short":
                    data[CONF_REASONING_SUMMARY] = "concise"
                    updated = True
                if data.get(CONF_REASONING_SUMMARY) == "concise" and not data.get(
                    CONF_CHAT_MODEL, ""
                ).startswith("gpt-5"):
                    data[CONF_REASONING_SUMMARY] = RECOMMENDED_REASONING_SUMMARY
                    updated = True
                if updated:
                    hass.config_entries.async_update_subentry(
                        entry, subentry, data=data
                    )
        hass.config_entries.async_update_entry(entry, minor_version=7)

    if entry.version == 2 and entry.minor_version == 7:
        if not any(
            subentry.subentry_type == "ai_task_evaluate"
            for subentry in entry.subentries.values()
        ):
            hass.config_entries.async_add_subentry(
                entry,
                ConfigSubentry(
                    data=MappingProxyType(RECOMMENDED_EVALUATION_OPTIONS),
                    subentry_type="ai_task_evaluate",
                    title=DEFAULT_EVALUATION_NAME,
                    unique_id=None,
                ),
            )
        hass.config_entries.async_update_entry(entry, minor_version=8)

    if entry.version == 2 and entry.minor_version == 8:
        for subentry in entry.subentries.values():
            if subentry.subentry_type == "ai_task_data" and subentry.data.get(
                CONF_IMAGE_MODEL
            ) in ("gpt-image-1", "gpt-image-1-mini", "gpt-image-1.5"):
                hass.config_entries.async_update_subentry(
                    entry,
                    subentry,
                    data={**subentry.data, CONF_IMAGE_MODEL: RECOMMENDED_IMAGE_MODEL},
                )
        hass.config_entries.async_update_entry(entry, minor_version=9)

    if entry.version == 2 and entry.minor_version == 9:
        _migrate_tts_subentries(hass, entry)
        hass.config_entries.async_update_entry(entry, minor_version=10)

    LOGGER.debug(
        "Migration to version %s:%s successful", entry.version, entry.minor_version
    )


def _add_ai_task_subentry(hass: HomeAssistant, entry: OpenAIConfigEntry) -> None:
    """Add AI Task subentry to the config entry."""
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data=MappingProxyType(RECOMMENDED_AI_TASK_OPTIONS),
            subentry_type="ai_task_data",
            title=DEFAULT_AI_TASK_NAME,
            unique_id=None,
        ),
    )


def _add_stt_subentry(hass: HomeAssistant, entry: OpenAIConfigEntry) -> None:
    """Add STT subentry to the config entry."""
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data=MappingProxyType(RECOMMENDED_STT_OPTIONS),
            subentry_type="stt",
            title=DEFAULT_STT_NAME,
            unique_id=None,
        ),
    )


def _add_tts_subentry(hass: HomeAssistant, entry: OpenAIConfigEntry) -> None:
    """Add TTS subentry to the config entry."""
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data=MappingProxyType(RECOMMENDED_TTS_OPTIONS),
            subentry_type="tts",
            title=DEFAULT_TTS_NAME,
            unique_id=None,
        ),
    )


def _migrate_tts_subentries(hass: HomeAssistant, entry: OpenAIConfigEntry) -> None:
    """Migrate TTS subentries to the Realtime API."""
    for subentry in entry.subentries.values():
        if subentry.subentry_type != "tts":
            continue
        data = dict(subentry.data)
        data.pop(CONF_CHAT_MODEL, None)
        if CONF_TTS_SPEED in data:
            data[CONF_TTS_SPEED] = min(data[CONF_TTS_SPEED], 1.5)
        hass.config_entries.async_update_subentry(entry, subentry, data=data)
