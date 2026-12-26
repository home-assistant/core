"""Repairs for the Hikvision integration."""

from collections import Counter
from dataclasses import dataclass
import re
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

import probatio

from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.config_entries import ConfigEntryState, OperationNotAllowed
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from . import async_needs_a_restart
from .const import (
    CONF_CONFIRMED_ID,
    CONF_DECLINED,
    CONF_RANDOM_ID,
    CONF_STABLE_ID,
    DOMAIN,
    ISSUE_ENTRY_ID,
)
from .identity import (
    async_earlier_devices,
    async_earlier_entities,
    async_link_entity,
    async_link_to_kept_devices,
    async_move_device,
    async_restore_device_disabled,
    declined_copy,
    decode_ambiguous_identities,
    is_made_up_id,
    linked_through,
    names_channel,
    own_ids_of,
    stream_ids_of,
    unconfirmed_id_issue_id,
)

if TYPE_CHECKING:
    from . import HikvisionConfigEntry

CONF_KEEP = "keep"
CONF_SAME_FOR_THE_REST = "same_for_the_rest"
# The answer that keeps none of the copies, and leaves them as they are.
LEAVE_UNCHANGED = "leave_unchanged"


@dataclass(frozen=True, slots=True)
class _Groups:
    """The entry's earlier devices and entities, grouped once per pass.

    Each answer only moves the copies of its own group, so one pass can use them
    all without reading the registries again for each answer.
    """

    devices: dict[str, list[tuple[dr.DeviceEntry, tuple[str, str]]]]
    entities: dict[tuple[str, str], list[er.RegistryEntry]]

    @classmethod
    def read(
        cls, hass: HomeAssistant, entry: HikvisionConfigEntry, stream_ids: list[str]
    ) -> _Groups:
        """Group the earlier devices and entities of the entry as they are now.

        Not the copies the user declined in an earlier repair: they are not offered
        again, nor kept as the sole copy left.
        """
        device_id = str(entry.unique_id)
        declined = set(entry.data.get(CONF_DECLINED, ()))
        return cls(
            {
                rest: kept
                for rest, copies in async_earlier_devices(
                    hass, entry, device_id, stream_ids
                ).items()
                if (
                    kept := [
                        item
                        for item in copies
                        if declined_copy(item[0].id, rest) not in declined
                    ]
                )
            },
            {
                key: kept_entities
                for key, copies in async_earlier_entities(
                    hass, entry, device_id, stream_ids
                ).items()
                if (
                    kept_entities := [
                        item for item in copies if item.id not in declined
                    ]
                )
            },
        )


class _Question(NamedTuple):
    """A question about a device or an entity of the entry's ID."""

    kind: Literal["device", "entity"]
    # The rest of the identifier, or of the unique ID, after the entry's ID.
    rest: str
    # The platform of an entity; empty for a device.
    domain: str = ""


class AmbiguousIdentitiesRepairFlow(RepairsFlow):
    """Ask which of the earlier devices and entities of a camera to keep.

    Nothing changes until every question is answered, so a repair left halfway
    changes nothing and its issue stays. The answers are then applied together,
    the devices first, and the entry is reloaded once.
    """

    def __init__(
        self,
        issue_id: str,
        entry_id: str,
        devices: list[str],
        entities: list[list[str]],
        stream_ids: list[str],
    ) -> None:
        """Initialize the flow."""
        self._issue_id = issue_id
        self._entry_id = entry_id
        # The IDs the device gave, whose copies are offered too.
        self._stream_ids = stream_ids
        self._questions: list[_Question] = []
        self._asked: set[_Question] = set()
        # Asked with nothing to choose from: asked again before finishing, as a
        # setup can find copies meanwhile.
        self._skipped: set[_Question] = set()
        self._answers: dict[_Question, str] = {}
        # The copies each answer was chosen from.
        self._offered: dict[_Question, frozenset[str]] = {}
        # The ID each copy offered is under, the entry's for the current one.
        self._setups: dict[_Question, dict[str, str]] = {}
        # The ID whose copies are kept without asking, where they exist.
        self._same_for_the_rest: str | None = None
        # The answers "the same for the rest" gave, with the ID it was for.
        self._automatic: dict[_Question, str] = {}
        self._add_questions(devices, entities)

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Ask about the first device or entity."""
        return await self._async_next()

    async def async_step_choose_device(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Record what to keep, then ask the next question."""
        if user_input is not None:
            question = self._questions.pop(0)
            self._answers[question] = keep = user_input[CONF_KEEP]
            self._automatic.pop(question, None)
            if user_input[CONF_SAME_FOR_THE_REST]:
                # A device of several setups gives none: the rest are asked, also
                # where a setup chosen before would have answered.
                setup = self._setups[question].get(keep)
                self._same_for_the_rest = setup
                # Chosen again for another ID, as a question asked again can be:
                # what the earlier choice kept is decided anew.
                for answered, chosen_for in list(self._automatic.items()):
                    if chosen_for != setup:
                        self._answers.pop(answered, None)
                        del self._automatic[answered]
                        self._questions.append(answered)
        return await self._async_next()

    async_step_choose_earlier_device = async_step_choose_device
    async_step_choose_entity = async_step_choose_device
    async_step_choose_earlier_entity = async_step_choose_device

    def _add_questions(self, devices: list[str], entities: list[list[str]]) -> None:
        """Add the questions not asked yet, the devices before the entities."""
        for question in (
            *(_Question("device", rest) for rest in devices),
            *(_Question("entity", rest, domain) for domain, rest in entities),
        ):
            if question not in self._asked:
                self._asked.add(question)
                self._questions.append(question)
        self._questions.sort(key=lambda question: question.kind != "device")

    @callback
    def _async_entry(self) -> HikvisionConfigEntry | None:
        """Return the entry, if it still has the ID its identities are made from."""
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        if entry is None or entry.unique_id is None:
            return None
        return entry

    async def _async_next(self) -> RepairsFlowResult:
        """Ask the next question that has a choice, or apply the answers.

        A loaded entry is unloaded first: the entities and devices replaced must
        not be in use, and if the unload fails nothing is changed, and the issue
        stays for after a restart. It is set up again once the answers are applied.
        """
        if (result := self._async_ask()) is not None:
            return result
        entry = self._async_entry()
        if TYPE_CHECKING:
            assert entry is not None
        if entry.state is ConfigEntryState.LOADED and self._async_changes(entry):
            try:
                unloaded = await self.hass.config_entries.async_unload(entry.entry_id)
            except OperationNotAllowed:
                return self.async_abort(reason="entry_busy")
            if not unloaded:
                return self.async_abort(reason="restart_required")
            # Set up again, unless removed meanwhile, or its setup would take an
            # entity another entry took meanwhile.
            if (result := self._async_ask()) is None:
                self._async_apply(entry)
            elif result.get("reason") == "unique_id_taken":
                return self.async_abort(
                    reason="unique_id_taken_stopped",
                    description_placeholders=result["description_placeholders"],
                )
            if self.hass.config_entries.async_get_entry(entry.entry_id) is not None:
                self.hass.config_entries.async_schedule_reload(entry.entry_id)
            if result is not None:
                return result
        elif entry.state in (
            ConfigEntryState.SETUP_IN_PROGRESS,
            ConfigEntryState.UNLOAD_IN_PROGRESS,
        ):
            return self.async_abort(reason="entry_busy")
        elif self._async_apply(entry) or (
            # Stopped by an earlier repair, until a conflict was resolved.
            entry.state is ConfigEntryState.NOT_LOADED and entry.disabled_by is None
        ):
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_create_entry(data={})

    @callback
    def _async_changes(self, entry: HikvisionConfigEntry) -> bool:
        """Return whether an answer replaces a device or an entity.

        Keeping the current ones only sets the links, which needs no unload. The
        answers were checked just before: each is the current one or an earlier copy.
        """
        device_id = str(entry.unique_id)
        dev_reg = dr.async_get(self.hass)
        ent_reg = er.async_get(self.hass)
        for question, keep in self._answers.items():
            if keep == LEAVE_UNCHANGED:
                # Changes nothing, as the keep helpers do with it.
                continue
            if question.kind == "device":
                current_device = dev_reg.async_get_device_by_identifier(
                    (DOMAIN, device_id + question.rest), entry.entry_id
                )
                if current_device is None or current_device.id != keep:
                    return True
                continue
            domain, rest = question.domain, question.rest
            unique_id = device_id + rest
            current = _async_current_entity(ent_reg, entry, domain, unique_id)
            if current is None and ent_reg.async_get_entity_id(
                domain, DOMAIN, unique_id
            ):
                # Another entry's: not replaced.
                continue
            if current is None or current.id != keep:
                return True
        return False

    @callback
    def _async_ask(self) -> RepairsFlowResult | None:
        """Return the next question that has a choice, or None once all are answered."""
        if (entry := self._async_entry()) is None:
            return self.async_abort(reason="entry_removed")
        if async_needs_a_restart(self.hass, entry):
            # Its entities are still running, and it cannot be reloaded: the issue
            # stays, for once Home Assistant has restarted.
            return self.async_abort(reason="restart_required")
        if not is_made_up_id(entry):
            # Its ID turned out to be its own, loaded or not: the copies are not
            # those of a made-up one.
            ir.async_delete_issue(self.hass, DOMAIN, self._issue_id)
            return self.async_abort(reason="already_finished")
        if (
            # Only a loaded one: a failed setup leaves its runtime data behind.
            entry.state is ConfigEntryState.LOADED
            and (data := getattr(entry, "runtime_data", None)) is not None
            and data.device_id != str(entry.unique_id)
        ):
            # A device that gives its own ID is set up: the questions wait for the
            # one of the made-up ID.
            return self.async_abort(reason="own_id_given")
        issue = ir.async_get(self.hass).async_get_issue(DOMAIN, self._issue_id)
        if issue is None:
            # Finished in another window.
            return self.async_abort(reason="already_finished")
        if TYPE_CHECKING:
            assert issue.data is not None
        # What the last setup found, also before a question is evaluated.
        self._stream_ids = stream_ids_of(issue.data)
        groups = _Groups.read(self.hass, entry, self._stream_ids)
        while True:
            while self._questions:
                if form := self._async_form(entry, groups, self._questions[0]):
                    return form
                self._questions.pop(0)
            # Finishing removes the issue: questions a setup added meanwhile are
            # asked too.
            issue = ir.async_get(self.hass).async_get_issue(DOMAIN, self._issue_id)
            if issue is None:
                # Finished in another window.
                return self.async_abort(reason="already_finished")
            if TYPE_CHECKING:
                assert issue.data is not None
            self._add_questions(*decode_ambiguous_identities(issue.data))
            if not self._questions:
                break
        for question in list(self._skipped):
            if form := self._async_form(entry, groups, question):
                self._questions.insert(0, question)
                return form
        # A chosen one removed meanwhile is asked again: no setup would ask again.
        for question, keep in list(self._answers.items()):
            if question.kind == "device":
                options, _, _ = self._async_device_choices(entry, groups, question.rest)
            else:
                options, _, _ = self._async_entity_choices(
                    entry, groups, question.domain, question.rest
                )
            # Not one left as it is, nor one with no copy left: it takes nothing.
            if (
                question.kind == "entity"
                and keep != LEAVE_UNCHANGED
                and options
                and (
                    taken := _async_taken_by_another_entry(
                        self.hass,
                        entry,
                        question.domain,
                        str(entry.unique_id) + question.rest,
                    )
                )
            ):
                return self.async_abort(
                    reason="unique_id_taken",
                    description_placeholders={"name": entry.title, "entity": taken},
                )
            # Asked again too when the copies changed, such as when a setup found
            # one under the ID the device gives now.
            offered = frozenset(option["value"] for option in options)
            if (keep in offered or keep == LEAVE_UNCHANGED) and offered == (
                self._offered.get(question, offered)
            ):
                continue
            del self._answers[question]
            # Not one "the same for the rest" gave any more.
            self._automatic.pop(question, None)
            # Asked: "the same for the rest" chose among the copies seen then.
            if form := self._async_form(
                entry, groups, question, same_for_the_rest=False
            ):
                self._questions.insert(0, question)
                return form
        return None

    @callback
    def _async_form(
        self,
        entry: HikvisionConfigEntry,
        groups: _Groups,
        question: _Question,
        *,
        same_for_the_rest: bool = True,
    ) -> RepairsFlowResult | None:
        """Return the form for a question, or None if there is nothing to choose.

        A sole copy is kept without asking, but for one under a derived ID the
        device does not give now: it may be another device's, so the user can
        leave it as it is.

        An entity whose unique ID another entry has cannot take it: the repair stops,
        and tells which entity to remove first. Its issue stays. Only when a copy
        would take it: not when there is none left, nor when the one asked about
        can be left as it is.
        """
        if question.kind == "device":
            options, current, placeholders = self._async_device_choices(
                entry, groups, question.rest
            )
            step_id = "choose_device" if current else "choose_earlier_device"
        else:
            options, current, placeholders = self._async_entity_choices(
                entry, groups, question.domain, question.rest
            )
            step_id = "choose_entity" if current else "choose_earlier_entity"
        self._offered[question] = frozenset(option["value"] for option in options)
        self._setups[question] = setups = self._async_setups(
            entry, groups, question, current
        )
        self._skipped.discard(question)
        same = [
            value
            for value, setup in setups.items()
            if same_for_the_rest and setup == self._same_for_the_rest
        ]
        uncertain = current is None and self._async_uncertain(groups, question)
        if (
            question.kind == "entity"
            and options
            and not uncertain
            and (
                taken := _async_taken_by_another_entry(
                    self.hass,
                    entry,
                    question.domain,
                    str(entry.unique_id) + question.rest,
                )
            )
        ):
            return self.async_abort(
                reason="unique_id_taken",
                description_placeholders={"name": entry.title, "entity": taken},
            )
        if (len(options) == 1 and not uncertain) or len(same) == 1:
            # Checked again before finishing, as an answer: a setup can add a copy.
            self._answers[question] = same[0] if same else options[0]["value"]
            if same and self._same_for_the_rest is not None:
                self._automatic[question] = self._same_for_the_rest
            return None
        if not options:
            self._skipped.add(question)
            return None
        if uncertain:
            options = [*options, SelectOptionDict(value=LEAVE_UNCHANGED, label="")]
        # Keeping the one set up now, the default, changes nothing.
        keep = (
            probatio.Required(CONF_KEEP, default=current)
            if current is not None
            else probatio.Required(CONF_KEEP)
        )
        return self.async_show_form(
            step_id=step_id,
            data_schema=probatio.Schema(
                {
                    keep: SelectSelector(
                        SelectSelectorConfig(
                            options=options,
                            mode=SelectSelectorMode.LIST,
                            translation_key=CONF_KEEP,
                        )
                    ),
                    probatio.Optional(CONF_SAME_FOR_THE_REST, default=False): bool,
                }
            ),
            description_placeholders={"name": entry.title, **placeholders},
        )

    @callback
    def _async_setups(
        self,
        entry: HikvisionConfigEntry,
        groups: _Groups,
        question: _Question,
        current: str | None,
    ) -> dict[str, str]:
        """Return the ID each copy offered for a question is under."""
        if question.kind == "device":
            prefixes: dict[str, set[str]] = {}
            for device, (_, identifier) in groups.devices.get(question.rest, []):
                # All it holds: the groups give one of them.
                prefixes.setdefault(device.id, {identifier.partition("_")[0]}).update(
                    other.partition("_")[0]
                    for domain, other in device.identifiers
                    if domain == DOMAIN
                )
            # A device that holds identifiers of several setups is of none of them.
            setups = {
                device_id: next(iter(ids))
                for device_id, ids in prefixes.items()
                if len(ids) == 1
            }
        else:
            setups = {
                entity.id: entity.unique_id.partition("_")[0]
                for entity in groups.entities.get((question.domain, question.rest), [])
            }
        if current is not None and not (
            question.kind == "device" and self._of_several_setups(entry, current)
        ):
            setups[current] = str(entry.unique_id)
        return setups

    @callback
    def _of_several_setups(self, entry: HikvisionConfigEntry, device_id: str) -> bool:
        """Return whether the current device also holds identifiers of other setups.

        As one that took over a copy holding several: it is of none of them.
        """
        device = dr.async_get(self.hass).async_get(device_id)
        return isinstance(device, dr.DeviceEntry) and bool(
            {
                identifier.partition("_")[0]
                for domain, identifier in device.identifiers
                if domain == DOMAIN
            }
            - {str(entry.unique_id).partition("_")[0]}
        )

    @callback
    def _async_uncertain(self, groups: _Groups, question: _Question) -> bool:
        """Return whether copies are under a derived ID the device does not give now."""
        not_given = set(self._stream_ids[1:])
        prefixes = (
            {
                identifier.partition("_")[0]
                for _, (_, identifier) in groups.devices.get(question.rest, [])
            }
            if question.kind == "device"
            else {
                entity.unique_id.partition("_")[0]
                for entity in groups.entities.get((question.domain, question.rest), [])
            }
        )
        return bool(prefixes & not_given)

    @callback
    def _async_device_choices(
        self, entry: HikvisionConfigEntry, groups: _Groups, rest: str
    ) -> tuple[list[SelectOptionDict], str | None, dict[str, str]]:
        """Return the devices to choose from, the current one, and placeholders."""
        device_id = str(entry.unique_id)
        choices = [device for device, _ in groups.devices.get(rest, [])]
        current = dr.async_get(self.hass).async_get_device_by_identifier(
            (DOMAIN, device_id + rest), entry.entry_id
        )
        if current is not None:
            choices.append(current)
        labels = _device_labels(self.hass, choices)
        return (
            [
                SelectOptionDict(value=device.id, label=labels[device.id])
                for device in choices
            ],
            current.id if current is not None else None,
            {
                "device": labels[choices[0].id] if choices else "",
                "current": labels[current.id] if current is not None else "",
            },
        )

    @callback
    def _async_entity_choices(
        self, entry: HikvisionConfigEntry, groups: _Groups, domain: str, rest: str
    ) -> tuple[list[SelectOptionDict], str | None, dict[str, str]]:
        """Return the entities to choose from, the current one, and placeholders."""
        device_id = str(entry.unique_id)
        ent_reg = er.async_get(self.hass)
        choices = list(groups.entities.get((domain, rest), []))
        current = _async_current_entity(ent_reg, entry, domain, device_id + rest)
        if current is not None:
            choices.append(current)
        # By registry ID, which a rename while the repair is open does not change.
        return (
            [
                SelectOptionDict(value=entity.id, label=_entity_label(entity))
                for entity in choices
            ],
            current.id if current is not None else None,
            {
                "entity": _entity_label(choices[0]) if choices else "",
                "current": _entity_label(current) if current is not None else "",
            },
        )

    @callback
    def _async_apply(self, entry: HikvisionConfigEntry) -> bool:
        """Apply the answers, the devices first; return whether anything changed."""
        changed = False
        groups = _Groups.read(self.hass, entry, self._stream_ids)
        for question, keep in self._answers.items():
            if question.kind == "device":
                changed |= self._async_keep_device(entry, groups, question.rest, keep)
        # The entities offered as they are now: the devices removed moved them, and
        # they are moved from where they are now, as their devices disable them.
        # By registry ID, not grouped again: a device kept can change what an
        # entity counts as, and the one chosen must still be found.
        ent_reg = er.async_get(self.hass)
        groups = _Groups(
            groups.devices,
            {
                key: [
                    now
                    for entity in entities
                    if (now := ent_reg.entities.get_entry(entity.id)) is not None
                ]
                for key, entities in groups.entities.items()
            },
        )
        for question, keep in self._answers.items():
            if question.kind == "entity":
                changed |= self._async_keep_entity(
                    entry, groups, question.domain, question.rest, keep
                )
        # Even when the current ones are kept: what the setup kept by itself may be
        # on a copy the user is now told to delete.
        async_link_to_kept_devices(
            self.hass, entry, str(entry.unique_id), self._stream_ids
        )
        # No platforms move the entities now: those it kept disabled for a move go
        # back to their device. A reload's setup does the same again.
        async_restore_device_disabled(self.hass, entry)
        # The copies not kept are not asked about again.
        declined = {
            declined_copy(offered, question.rest if question.kind == "device" else "")
            for question, keep in self._answers.items()
            for offered in self._offered.get(question, ())
            if offered != keep
        }
        if declined - set(entry.data.get(CONF_DECLINED, ())):
            self.hass.config_entries.async_update_entry(
                entry,
                data={
                    **entry.data,
                    CONF_DECLINED: sorted(
                        declined | set(entry.data.get(CONF_DECLINED, ()))
                    ),
                },
            )
        return changed

    @callback
    def _async_keep_device(
        self,
        entry: HikvisionConfigEntry,
        groups: _Groups,
        rest: str,
        keep: str,
    ) -> bool:
        """Give the chosen device the identifier of the entry's ID."""
        device_id = str(entry.unique_id)
        new_identifier = (DOMAIN, device_id + rest)
        dev_reg = dr.async_get(self.hass)
        current = dev_reg.async_get_device_by_identifier(new_identifier, entry.entry_id)
        if keep == LEAVE_UNCHANGED or (current is not None and current.id == keep):
            return False
        earlier = {
            device.id: (device, old_identifier)
            for device, old_identifier in groups.devices.get(rest, [])
        }
        device, old_identifier = earlier[keep]
        if current is not None:
            if linked_through(dev_reg, device, {current.id}):
                # Linked through it, directly or not, as one of its channels: the
                # channels it stays the device of are linked through the kept one, a
                # loop otherwise.
                dev_reg.async_update_device(device.id, via_device_id=None)
            identifiers = set(current.identifiers) - {new_identifier}
            # Relinked before it is removed, which would remove its entities: all
            # of them if it goes, only this identity's if it stays.
            stays = bool(identifiers or current.connections)
            self._async_relink_entities(
                entry, current, device, rest, identifiers, stays
            )
            self._async_relink_channels(
                entry, current, device, rest, identifiers, stays
            )
            if stays:
                dev_reg.async_update_device(current.id, new_identifiers=identifiers)
            else:
                dev_reg.async_remove_device(current.id)
            if not rest and device.model != current.model:
                # What the linking pass tells an NVR by: an earlier copy that was
                # also a channel can be registered as one, until the reload's setup.
                dev_reg.async_update_device(device.id, model=current.model)
        async_move_device(self.hass, device, old_identifier, new_identifier)
        return True

    @callback
    def _async_relink_entities(
        self,
        entry: HikvisionConfigEntry,
        current: dr.DeviceEntry,
        kept: dr.DeviceEntry,
        rest: str,
        identifiers: set[tuple[str, str]],
        stays: bool,
    ) -> None:
        """Move the entities of the replaced device to the kept one.

        All of them if the replaced device goes. If it stays, as the device of other
        identities, only this identity's: not the entities of the channels, nor of
        the other recorders, it stays the device of.
        """
        device_id = str(entry.unique_id)
        recorders = _other_recorders(entry, identifiers)
        channels = {
            identifier.removeprefix(device_id)
            for domain, identifier in identifiers
            if domain == DOMAIN
            and identifier.startswith(f"{device_id}_")
            and identifier not in recorders
        }
        ent_reg = er.async_get(self.hass)
        for entity in er.async_entries_for_device(
            ent_reg, current.id, include_disabled_entities=True
        ):
            if not stays or (
                entity.config_entry_id == entry.entry_id
                and _belongs_to(entity, device_id, rest, channels, recorders)
            ):
                async_link_entity(self.hass, entry, entity, kept.id)

    @callback
    def _async_relink_channels(
        self,
        entry: HikvisionConfigEntry,
        current: dr.DeviceEntry,
        kept: dr.DeviceEntry,
        rest: str,
        identifiers: set[tuple[str, str]],
        stays: bool,
    ) -> None:
        """Link the devices linked through the replaced one through the kept one.

        As they are linked now: an earlier answer can have moved or left some of
        them, as when a device was both a channel and the recorder. Never the kept
        one itself, which a device cannot be linked through. If the replaced device
        stays, only when it is no longer the recorder: replaced as a channel, it
        stays the device its sibling channels are on; staying another recorder's,
        it keeps that one's channels.
        """
        recorders = _other_recorders(entry, identifiers)
        dev_reg = dr.async_get(self.hass)
        for other in [
            linked for linked in dev_reg.devices if linked.via_device_id == current.id
        ]:
            if other.id != kept.id and (
                not stays
                or (
                    not rest
                    and other.config_entry_id == entry.entry_id
                    and not _of_any(other, recorders)
                )
            ):
                dev_reg.async_update_device(other.id, via_device_id=kept.id)

    @callback
    def _async_keep_entity(
        self,
        entry: HikvisionConfigEntry,
        groups: _Groups,
        domain: str,
        rest: str,
        keep: str,
    ) -> bool:
        """Give the chosen entity, by registry ID, the unique ID of the entry's ID.

        The entity that has it now is removed. The chosen one takes its device too:
        a reload does not move an entity the camera no longer has.
        """
        device_id = str(entry.unique_id)
        new_unique_id = device_id + rest
        ent_reg = er.async_get(self.hass)
        if (
            current_id := ent_reg.async_get_entity_id(domain, DOMAIN, new_unique_id)
        ) is not None and _async_current_entity(
            ent_reg, entry, domain, new_unique_id
        ) is None:
            # Another entry's: not this camera's to replace.
            return False
        current = ent_reg.async_get(current_id) if current_id is not None else None
        if keep == LEAVE_UNCHANGED or (current is not None and current.id == keep):
            return False
        earlier = {
            entity.id: entity for entity in groups.entities.get((domain, rest), [])
        }
        if keep not in earlier:
            # Removed meanwhile: the current one stays, rather than none.
            return False
        if current is not None:
            ent_reg.async_remove(current.entity_id)
            async_link_entity(
                self.hass, entry, earlier[keep], current.device_id, new_unique_id
            )
        else:
            ent_reg.async_update_entity(
                earlier[keep].entity_id, new_unique_id=new_unique_id
            )
        return True


@callback
def _async_current_entity(
    ent_reg: er.EntityRegistry, entry: HikvisionConfigEntry, domain: str, unique_id: str
) -> er.RegistryEntry | None:
    """Return the entry's entity with this unique ID, if it has one."""
    if (entity_id := ent_reg.async_get_entity_id(domain, DOMAIN, unique_id)) is None:
        return None
    entity = ent_reg.async_get(entity_id)
    if entity is None or entity.config_entry_id != entry.entry_id:
        return None
    return entity


@callback
def _async_taken_by_another_entry(
    hass: HomeAssistant, entry: HikvisionConfigEntry, domain: str, unique_id: str
) -> str | None:
    """Return the entity ID of another entry's entity with this unique ID, if any."""
    ent_reg = er.async_get(hass)
    if (entity_id := ent_reg.async_get_entity_id(domain, DOMAIN, unique_id)) is None:
        return None
    if _async_current_entity(ent_reg, entry, domain, unique_id) is not None:
        return None
    return entity_id


def _entity_label(entity: er.RegistryEntry) -> str:
    """Return how an entity is shown to choose it: its name and entity ID."""
    if name := entity.name or entity.original_name:
        return f"{name} ({entity.entity_id})"
    return entity.entity_id


def _other_recorders(
    entry: HikvisionConfigEntry, identifiers: set[tuple[str, str]]
) -> set[str]:
    """Return the other recorders a replaced device stays the device of.

    Also one whose complete ID starts with the entry's, as a device's own the entry
    recorded, or any but a channel's: "_<digits>" after the entry's ID.
    """
    device_id = str(entry.unique_id)
    own_ids = own_ids_of(entry)
    return {
        identifier
        for domain, identifier in identifiers
        if domain == DOMAIN
        and (
            not identifier.startswith(f"{device_id}_")
            or identifier in own_ids
            or not re.fullmatch(r"_\d+", identifier.removeprefix(device_id))
        )
    }


def _of_any(device: dr.DeviceEntry, recorders: set[str]) -> bool:
    """Return whether a device is a channel of one of these recorders."""
    return any(
        domain == DOMAIN and identifier.startswith(f"{recorder}_")
        for domain, identifier in device.identifiers
        for recorder in recorders
    )


def _belongs_to(
    entity: er.RegistryEntry,
    device_id: str,
    rest: str,
    channels: set[str],
    recorders: set[str],
) -> bool:
    """Return whether an entity on a device that stays is the replaced one's.

    For a channel, only the entities that name it. For the NVR, the others but
    those of the channels the device stays: also those of a channel no longer
    reported, which have no device of their own. Not those of another recorder it
    stays the device of, also one whose ID starts with this one's.
    """
    if rest:
        return names_channel(entity.unique_id, device_id, {rest})
    return (
        (entity.unique_id == device_id or entity.unique_id.startswith(f"{device_id}_"))
        and not names_channel(entity.unique_id, device_id, channels)
        and not any(
            entity.unique_id == recorder or entity.unique_id.startswith(f"{recorder}_")
            for recorder in recorders
        )
    )


def _device_labels(
    hass: HomeAssistant, devices: list[dr.DeviceEntry]
) -> dict[str, str]:
    """Return how each device is shown to choose it, by device ID.

    Its name and area; copies often share both, so the start of the ID is added.
    """
    area_reg = ar.async_get(hass)
    labels: dict[str, str] = {}
    for device in devices:
        label = device.name_by_user or device.name or device.id
        if device.area_id and (area := area_reg.async_get_area(device.area_id)):
            label = f"{label} ({area.name})"
        labels[device.id] = label
    counts = Counter(labels.values())
    return {
        device_id: f"{label} [{device_id[:8]}]" if counts[label] > 1 else label
        for device_id, label in labels.items()
    }


class UnconfirmedIdRepairFlow(RepairsFlow):
    """Confirm the device is the one the entry was set up for, and set it up."""

    def __init__(self, entry_id: str, shown: object) -> None:
        """Initialize the flow with the derived ID the issue was for, if any."""
        self._entry_id = entry_id
        self._shown = shown

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Ask for the confirmation."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Record that the entry's ID was made up, and set the entry up again."""
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        if entry is None:
            return self.async_abort(reason="entry_removed")
        if user_input is None:
            return self.async_show_form(
                step_id="confirm", description_placeholders={"name": entry.title}
            )
        # Not while a setup runs: one that is connecting can still find out where
        # the ID comes from, which the confirmation would overwrite.
        async with entry.setup_lock:
            if self.hass.config_entries.async_get_entry(self._entry_id) is not entry:
                return self.async_abort(reason="entry_removed")
            issue_id = unconfirmed_id_issue_id(entry.entry_id)
            if (
                issue := ir.async_get(self.hass).async_get_issue(DOMAIN, issue_id)
            ) is None:
                # A setup found nothing to confirm while the form was open, as when
                # it recorded where the ID came from.
                return self.async_abort(reason="already_finished")
            # The derived ID the device gave, if it was one: checked again later.
            if TYPE_CHECKING:
                assert issue.data is not None
            confirmed = issue.data[CONF_CONFIRMED_ID]
            if confirmed != self._shown:
                # A setup found another device than the one the form was for.
                self._shown = confirmed
                return self.async_show_form(
                    step_id="confirm",
                    description_placeholders={"name": entry.title},
                    errors={"base": "device_changed"},
                )
            if entry.data.get(CONF_RANDOM_ID) is False:
                # Its own, as a reauthentication found out meanwhile: it leaves the
                # issue. One recorded as made up can still be asked about the
                # stable ID it gives.
                ir.async_delete_issue(
                    self.hass, DOMAIN, unconfirmed_id_issue_id(entry.entry_id)
                )
                return self.async_abort(reason="already_finished")
            self.hass.config_entries.async_update_entry(
                entry,
                # The next setup records the stable ID the device gives now.
                data={
                    **{k: v for k, v in entry.data.items() if k != CONF_STABLE_ID},
                    CONF_RANDOM_ID: True,
                    CONF_CONFIRMED_ID: confirmed,
                },
            )
        self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_create_entry(data={})


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None
) -> RepairsFlow:
    """Create the flow of a repair issue."""
    if TYPE_CHECKING:
        assert data is not None
    if issue_id == unconfirmed_id_issue_id(str(data[ISSUE_ENTRY_ID])):
        return UnconfirmedIdRepairFlow(
            str(data[ISSUE_ENTRY_ID]), data[CONF_CONFIRMED_ID]
        )
    devices, entities = decode_ambiguous_identities(data)
    return AmbiguousIdentitiesRepairFlow(
        issue_id, data[ISSUE_ENTRY_ID], devices, entities, stream_ids_of(data)
    )
