"""LLM tools for the diagnostics integration."""

import hashlib
import json
import logging
import re
import sys
from typing import TYPE_CHECKING, override

import probatio

from homeassistant.components.llm import LLMTools
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.json import ExtendedJSONEncoder, json_dumps
from homeassistant.helpers.llm import (
    LLM_API_HOME_ASSISTANT,
    SHORT_ID_MIN_LENGTH,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
    mask_secrets_in_text,
)
from homeassistant.util.json import JsonObjectType, JsonValueType

from . import _DIAGNOSTICS_DATA, _async_get_issues, _async_get_payload
from .const import DOMAIN, REDACTED

_LOGGER = logging.getLogger(__name__)

# The number of characters of JSON that the tool returns at most
_MAX_SIZE = 20000
_CHECKSUM_LENGTH = 8
# Best effort on top of the redaction of the integration. Only keys that name a
# secret, so data like token_expiry and max_tokens stays.
# The word starts the key, follows - or _, or starts a camelCase part.
_SECRET_KEY = re.compile(
    r"(?:^|[_-]|(?<=[a-z])(?=[A-Z]))"
    r"(?i:token|password|passwd|secret|api[_-]?keys?|apikey|authorization)$"
)
_LOCATION_KEY = re.compile(
    r"latitude|longitude|^(?:lat|lon|lng|location|coordinates)$", re.IGNORECASE
)


def _size(value: JsonValueType) -> int:
    """Return the number of characters of a value as JSON."""
    return len(json_dumps(value))


def _parse_int(value: str) -> int | str:
    """Return an integer, or its text when it does not fit in 64 bits."""
    number = int(value)
    return number if -(2**63) <= number < 2**64 else value


def _mask_secrets(value: JsonValueType, secret: bool = False) -> JsonValueType:
    """Mask the values of keys that name a secret or a location, and text secrets."""
    if isinstance(value, dict):
        return {
            key: _mask_secrets(
                item,
                secret or bool(_SECRET_KEY.search(key) or _LOCATION_KEY.search(key)),
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_mask_secrets(item, secret) for item in value]
    # Keep flags such as token_expired
    if secret and value not in ("", None) and not isinstance(value, bool):
        return REDACTED
    if isinstance(value, str):
        return mask_secrets_in_text(value)
    return value


def _resolve(value: JsonValueType, pointer: str) -> JsonValueType:
    """Return the value that a JSON Pointer (RFC 6901) points to."""
    if not pointer:
        return value
    if not pointer.startswith("/"):
        raise HomeAssistantError("The pointer must be empty or start with '/'.")
    for token in pointer[1:].split("/"):
        key = token.replace("~1", "/").replace("~0", "~")
        if isinstance(value, dict) and key in value:
            value = value[key]
        elif (
            isinstance(value, list)
            and key.isascii()
            and key.isdecimal()
            and int(key) < len(value)
        ):
            value = value[int(key)]
        else:
            raise HomeAssistantError(f"The pointer '{pointer}' has no '{key}'.")
    return value


def _resolve_entry(hass: HomeAssistant, entry_id: str) -> ConfigEntry:
    """Return a config entry from its entry_id or a '<domain>:<suffix>' short ID."""
    if entry := hass.config_entries.async_get_entry(entry_id):
        return entry
    domain, sep, suffix = entry_id.partition(":")
    matches = (
        [
            candidate
            for candidate in hass.config_entries.async_entries(domain)
            if candidate.entry_id.endswith(suffix)
        ]
        if sep and domain and len(suffix) >= SHORT_ID_MIN_LENGTH
        else []
    )
    if len(matches) != 1:
        raise HomeAssistantError(f"Config entry '{entry_id}' not found.")
    return matches[0]


def _checksum(part: JsonValueType, offset: int) -> str:
    """Return a checksum of what comes before the offset in a part.

    An offset stays valid while the checksum is the same. For an array only the
    length counts, so items with live values do not stop the paging.
    """
    if isinstance(part, str):
        before: str | list[str] | int = part[:offset]
    elif isinstance(part, dict):
        before = list(part)[:offset]
    else:
        if TYPE_CHECKING:
            assert isinstance(part, list)
        before = len(part)
    return hashlib.sha256(json_dumps(before).encode()).hexdigest()[:_CHECKSUM_LENGTH]


def _text_page(text: str, offset: int, room: int) -> JsonObjectType:
    """Return the part of a text from the offset that fits in the room."""
    # A page never holds more characters than the room
    end = min(len(text), offset + room)
    page: JsonObjectType = {"length": len(text), "text": text[offset:end]}
    if end < len(text):
        page["next_offset"] = end
    if _size(page) <= room:
        return page
    # Escaped characters take more room, so search the longest part that fits
    low, high = offset, end - 1
    while low < high:
        end = (low + high + 1) // 2
        page = {"length": len(text), "text": text[offset:end], "next_offset": end}
        if _size(page) <= room:
            low = end
        else:
            high = end - 1
    return {"length": len(text), "text": text[offset:low], "next_offset": low}


def _object_outline(
    value: dict[str, JsonValueType], offset: int, room: int
) -> JsonObjectType:
    """Return the sizes of the keys from the offset that fit in the room."""
    sizes: dict[str, JsonValueType] = {}
    outline: JsonObjectType = {"type": "object", "keys": len(value), "sizes": sizes}
    # Leave room for next_offset and long_key
    long_key: JsonObjectType = {"length": sys.maxsize, "size": sys.maxsize}
    budget = room - _size({**outline, "next_offset": len(value), "long_key": long_key})
    keys = list(value)
    for index in range(offset, len(keys)):
        key = keys[index]
        size = _size(value[key])
        budget -= len(json_dumps(key)) + len(str(size)) + 2
        if budget >= 0:
            sizes[key] = size
            continue
        if not sizes:
            # Give the length of a key that does not fit, so the next page moves on
            outline["long_key"] = {"length": len(key), "size": size}
            index += 1
        if index < len(keys):
            outline["next_offset"] = index
        break
    return outline


def _array_page(value: list[JsonValueType], offset: int, room: int) -> JsonObjectType:
    """Return the items from the offset that fit in the room.

    An item that is too large for a page of its own is null, and its size is
    in too_large, so it can be read with the pointer.
    """
    items: list[JsonValueType] = []
    too_large: dict[str, JsonValueType] = {}
    page: JsonObjectType = {
        "type": "array",
        "length": len(value),
        "offset": offset,
        "items": items,
    }
    # Leave room for next_offset and too_large
    empty_page = room - _size({**page, "next_offset": len(value), "too_large": {}})
    budget = empty_page
    for index in range(offset, len(value)):
        size = _size(value[index])
        too_large_item = size + 1 > empty_page
        cost = (
            len("null,") + len(json_dumps(str(index))) + len(str(size)) + 2
            if too_large_item
            else size + 1
        )
        if cost > budget:
            page["next_offset"] = index
            break
        budget -= cost
        if too_large_item:
            items.append(None)
            too_large[str(index)] = size
        else:
            items.append(value[index])
    if too_large:
        page["too_large"] = too_large
    return page


class GetDiagnosticsTool(Tool):
    """LLM Tool to get the diagnostics of a config entry or a device."""

    name = "diagnostics__get_diagnostics"
    title = "Get diagnostics"
    description = (
        "Get the diagnostics of a config entry of an integration, or of one of "
        "its devices: the same data that the user can download to find the "
        "cause of a problem or to attach to an issue report. It has the data of "
        "the integration with secrets redacted, the repair issues, the manifest "
        "of the integration, and the system info. Values that look like "
        "credentials are also masked. Get the entry_id with "
        "config__get_config_entries and a device_id with search__search. "
        "An object that is too large is returned as an outline with the size of "
        "each key: get a smaller part with the pointer. An array that is too "
        "large is returned as the items that fit; an item that is too large on "
        "its own is null, with its size in 'too_large'. If 'next_offset' is set, "
        "call the tool again with it as offset and with the 'checksum' of the "
        "result, to get the rest of the text, the outline or the array."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=False, idempotent=False, open_world=True
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required(
                "entry_id",
                description="The entry_id of the config entry (e.g. 'hue:8K2M').",
            ): str,
            probatio.Optional(
                "device_id",
                description=(
                    "The device_id of a device of the config entry, to get the "
                    "diagnostics of that device."
                ),
            ): str,
            probatio.Optional(
                "pointer",
                description=(
                    "JSON Pointer to the part of the diagnostics to return, like "
                    "'/data/devices/0'. Without it, everything is returned."
                ),
                default="",
            ): str,
            probatio.Optional(
                "offset",
                description=(
                    "The 'next_offset' of the previous result: the first key of "
                    "an outline, the first item of an array, or the first "
                    "character of a text (default: 0)."
                ),
                default=0,
            ): probatio.All(probatio.Coerce(int), probatio.Range(min=0)),
            probatio.Optional(
                "checksum",
                description="The 'checksum' of the result that gave the offset.",
            ): str,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the diagnostics of the config entry or the device."""
        args = self.parameters(tool_input.tool_args)
        pointer: str = args["pointer"]
        offset: int = args["offset"]

        config_entry = _resolve_entry(hass, args["entry_id"])
        domain = config_entry.domain
        info = hass.data[_DIAGNOSTICS_DATA].platforms.get(domain)

        if "device_id" in args:
            device_id: str = args["device_id"]
            device = dr.async_get(hass).async_get(
                device_id, include_composite_devices=False
            )
            if device is None or device.config_entry_id != config_entry.entry_id:
                raise HomeAssistantError(
                    f"Device '{device_id}' of config entry '{args['entry_id']}' "
                    "not found."
                )
            if info is None or info.device_diagnostics is None:
                raise HomeAssistantError(
                    f"The integration '{domain}' has no diagnostics for a device."
                )
            get_data = info.device_diagnostics(hass, config_entry, device)
        else:
            if info is None or info.config_entry_diagnostics is None:
                raise HomeAssistantError(
                    f"The integration '{domain}' has no diagnostics for a config entry."
                )
            get_data = info.config_entry_diagnostics(hass, config_entry)

        try:
            data = await get_data
        except Exception:
            # An integration can fail in any way, mostly when the entry is not
            # loaded. The model gets the error, and the log keeps the cause.
            _LOGGER.exception(
                "The integration %s failed to give its diagnostics", domain
            )
            return ToolResult(
                data={
                    "error": (
                        f"The integration '{domain}' failed to give its "
                        "diagnostics. The state of the config entry is "
                        f"'{config_entry.state.value}'."
                    )
                },
                error=True,
            )

        payload = await _async_get_payload(
            hass,
            data,
            _async_get_issues(hass, config_entry, info.issue_keys_to_redact),
            domain,
        )
        try:
            # NaN and infinity become null, and integers too big for the JSON
            # encoders of Home Assistant become text
            diagnostics = json.loads(
                json.dumps(payload, cls=ExtendedJSONEncoder),
                parse_constant=lambda _: None,
                parse_int=_parse_int,
            )
        except TypeError as err:
            raise HomeAssistantError(
                f"The diagnostics of the integration '{domain}' are not valid: {err}"
            ) from err

        part = _resolve(_mask_secrets(diagnostics), pointer)
        # A value that is no longer text, an object or an array has no pages
        if offset and (
            not isinstance(part, (str, dict, list))
            or args.get("checksum") != _checksum(part, offset)
        ):
            raise HomeAssistantError(
                "The checksum does not match. Give the checksum of the result "
                "that gave the offset. If you did, the diagnostics changed: call "
                "the tool again without offset."
            )
        # A next page continues even when the value now fits, so nothing repeats
        if not offset and _size({"diagnostics": part}) <= _MAX_SIZE:
            return ToolResult(data={"diagnostics": part})
        # The checksum with a comma before it
        checksum_size = _size({"checksum": "0" * _CHECKSUM_LENGTH}) - len("{}") + 1
        result: JsonObjectType
        if isinstance(part, str):
            result = _text_page(part, offset, _MAX_SIZE - checksum_size)
            next_offset = result.get("next_offset")
        elif isinstance(part, dict):
            instructions = (
                "This part of the diagnostics is too large. Get a part of it: "
                "add '/<key>' to the pointer you used."
            )
            # The outline takes the place of the empty object
            room = (
                _MAX_SIZE
                - _size({"instructions": instructions, "outline": {}})
                - checksum_size
                + len("{}")
            )
            outline = _object_outline(part, offset, room)
            result = {"outline": outline, "instructions": instructions}
            next_offset = outline.get("next_offset")
        else:
            # Only text, objects and arrays can be too large or have pages
            if TYPE_CHECKING:
                assert isinstance(part, list)
            # The page takes the place of the empty object
            room = _MAX_SIZE - _size({"array": {}}) - checksum_size + len("{}")
            page = _array_page(part, offset, room)
            result = {"array": page}
            next_offset = page.get("next_offset")
        if isinstance(next_offset, int):
            result["checksum"] = _checksum(part, next_offset)
        return ToolResult(data=result)


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the diagnostics LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[GetDiagnosticsTool()])
