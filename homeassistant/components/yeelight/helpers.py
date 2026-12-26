"""Helpers for the Yeelight integration."""

import yeelight
from yeelight.flow import Transition

from homeassistant.core import callback


@callback
def transitions_config_parser(
    transitions: list[dict[str, list[int]]],
) -> list[Transition]:
    """Parse transitions config into initialized objects."""
    transition_objects: list[Transition] = []
    for transition_config in transitions:
        transition, params = list(transition_config.items())[0]
        transition_objects.append(getattr(yeelight, transition)(*params))

    return transition_objects
