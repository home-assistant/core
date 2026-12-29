"""Store I/O for a worker's Home Assistant instance."""

from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.file import WriteError
from homeassistant.util.json import JsonValueType

from ._proto import sandbox_pb2 as pb
from .channel import Channel, ChannelClosedError, ChannelRemoteError
from .messages import MSG_STORE_LOAD, MSG_STORE_REMOVE, MSG_STORE_SAVE, decode_json_dict


class ChannelStoreIO:
    """Send serialized Store envelopes to the host."""

    def __init__(
        self, channel: Channel, key: str, owner: dict[str, str] | None
    ) -> None:
        """Bind the Store to this worker, including writes from shutdown tasks."""
        self._channel = channel
        self._key = key
        self._owner = owner

    async def async_load(self) -> JsonValueType:
        """Return an empty envelope only for a missing file."""
        try:
            result = await self._channel.call(
                MSG_STORE_LOAD, pb.StoreLoad(key=self._key, owner=self._owner)
            )
        except (ChannelClosedError, ChannelRemoteError) as err:
            raise HomeAssistantError(
                f"Loading store {self._key} failed: {err}"
            ) from err
        return decode_json_dict(result.data)

    async def async_write(self, mode: str, json_data: str | bytes) -> None:
        """Send the envelope prepared by Store, including its owner."""
        data = json_data.encode() if isinstance(json_data, str) else json_data
        try:
            await self._channel.call(
                MSG_STORE_SAVE, pb.StoreSave(key=self._key, data=data)
            )
        except (ChannelClosedError, ChannelRemoteError) as err:
            raise WriteError(f"Saving store {self._key} failed: {err}") from err

    async def async_remove(self) -> None:
        """Ask the host to remove the matching file."""
        try:
            await self._channel.call(
                MSG_STORE_REMOVE, pb.StoreRemove(key=self._key, owner=self._owner)
            )
        except (ChannelClosedError, ChannelRemoteError) as err:
            raise HomeAssistantError(
                f"Removing store {self._key} failed: {err}"
            ) from err

    def async_invalidate_cache(self) -> None:
        """Only the host has a file cache."""

    async def async_move_corrupt(self, postfix: str) -> str:
        """A worker must never move a host file it cannot verify."""
        raise HomeAssistantError(f"Cannot move remote store {self._key}")
