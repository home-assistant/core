"""Support for Broadlink remotes."""

import asyncio
from base64 import b64encode
from collections import defaultdict
from collections.abc import Iterable
from contextlib import suppress
from datetime import timedelta
from itertools import product
import logging
from typing import Any, override

from broadlink_async.exceptions import (
    AuthorizationError,
    BroadlinkException,
    NetworkTimeoutError,
    ReadError,
    StorageError,
)
import probatio

from homeassistant.components import persistent_notification
from homeassistant.components.remote import (
    DEFAULT_DELAY_SECS,
    DOMAIN as RM_DOMAIN,
    RemoteEntity,
    RemoteEntityFeature,
    RemoteService,
    RemoteServiceArgument,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_OFF
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import BROADLINK_DATA, DOMAIN, RM4_PRO_FREQUENCY_RANGES
from .entity import BroadlinkEntity
from .helpers import data_packet

_LOGGER = logging.getLogger(__name__)

LEARNING_TIMEOUT = timedelta(seconds=30)
LEARNING_POLL_INTERVAL = 1

COMMAND_TYPE_IR = "ir"
COMMAND_TYPE_RF = "rf"
COMMAND_TYPES = [COMMAND_TYPE_IR, COMMAND_TYPE_RF]

CODE_STORAGE_VERSION = 1
FLAG_STORAGE_VERSION = 1

CODE_SAVE_DELAY = 15
FLAG_SAVE_DELAY = 15

COMMAND_SCHEMA = probatio.Schema(
    {
        probatio.Required(RemoteServiceArgument.COMMAND): probatio.All(
            probatio.EnsureList(),
            [probatio.All(cv.string, probatio.NonEmpty())],
            probatio.NonEmpty(),
        ),
    },
    extra=probatio.ALLOW_EXTRA,
)

SERVICE_SEND_SCHEMA = COMMAND_SCHEMA.extend(
    {
        probatio.Optional(RemoteServiceArgument.DEVICE): probatio.All(
            cv.string, probatio.NonEmpty()
        ),
        probatio.Optional(
            RemoteServiceArgument.DELAY_SECS, default=DEFAULT_DELAY_SECS
        ): probatio.Coerce(float),
    }
)

SERVICE_LEARN_SCHEMA = COMMAND_SCHEMA.extend(
    {
        probatio.Required(RemoteServiceArgument.DEVICE): probatio.All(
            cv.string, probatio.NonEmpty()
        ),
        probatio.Optional(
            RemoteServiceArgument.COMMAND_TYPE, default=COMMAND_TYPE_IR
        ): probatio.In(COMMAND_TYPES),
        probatio.Optional(RemoteServiceArgument.ALTERNATIVE, default=False): cv.boolean,
    }
)

SERVICE_DELETE_SCHEMA = COMMAND_SCHEMA.extend(
    {
        probatio.Required(RemoteServiceArgument.DEVICE): probatio.All(
            cv.string, probatio.NonEmpty()
        )
    }
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a Broadlink remote."""
    device = hass.data[BROADLINK_DATA].devices[config_entry.entry_id]
    remote = BroadlinkRemote(
        device,
        Store(hass, CODE_STORAGE_VERSION, f"broadlink_remote_{device.unique_id}_codes"),
        Store(hass, FLAG_STORAGE_VERSION, f"broadlink_remote_{device.unique_id}_flags"),
    )
    async_add_entities([remote], False)


class BroadlinkRemote(BroadlinkEntity, RemoteEntity, RestoreEntity):
    """Representation of a Broadlink remote."""

    _attr_has_entity_name = True
    _attr_name = None

    def __init__(self, device, codes, flags):
        """Initialize the remote."""
        super().__init__(device)
        self._code_storage = codes
        self._flag_storage = flags
        self._storage_loaded = False
        self._codes = {}
        self._flags = defaultdict(int)
        self._lock = asyncio.Lock()

        self._attr_is_on = True
        self._attr_supported_features = (
            RemoteEntityFeature.LEARN_COMMAND | RemoteEntityFeature.DELETE_COMMAND
        )
        self._attr_unique_id = device.unique_id

    def _extract_codes(self, commands, device=None):
        """Extract a list of codes.

        If the command starts with `b64:`, extract the code from it.
        Otherwise, extract the code from storage, using the command and
        device as keys.

        The codes are returned in sublists. For toggle commands, the
        sublist contains two codes that must be sent alternately with
        each call.
        """
        code_list = []
        for cmd in commands:
            if cmd.startswith("b64:"):
                codes = [cmd[4:]]

            else:
                if device is None:
                    raise ValueError("You need to specify a device")

                try:
                    codes = self._codes[device][cmd]
                except KeyError as err:
                    raise ValueError(f"Command not found: {cmd!r}") from err

                if isinstance(codes, list):
                    codes = codes[:]
                else:
                    codes = [codes]

            for idx, code in enumerate(codes):
                try:
                    codes[idx] = data_packet(code)
                except ValueError as err:
                    raise ValueError(f"Invalid code: {code!r}") from err

            code_list.append(codes)
        return code_list

    @callback
    def _get_codes(self):
        """Return a dictionary of codes."""
        return self._codes

    @callback
    def _get_flags(self):
        """Return a dictionary of toggle flags.

        A toggle flag indicates whether the remote should send an
        alternative code.
        """
        return self._flags

    @override
    async def async_added_to_hass(self) -> None:
        """Call when the remote is added to hass."""
        state = await self.async_get_last_state()
        self._attr_is_on = state is None or state.state != STATE_OFF
        await super().async_added_to_hass()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on the remote."""
        self._attr_is_on = True
        self.async_write_ha_state()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the remote."""
        self._attr_is_on = False
        self.async_write_ha_state()

    async def _async_load_storage(self):
        """Load code and flag storage from disk."""
        # Exception is intentionally not trapped to
        # provide feedback if something fails.
        self._codes.update(await self._code_storage.async_load() or {})
        self._flags.update(await self._flag_storage.async_load() or {})
        self._storage_loaded = True

    @override
    async def async_send_command(self, command: Iterable[str], **kwargs: Any) -> None:
        """Send a list of commands to a device."""
        kwargs[RemoteServiceArgument.COMMAND] = command
        kwargs = SERVICE_SEND_SCHEMA(kwargs)
        commands = kwargs[RemoteServiceArgument.COMMAND]
        subdevice = kwargs.get(RemoteServiceArgument.DEVICE)
        repeat = kwargs[RemoteServiceArgument.NUM_REPEATS]
        delay = kwargs[RemoteServiceArgument.DELAY_SECS]
        service = f"{RM_DOMAIN}.{RemoteService.SEND_COMMAND}"
        device = self._device

        if not self._attr_is_on:
            _LOGGER.warning(
                "%s canceled: %s entity is turned off", service, self.entity_id
            )
            return

        if not self._storage_loaded:
            await self._async_load_storage()

        try:
            code_list = self._extract_codes(commands, subdevice)
        except ValueError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_command",
                translation_placeholders={"error": str(err)},
            ) from err

        # 0xB1 is what an RM4 Pro returns for a learned 433 MHz code.
        rf_flags = {0xB1, 0xB2, 0xB4, 0xD7}
        if not hasattr(device.api, "sweep_frequency") and any(
            c and c[0] in rf_flags for codes in code_list for c in codes
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="rf_not_supported",
                translation_placeholders={"entity_id": self.entity_id},
            )

        at_least_one_sent = False
        try:
            for _, codes in product(range(repeat), code_list):
                if at_least_one_sent:
                    await asyncio.sleep(delay)

                if len(codes) > 1:
                    code = codes[self._flags[subdevice]]
                else:
                    code = codes[0]

                try:
                    await device.async_request(device.api.send_data, code)
                except (BroadlinkException, OSError) as err:
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="send_command_failed",
                        translation_placeholders={"error": str(err)},
                    ) from err

                if len(codes) > 1:
                    self._flags[subdevice] ^= 1
                at_least_one_sent = True

        finally:
            # Toggle flags that were used before the failure must be kept in sync.
            if at_least_one_sent:
                self._flag_storage.async_delay_save(self._get_flags, FLAG_SAVE_DELAY)

    @override
    async def async_learn_command(self, **kwargs: Any) -> None:
        """Learn a list of commands from a remote."""
        kwargs = SERVICE_LEARN_SCHEMA(kwargs)
        commands = kwargs[RemoteServiceArgument.COMMAND]
        command_type = kwargs[RemoteServiceArgument.COMMAND_TYPE]
        subdevice = kwargs[RemoteServiceArgument.DEVICE]
        toggle = kwargs[RemoteServiceArgument.ALTERNATIVE]
        service = f"{RM_DOMAIN}.{RemoteService.LEARN_COMMAND}"
        device = self._device

        if not self._attr_is_on:
            _LOGGER.warning(
                "%s canceled: %s entity is turned off", service, self.entity_id
            )
            return

        if not self._storage_loaded:
            await self._async_load_storage()

        async with self._lock:
            if command_type == COMMAND_TYPE_IR:
                learn_command = self._async_learn_ir_command

            elif hasattr(device.api, "sweep_frequency"):
                learn_command = self._async_learn_rf_command

            else:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="rf_not_supported",
                    translation_placeholders={"entity_id": self.entity_id},
                )

            should_store = False
            failed_commands: list[str] = []
            first_error: BroadlinkException | None = None

            try:
                for command in commands:
                    try:
                        code = await learn_command(command)
                        if toggle:
                            code = [code, await learn_command(command)]

                    except (AuthorizationError, NetworkTimeoutError, OSError) as err:
                        raise HomeAssistantError(
                            translation_domain=DOMAIN,
                            translation_key="learn_command_failed",
                            translation_placeholders={
                                "command": repr(command),
                                "error": str(err),
                            },
                        ) from err

                    except BroadlinkException as err:
                        # The device could not read this one command, the
                        # remaining commands are still worth trying.
                        if first_error is None:
                            first_error = err
                        failed_commands.append(command)
                        continue

                    self._codes.setdefault(subdevice, {}).update({command: code})
                    should_store = True

            finally:
                # Commands learned before the failure must still be stored.
                if should_store:
                    await self._code_storage.async_save(self._codes)

            if failed_commands:
                if len(failed_commands) == 1:
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="learn_command_failed",
                        translation_placeholders={
                            "command": repr(failed_commands[0]),
                            "error": str(first_error),
                        },
                    )

                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="learn_commands_failed",
                    translation_placeholders={
                        "commands": ", ".join(map(repr, failed_commands)),
                        "error": str(first_error),
                    },
                )

    async def _async_learn_ir_command(self, command):
        """Learn an infrared command."""
        device = self._device

        try:
            await device.async_request(device.api.enter_learning)

        except (BroadlinkException, OSError) as err:
            _LOGGER.debug("Failed to enter learning mode: %s", err)
            raise

        persistent_notification.async_create(
            self.hass,
            f"Press the '{command}' button.",
            title="Learn command",
            notification_id="learn_command",
        )

        try:
            start_time = dt_util.utcnow()
            while (dt_util.utcnow() - start_time) < LEARNING_TIMEOUT:
                await asyncio.sleep(LEARNING_POLL_INTERVAL)
                try:
                    code = await device.async_request(device.api.check_data)
                except ReadError, StorageError:
                    continue
                return b64encode(code).decode("utf8")

            raise TimeoutError(
                "No infrared code received within "
                f"{LEARNING_TIMEOUT.total_seconds()} seconds"
            )

        finally:
            persistent_notification.async_dismiss(
                self.hass, notification_id="learn_command"
            )

    async def _async_learn_rf_command(self, command):
        """Learn a radiofrequency command."""
        device = self._device

        swept = (frequency := device.rf_learn_frequency) is None
        if not swept and not any(
            low <= round(frequency * 1_000_000) <= high
            for low, high in RM4_PRO_FREQUENCY_RANGES
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="rf_learn_frequency_not_supported",
                translation_placeholders={"frequency": f"{frequency:g}"},
            )
        if swept:
            frequency = await self._async_sweep_rf_frequency(command)
            await asyncio.sleep(1)

        try:
            await device.async_request(device.api.find_rf_packet, frequency)

        except (BroadlinkException, OSError) as err:
            _LOGGER.debug("Failed to enter learning mode: %s", err)
            raise

        persistent_notification.async_create(
            self.hass,
            f"Press the '{command}' button again."
            if swept
            else f"Press the '{command}' button.",
            title="Learn command",
            notification_id="learn_command",
        )

        try:
            start_time = dt_util.utcnow()
            while (dt_util.utcnow() - start_time) < LEARNING_TIMEOUT:
                await asyncio.sleep(LEARNING_POLL_INTERVAL)
                try:
                    code = await device.async_request(device.api.check_data)
                except ReadError, StorageError:
                    continue
                return b64encode(code).decode("utf8")

            raise TimeoutError(
                "No radiofrequency code received within "
                f"{LEARNING_TIMEOUT.total_seconds()} seconds"
            )

        except BroadlinkException, OSError, asyncio.CancelledError:
            # Leave the device out of learning mode so a later learn starts
            # clean, also when the action is cancelled while polling.
            with suppress(BroadlinkException, OSError):
                await device.async_request(device.api.cancel_sweep_frequency)
            raise

        finally:
            persistent_notification.async_dismiss(
                self.hass, notification_id="learn_command"
            )

    async def _async_sweep_rf_frequency(self, command) -> float:
        """Sweep for the remote's carrier while its button is held."""
        device = self._device

        try:
            await device.async_request(device.api.sweep_frequency)

        except (BroadlinkException, OSError) as err:
            _LOGGER.debug("Failed to sweep frequency: %s", err)
            raise

        persistent_notification.async_create(
            self.hass,
            f"Press and hold the '{command}' button.",
            title="Sweep frequency",
            notification_id="sweep_frequency",
        )

        try:
            start_time = dt_util.utcnow()
            while (dt_util.utcnow() - start_time) < LEARNING_TIMEOUT:
                await asyncio.sleep(LEARNING_POLL_INTERVAL)
                is_found, frequency = await device.async_request(
                    device.api.check_frequency
                )
                if is_found:
                    _LOGGER.debug("Radiofrequency detected: %s MHz", frequency)
                    return frequency

            raise TimeoutError(
                "No radiofrequency found within "
                f"{LEARNING_TIMEOUT.total_seconds()} seconds"
            )

        except BroadlinkException, OSError, asyncio.CancelledError:
            # Leave the device out of sweep mode so later learning still works,
            # also when the action is cancelled while polling.
            with suppress(BroadlinkException, OSError):
                await device.async_request(device.api.cancel_sweep_frequency)
            raise

        finally:
            persistent_notification.async_dismiss(
                self.hass, notification_id="sweep_frequency"
            )

    @override
    async def async_delete_command(self, **kwargs: Any) -> None:
        """Delete a list of commands from a remote."""
        kwargs = SERVICE_DELETE_SCHEMA(kwargs)
        commands = kwargs[RemoteServiceArgument.COMMAND]
        subdevice = kwargs[RemoteServiceArgument.DEVICE]
        service = f"{RM_DOMAIN}.{RemoteService.DELETE_COMMAND}"

        if not self._attr_is_on:
            _LOGGER.warning(
                "%s canceled: %s entity is turned off",
                service,
                self.entity_id,
            )
            return

        if not self._storage_loaded:
            await self._async_load_storage()

        try:
            codes = self._codes[subdevice]
        except KeyError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="device_not_found",
                translation_placeholders={"device": repr(subdevice)},
            ) from err

        cmds_not_found = []
        for command in commands:
            try:
                del codes[command]
            except KeyError:
                cmds_not_found.append(command)

        # Clean up
        if not codes:
            del self._codes[subdevice]
            if self._flags.pop(subdevice, None) is not None:
                self._flag_storage.async_delay_save(self._get_flags, FLAG_SAVE_DELAY)

        self._code_storage.async_delay_save(self._get_codes, CODE_SAVE_DELAY)

        if cmds_not_found:
            if len(cmds_not_found) == 1:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="command_not_found",
                    translation_placeholders={"command": repr(cmds_not_found[0])},
                )

            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="commands_not_found",
                translation_placeholders={
                    "commands": ", ".join(map(repr, cmds_not_found))
                },
            )
