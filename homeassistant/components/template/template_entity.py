"""TemplateEntity utility class."""

from collections.abc import Callable, Mapping
import contextlib
import logging
from typing import Any, cast, override

import probatio
from propcache.api import under_cached_property

from homeassistant.components.blueprint import CONF_USE_BLUEPRINT
from homeassistant.const import (
    CONF_ICON,
    CONF_NAME,
    CONF_PATH,
    CONF_VARIABLES,
    STATE_UNKNOWN,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
    validate_state,
)
from homeassistant.exceptions import TemplateError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.entity import async_generate_entity_id
from homeassistant.helpers.event import (
    TrackTemplate,
    TrackTemplateResult,
    TrackTemplateResultInfo,
    async_track_template_result,
)
from homeassistant.helpers.script_variables import ScriptVariables
from homeassistant.helpers.start import async_at_start
from homeassistant.helpers.template import (
    Template,
    TemplateStateFromEntityId,
    result_as_boolean,
)
from homeassistant.helpers.typing import ConfigType

from .const import CONF_ATTRIBUTES, CONF_AVAILABILITY, CONF_PICTURE
from .entity import AbstractTemplateEntity
from .validators import log_validation_result_error, validate_attributes

_LOGGER = logging.getLogger(__name__)


class _TemplateAttribute:
    """Attribute value linked to template result."""

    def __init__(
        self,
        entity: AbstractTemplateEntity,
        attribute: str,
        template: Template,
        validator: Callable[[Any], Any] | None = None,
        on_update: Callable[[Any], None] | None = None,
        none_on_template_error: bool | None = False,
    ) -> None:
        """Template attribute."""
        self._entity = entity
        self._attribute = attribute
        self.template = template
        self.validator = validator
        self.on_update = on_update
        self.async_update = None
        self.none_on_template_error = none_on_template_error

    @callback
    def async_setup(self) -> None:
        """Config update path for the attribute."""
        if self.on_update:
            return

        if not hasattr(self._entity, self._attribute):
            raise AttributeError(f"Attribute '{self._attribute}' does not exist.")

        self.on_update = self._default_update

    @callback
    def _default_update(self, result: str | TemplateError) -> None:
        attr_result = None if isinstance(result, TemplateError) else result
        setattr(self._entity, self._attribute, attr_result)

    @callback
    def handle_result(
        self,
        event: Event[EventStateChangedData] | None,
        template: Template,
        last_result: str | TemplateError | None,
        result: str | TemplateError,
    ) -> None:
        """Handle a template result event callback."""
        if isinstance(result, TemplateError):
            _LOGGER.error(
                (
                    "TemplateError('%s') "
                    "while processing template '%s' "
                    "for attribute '%s' in entity '%s'"
                ),
                result,
                self.template,
                self._attribute,
                self._entity.entity_id,
            )
            if self.none_on_template_error:
                self._default_update(result)
            else:
                assert self.on_update
                self.on_update(result)
            return

        if not self.validator:
            assert self.on_update
            self.on_update(result)
            return

        try:
            validated = self.validator(result)
        except probatio.Invalid as ex:
            log_validation_result_error(
                self._entity, self._attribute, result, ex.msg, template=self.template
            )
            assert self.on_update
            self.on_update(None)
            return

        assert self.on_update
        self.on_update(validated)
        return


class TemplateEntity(AbstractTemplateEntity):
    """Entity that uses templates to calculate attributes."""

    _attr_available = True
    _attr_entity_picture = None
    _attr_icon = None

    def __init__(
        self,
        hass: HomeAssistant,
        config: ConfigType,
        unique_id: str | None,
    ) -> None:
        """Template Entity."""
        AbstractTemplateEntity.__init__(self, hass, config)
        self._template_attrs: dict[Template, list[_TemplateAttribute]] = {}
        self._template_attr_order: dict[_TemplateAttribute, int] = {}
        self._template_result_info: TrackTemplateResultInfo | None = None
        self._self_ref_update_count = 0
        self._writing_render_state = False
        self._render_states: list[State] = []
        self._attr_unique_id = unique_id
        self._preview_callback: (
            Callable[
                [
                    str | None,
                    dict[str, Any] | None,
                    dict[str, bool | set[str]] | None,
                    str | None,
                ],
                None,
            ]
            | None
        ) = None
        self._run_variables: ScriptVariables | dict
        self._availability_template = config.get(CONF_AVAILABILITY)
        self._run_variables = config.get(CONF_VARIABLES, {})
        self._blueprint_inputs = config.get("raw_blueprint_inputs")

        class DummyState(State):
            """None-state for template entities not yet added to the state machine."""

            def __init__(self) -> None:
                """Initialize a new state."""
                super().__init__("unknown.unknown", STATE_UNKNOWN)
                self.entity_id = None  # type: ignore[assignment]

            @under_cached_property
            @override
            def name(self) -> str:
                """Name of this state."""
                return "<None>"

        # Render the current variables and add a dummy this variable to them.
        variables = (
            self._run_variables
            if isinstance(self._run_variables, dict)
            else self._run_variables.async_render(self.hass, {})
        )
        variables = {"this": DummyState(), **variables}

        self.add_template(
            CONF_AVAILABILITY, "_attr_available", on_update=self._update_available
        )

        # Render name, icon, and picture early. name is
        # rendered early because it influences the
        # entity_id. icon and picture are rendered early
        # to ensure they are populated even
        # if the entity renders unavailable.
        self._attr_name = None
        for option, attribute, validator in (
            (CONF_ICON, "_attr_icon", probatio.Or(cv.whitespace, cv.icon)),
            (CONF_PICTURE, "_attr_entity_picture", cv.string),
            (CONF_NAME, "_attr_name", cv.string),
        ):
            if template := self.add_template(
                option, attribute, validator, add_if_static=option != CONF_NAME
            ):
                with contextlib.suppress(TemplateError):
                    setattr(
                        self,
                        attribute,
                        template.async_render(variables=variables, parse_result=False),
                    )

    @callback
    def _update_available(self, result: str | TemplateError) -> None:
        if isinstance(result, TemplateError):
            self._attr_available = True
            return

        self._attr_available = result_as_boolean(result)

    @callback
    def _update_state(self, result: str | TemplateError) -> None:
        if self._availability_template:
            return

        self._attr_available = not isinstance(result, TemplateError)

    @callback
    def _add_attribute_template(
        self, attribute_key: str, attribute_template: Template
    ) -> None:
        """Create a template tracker for the attribute."""

        def _update_attribute(result: str | TemplateError) -> None:
            attr_result = None if isinstance(result, TemplateError) else result
            self._attr_extra_state_attributes[attribute_key] = attr_result

        self.add_template_attribute(
            attribute_key, attribute_template, None, _update_attribute
        )

    @property
    @override
    def referenced_blueprint(self) -> str | None:
        """Return referenced blueprint or None."""
        if self._blueprint_inputs is None:
            return None
        return cast(str, self._blueprint_inputs[CONF_USE_BLUEPRINT][CONF_PATH])

    def _get_this_variable(self) -> TemplateStateFromEntityId:
        """Create a this variable for the entity."""
        entity_id = self.entity_id
        if self._preview_callback:
            # During config flow, the registry entry and
            # entity_id will be None. In this scenario,
            # a temporary entity_id is created.
            # During option flow, the preview entity_id
            # will be None, however the registry entry
            # will contain the target entity_id.
            if self.registry_entry:
                entity_id = self.registry_entry.entity_id
            else:
                entity_id = async_generate_entity_id(
                    self._entity_id_format, self._attr_name or "preview", hass=self.hass
                )

        return TemplateStateFromEntityId(self.hass, entity_id)

    @callback
    @override
    def _render_script_variables(self) -> dict[str, Any]:
        """Render configured variables."""
        if isinstance(self._run_variables, dict):
            return self._run_variables

        return self._run_variables.async_render(
            self.hass, {"this": self._get_this_variable()}
        )

    @override
    def setup_state_template(
        self,
        attribute: str,
        validator: Callable[[Any], Any] | None = None,
        on_update: Callable[[Any], None] | None = None,
    ) -> None:
        """Set up a template that manages the main state of the entity.

        Requires _state_option to be set on the inheriting
        class. _state_option represents the configuration
        option that derives the state. E.g. Template weather
        entities main state option is 'condition', where
        switch is 'state'.
        """

        @callback
        def _update_state(result: Any) -> None:
            if isinstance(result, TemplateError):
                setattr(self, attribute, None)
                if self._availability_template:
                    return

                self._attr_available = False
                return

            # Recover from template errors if they happened before.
            if not self._availability_template and not self._attr_available:
                self._attr_available = True

            state = validator(result) if validator else result

            if on_update:
                on_update(state)
            else:
                setattr(self, attribute, state)

        if self._state_option is None:
            raise NotImplementedError(
                f"{self.__class__.__name__} does not implement"
                " '_state_option' for 'setup_state_template'."
            )

        self.add_template(
            self._state_option,
            attribute,
            on_update=_update_state,
            none_on_template_error=False,
        )

    @override
    def setup_template(
        self,
        option: str,
        attribute: str,
        validator: Callable[[Any], Any] | None = None,
        on_update: Callable[[Any], None] | None = None,
        render_complex: bool = False,
        none_on_template_error: bool = True,
    ):
        """Set up a template that manages any property or attribute of the entity.

        Parameters
        ----------
        option
            The configuration key provided by ConfigFlow or the yaml option
        attribute
            The name of the attribute to link to. This attribute must exist
            unless a custom on_update method is supplied.
        validator:
            Optional function that validates the rendered result.
        on_update:
            Called to store the template result rather than storing it
            the supplied attribute. Passed the result of the validator.
        render_complex (default=False):
            This signals trigger based template entities to render the template
            as a complex result. State based template entities always render
            complex results.
        none_on_template_error (default=True)
            If set to false, template errors will be supplied in the result to
            on_update.
        """
        self.add_template(
            option, attribute, validator, on_update, none_on_template_error
        )

    def add_template_attribute(
        self,
        attribute: str,
        template: Template,
        validator: Callable[[Any], Any] | None = None,
        on_update: Callable[[Any], None] | None = None,
        none_on_template_error: bool = False,
    ) -> None:
        """Call in the constructor to add a template linked to a attribute.

        Parameters
        ----------
        attribute
            The name of the attribute to link to. This attribute must exist
            unless a custom on_update method is supplied.
        template
            The template to calculate.
        validator
            Validator function to parse the result and ensure it's valid.
        on_update
            Called to store the template result rather than storing it
            the supplied attribute. Passed the result of the validator, or None
            if the template or validator resulted in an error.
        none_on_template_error
            If True, the attribute will be set to None if the template errors.

        """
        if self.hass is None:
            raise ValueError("hass cannot be None")
        if template.hass is None:
            raise ValueError("template.hass cannot be None")
        template_attribute = _TemplateAttribute(
            self, attribute, template, validator, on_update, none_on_template_error
        )
        self._template_attrs.setdefault(template, [])
        self._template_attrs[template].append(template_attribute)
        self._template_attr_order[template_attribute] = len(self._template_attr_order)

    @callback
    def _handle_results(
        self,
        event: Event[EventStateChangedData] | None,
        updates: list[TrackTemplateResult],
    ) -> None:
        """Call back the results to the attributes."""
        if event:
            self.async_set_context(event.context)

        entity_id = event and event.data["entity_id"]

        if event and entity_id == self.entity_id:
            new_state = event.data["new_state"]
            # Only count states written by a render, rate limited renders run later
            if self._writing_render_state:
                self._add_render_state(new_state)
                self._self_ref_update_count += 1
            elif any(new_state is state for state in self._render_states):
                self._self_ref_update_count += 1
            else:
                self._self_ref_update_count = 1
        else:
            self._self_ref_update_count = 0

        if self._self_ref_update_count > len(self._template_attrs):
            for update in updates:
                _LOGGER.warning(
                    (
                        "Template loop detected while processing event: %s, skipping"
                        " template render for Template[%s]"
                    ),
                    event,
                    update.template.template,
                )
            return

        errors = []
        # Apply in setup order, equal templates share a result but may depend on
        # attributes set up between them
        for result, template_attr in sorted(
            (
                (update, template_attr)
                for update in updates
                for template_attr in self._template_attrs[update.template]
            ),
            key=lambda item: self._template_attr_order[item[1]],
        ):
            template_attr.handle_result(
                event, result.template, result.last_result, result.result
            )
            if isinstance(result.result, TemplateError):
                errors.append(result.result)
        self._async_render_complete()

        if not self._preview_callback:
            self._async_write_render_state()
            return

        if errors:
            self._preview_callback(None, None, None, str(errors[-1]))
            return

        self._async_preview_update()

    @callback
    def _async_write_render_state(self) -> None:
        """Write a state resulting from a template render.

        Use this instead of async_write_ha_state for any write caused by a
        render, including deferred ones like delays, otherwise loops through
        that write are treated as external updates and not detected.
        """
        # Outside of an event dispatch, the bus delivers our own state change
        # synchronously during this write, before the new state can be recorded
        writing_render_state = self._writing_render_state
        self._writing_render_state = True
        try:
            self.async_write_ha_state()
        finally:
            self._writing_render_state = writing_render_state
        self._add_render_state(self.hass.states.get(self.entity_id))

    @callback
    def _add_render_state(self, state: State | None) -> None:
        """Remember a state written by a render for loop detection."""
        if state is None or any(state is known for known in self._render_states):
            return
        self._render_states.append(state)
        # A loop is stopped after this many renders, older states can't be pending
        del self._render_states[: -(len(self._template_attrs) + 1)]

    @callback
    def _async_preview_update(self) -> None:
        """Send an updated state to the preview callback."""
        if not self._preview_callback:
            return

        if not self._template_result_info:
            self._preview_callback(None, None, None, "Preview not ready")
            return

        try:
            calculated_state = self._async_calculate_state()
            validate_state(calculated_state.state)
        except Exception as err:  # noqa: BLE001
            self._preview_callback(None, None, None, str(err))
        else:
            self._preview_callback(
                calculated_state.state,
                calculated_state.attributes,
                self._template_result_info.listeners,
                None,
            )

    @callback
    def _async_template_startup(
        self,
        _hass: HomeAssistant | None,
        log_fn: Callable[[int, str], None] | None = None,
    ) -> None:
        template_var_tups: list[TrackTemplate] = []
        has_availability_template = False

        variables = {
            "this": self._get_this_variable(),
            **self._render_script_variables(),
        }

        for template, attributes in self._template_attrs.items():
            template_var_tup = TrackTemplate(template, variables)
            is_availability_template = False
            for attribute in attributes:
                if attribute._attribute == "_attr_available":  # noqa: SLF001
                    has_availability_template = True
                    is_availability_template = True
                attribute.async_setup()
            # Insert the availability template first in the list
            if is_availability_template:
                template_var_tups.insert(0, template_var_tup)
            else:
                template_var_tups.append(template_var_tup)

        result_info = async_track_template_result(
            self.hass,
            template_var_tups,
            self._handle_results,
            log_fn=log_fn,
            has_super_template=has_availability_template,
        )
        self._template_result_info = result_info
        # Started again on entity_id changes, register the cleanup only once
        if self._async_remove_template_result_info not in (self._on_remove or ()):
            self.async_on_remove(self._async_remove_template_result_info)
        result_info.async_refresh()

    @callback
    def _async_remove_template_result_info(self) -> None:
        """Stop tracking the templates."""
        if self._template_result_info is not None:
            self._template_result_info.async_remove()

    @callback
    def _async_setup_templates(self) -> None:
        """Set up templates."""

        # Handle attributes as a dictionary.
        if self._attribute_templates is not None:
            for key, value in self._attribute_templates.items():
                self._add_attribute_template(key, value)

        # Handle attributes as a template.
        elif (template := self._attributes_template) is not None:

            def _update_attributes(result: dict | TemplateError) -> None:
                if isinstance(result, TemplateError):
                    self._attr_extra_state_attributes = {}
                    return

                try:
                    self._attr_extra_state_attributes = probatio.All(
                        dict,
                        validate_attributes(self.entity_id, self._blocked_attributes),
                    )(result)
                except probatio.Invalid as err:
                    log_validation_result_error(
                        self, CONF_ATTRIBUTES, result, err.msg, template=template
                    )
                    self._attr_extra_state_attributes = {}

            self.add_template_attribute(
                CONF_ATTRIBUTES, template, on_update=_update_attributes
            )

        # Iterate all dynamic templates and add listeners.
        for entity_template in self._templates.values():
            self.add_template_attribute(
                entity_template.attribute,
                entity_template.template,
                entity_template.validator,
                entity_template.on_update,
                entity_template.none_on_template_error,
            )

    @callback
    def async_start_preview(
        self,
        preview_callback: Callable[
            [
                str | None,
                Mapping[str, Any] | None,
                dict[str, bool | set[str]] | None,
                str | None,
            ],
            None,
        ],
    ) -> CALLBACK_TYPE:
        """Render a preview."""

        def suppress_preview_errors(level: int, msg: str) -> None:
            """Suppress redundant template render errors.

            Preview entities render templates at least 3 times before the preview entity
            is created. If template contains an error,
            each render will produce an error.
            Instead of overwhelming the client with errors, suppress them and raise
            a single error through the self._handle_results method.
            """

        self._preview_callback = preview_callback
        self._async_setup_templates()
        try:
            self._async_template_startup(None, suppress_preview_errors)
        except Exception as err:  # noqa: BLE001
            preview_callback(None, None, None, str(err))
        return self._call_on_remove_callbacks

    @override
    def restore_attribute(self, conf_attr: str, attr: str, restored_value: Any) -> None:
        """Restore an attribute from the last value."""
        setattr(self, attr, restored_value)

    @override
    async def async_added_to_hass(self) -> None:
        """Run when entity about to be added to hass."""
        await super().async_added_to_hass()

        # Restore first so the rendered templates win
        await self.async_restore_last_state()

        self._async_setup_templates()

        if not self.hass.is_running:
            async_at_start(self.hass, self._async_template_startup)
            return

        # Render after the restored state is written so `this` sees it, as on startup
        handle = self.hass.loop.call_soon(self._async_template_startup, None)
        self.async_on_remove(handle.cancel)

    @callback
    @override
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Re-track the templates, `this` was bound to the old entity_id.

        The state is written first, `this.state` must exist when rendering.
        """
        super().async_entity_id_changed(old_entity_id)
        self.async_write_ha_state()
        if self._template_result_info is None:
            # Not started yet, the startup will use the new entity_id
            return
        self._template_result_info.async_remove()
        self._async_template_startup(None)

    async def async_update(self) -> None:
        """Call for forced update."""
        if self._template_result_info is None:
            # Not started yet, the templates render once started
            return
        self._template_result_info.async_refresh()
