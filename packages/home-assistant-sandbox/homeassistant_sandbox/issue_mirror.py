"""Sandbox-side mirror of repair issues — main shows them to the user."""

import contextlib

from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from ._proto import sandbox_pb2 as pb
from .channel import Channel, ChannelClosedError
from .messages import MSG_ISSUE_UPDATE, issue_to_proto


class IssueMirror:
    """Send every change in the worker's issue registry to main."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialise with the sandbox-private HA instance."""
        self.hass = hass
        self._channel: Channel | None = None
        self._unsub: CALLBACK_TYPE | None = None

    def register(self, channel: Channel) -> None:
        """Subscribe to issue changes."""
        self._channel = channel
        self._unsub = self.hass.bus.async_listen(
            ir.EVENT_REPAIRS_ISSUE_REGISTRY_UPDATED, self._on_issue_updated
        )

    async def async_stop(self) -> None:
        """Stop listening."""
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    @callback
    def _on_issue_updated(self, event: Event[ir.EventIssueRegistryUpdatedData]) -> None:
        domain, issue_id = event.data["domain"], event.data["issue_id"]
        issue = ir.async_get(self.hass).async_get_issue(domain, issue_id)
        self.hass.async_create_task(
            self._async_push(
                pb.IssueUpdate(
                    issue=pb.Issue(domain=domain, issue_id=issue_id), deleted=True
                )
                if issue is None
                else pb.IssueUpdate(issue=issue_to_proto(issue))
            )
        )

    async def _async_push(self, update: pb.IssueUpdate) -> None:
        assert self._channel is not None
        with contextlib.suppress(ChannelClosedError):
            await self._channel.push(MSG_ISSUE_UPDATE, update)


__all__ = ["IssueMirror"]
