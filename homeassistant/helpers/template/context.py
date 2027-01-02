"""Template context management for Home Assistant."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from contextvars import ContextVar
from types import TracebackType
from typing import Any, override

import jinja2

# Context variable for template string tracking
template_cv: ContextVar[tuple[str, str] | None] = ContextVar(
    "template_cv", default=None
)

entity_filter_cv: ContextVar[Callable[[str], bool] | None] = ContextVar(
    "entity_filter_cv", default=None
)


class TemplateContextManager(AbstractContextManager):
    """Context manager to store template being parsed or rendered in a ContextVar."""

    def set_template(self, template_str: str, action: str) -> None:
        """Store template being parsed/rendered to aid error handling."""
        template_cv.set((template_str, action))

    @override
    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Raise any exception triggered within the runtime context."""
        template_cv.set(None)


# Global context manager instance
template_context_manager = TemplateContextManager()


def render_with_context(
    template_str: str,
    template: jinja2.Template,
    entity_filter: Callable[[str], bool] | None = None,
    /,
    **kwargs: Any,
) -> str:
    """Render the template with its string and entity filter in ContextVars."""
    environment = template.environment
    environment_globals = environment.globals

    if template.globals is environment_globals:
        # A context never writes to its parent, so the globals can be shared
        parent = {**environment_globals, **kwargs} if kwargs else environment_globals
        context = environment.context_class(
            environment, parent, template.name, template.blocks
        )
    else:
        # Globals of its own have to be tracked, to pass them on to imports
        context = template.new_context(kwargs)

    with template_context_manager as cm:
        cm.set_template(template_str, "rendering")
        # Work scheduled during a filtered render inherits a copy of its context
        token = (
            None
            if entity_filter is None and entity_filter_cv.get() is None
            else entity_filter_cv.set(entity_filter)
        )
        try:
            return environment.concat(template.root_render_func(context))
        except Exception:  # noqa: BLE001
            # Re-raises with the traceback pointing at the template line
            environment.handle_exception()
        finally:
            if token is not None:
                entity_filter_cv.reset(token)
