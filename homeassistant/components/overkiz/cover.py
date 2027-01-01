"""Support for Overkiz covers - shutters etc."""

from dataclasses import dataclass
from typing import Any, override

from pyoverkiz.enums import (
    APIType,
    OverkizCommand,
    OverkizCommandParam,
    OverkizState,
    UIClass,
    UIWidget,
)
from pyoverkiz.types import StateType as OverkizStateType

from homeassistant.components.automation import automations_with_entity
from homeassistant.components.cover import (
    CoverDeviceClass,
    CoverEntity,
    CoverEntityDescription,
    CoverEntityFeature,
    CoverServiceArgument,
    CoverSpeed,
    CoverState,
)
from homeassistant.components.script import scripts_with_entity
from homeassistant.const import Platform
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.issue_registry import (
    IssueSeverity,
    async_create_issue,
    async_delete_issue,
)
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.start import async_at_started

from . import OverkizDataConfigEntry
from .const import (
    DOMAIN,
    LOGGER,
    MAX_COMMAND_FAILURES,
    TILT_STEP_SIZE,
    OverkizServiceArgument,
)
from .coordinator import OverkizDataUpdateCoordinator, OverkizDeviceCommand
from .entity import OverkizDescriptiveEntity

# Special position values reported by some Overkiz devices
_POSITION_MY = 108  # "My position" preset
_POSITION_UNKNOWN = 124  # "Unknown position" preset


# Gates, garages and doors are left out: they should not move unprompted later
RETRY_DEVICE_CLASSES = (
    CoverDeviceClass.AWNING,
    CoverDeviceClass.BLIND,
    CoverDeviceClass.CURTAIN,
    CoverDeviceClass.SHADE,
    CoverDeviceClass.SHUTTER,
    CoverDeviceClass.WINDOW,
)


@dataclass(frozen=True, kw_only=True)
class OverkizCoverDescription(CoverEntityDescription):
    """Class to describe an Overkiz cover."""

    open_command: OverkizCommand | None = None
    close_command: OverkizCommand | None = None
    stop_command: OverkizCommand | None = None
    current_position_state: OverkizState | None = None
    invert_position: bool = True
    set_position_command: OverkizCommand | None = None
    is_closed_state: OverkizState | None = None
    current_tilt_position_state: OverkizState | None = None
    invert_tilt_position: bool = True
    set_tilt_position_command: OverkizCommand | None = None
    open_tilt_command: OverkizCommand | None = None
    open_tilt_command_args: tuple[OverkizStateType, ...] = ()
    close_tilt_command: OverkizCommand | None = None
    close_tilt_command_args: tuple[OverkizStateType, ...] = ()
    stop_tilt_command: OverkizCommand | None = None
    open_tilt_position: int | None = None
    tilt_start_angle: int | None = None
    tilt_end_angle: int | None = None


COVER_DESCRIPTIONS: list[OverkizCoverDescription] = [
    ##
    ## Overrides via UIWidget
    ##
    # Needs override to support position (and remove support for
    # tilt position which is not supported by this device)
    # uiClass is Pergola
    OverkizCoverDescription(
        key=UIWidget.PERGOLA_HORIZONTAL_AWNING,
        device_class=CoverDeviceClass.AWNING,
        current_position_state=OverkizState.CORE_DEPLOYMENT,
        set_position_command=OverkizCommand.SET_DEPLOYMENT,
        open_command=OverkizCommand.DEPLOY,
        close_command=OverkizCommand.UNDEPLOY,
        stop_command=OverkizCommand.STOP,
        invert_position=False,
        is_closed_state=OverkizState.CORE_OPEN_CLOSED,
    ),
    OverkizCoverDescription(
        key=UIWidget.PERGOLA_HORIZONTAL_AWNING_UNO,
        device_class=CoverDeviceClass.AWNING,
        current_position_state=OverkizState.CORE_DEPLOYMENT,
        set_position_command=OverkizCommand.SET_DEPLOYMENT,
        open_command=OverkizCommand.DEPLOY,
        close_command=OverkizCommand.UNDEPLOY,
        stop_command=OverkizCommand.STOP,
        invert_position=False,
        is_closed_state=OverkizState.CORE_OPEN_CLOSED,
    ),
    # Needs override to omit is_closed_state, since OpenClosedState is unreliable
    # uiClass is Awning
    OverkizCoverDescription(
        key=UIWidget.POSITIONABLE_HORIZONTAL_AWNING_UNO,
        device_class=CoverDeviceClass.AWNING,
        current_position_state=OverkizState.CORE_DEPLOYMENT,
        set_position_command=OverkizCommand.SET_DEPLOYMENT,
        open_command=OverkizCommand.DEPLOY,
        close_command=OverkizCommand.UNDEPLOY,
        stop_command=OverkizCommand.STOP,
        invert_position=False,
    ),
    # Needs override to omit is_closed_state, since OpenClosedState is unreliable
    # uiClass is RollerShutter
    OverkizCoverDescription(
        key=UIWidget.POSITIONABLE_ROLLER_SHUTTER_UNO,
        device_class=CoverDeviceClass.SHUTTER,
        current_position_state=OverkizState.CORE_CLOSURE,
        set_position_command=OverkizCommand.SET_CLOSURE,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        stop_command=OverkizCommand.STOP,
    ),
    # Needs override since PositionableScreenUno only reports TargetClosureState
    # and ignores setClosure
    # uiClass is ExteriorScreen
    OverkizCoverDescription(
        key=UIWidget.POSITIONABLE_SCREEN_UNO,
        device_class=CoverDeviceClass.BLIND,
        current_position_state=OverkizState.CORE_TARGET_CLOSURE,
        set_position_command=OverkizCommand.SET_DEPLOYMENT,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        stop_command=OverkizCommand.STOP,
    ),
    # Needs override to support lower/upper position control
    # uiClass is RollerShutter
    OverkizCoverDescription(
        key=UIWidget.POSITIONABLE_DUAL_ROLLER_SHUTTER,
        device_class=CoverDeviceClass.SHUTTER,
        current_position_state=OverkizState.CORE_UPPER_CLOSURE,
        set_position_command=OverkizCommand.SET_UPPER_CLOSURE,
        open_command=OverkizCommand.UPPER_OPEN,
        close_command=OverkizCommand.UPPER_CLOSE,
        stop_command=OverkizCommand.STOP,
        is_closed_state=OverkizState.CORE_UPPER_OPEN_CLOSED,
        # Lower position used as tilt (no separate tilt state)
        current_tilt_position_state=OverkizState.CORE_LOWER_CLOSURE,
        set_tilt_position_command=OverkizCommand.SET_LOWER_CLOSURE,
        open_tilt_command=OverkizCommand.LOWER_OPEN,
        close_tilt_command=OverkizCommand.LOWER_CLOSE,
        stop_tilt_command=OverkizCommand.STOP,
    ),
    # Needs override since this blind only tilts its slats. Open and close
    # both turn the slats to a closed end, the my position (set on the motor)
    # opens them, starting from the closed end. Tilt steps are buttons.
    # uiClass is VenetianBlind
    OverkizCoverDescription(
        key=UIWidget.TILT_ONLY_VENETIAN_BLIND,
        device_class=CoverDeviceClass.BLIND,
        is_closed_state=OverkizState.CORE_OPEN_CLOSED,
        open_tilt_command=OverkizCommand.MY,
        close_tilt_command=OverkizCommand.CLOSE,
        stop_tilt_command=OverkizCommand.STOP,
    ),
    # Needs override to support very specific tilt commands
    # (rts:ExteriorVenetianBlindRTSComponent)
    # uiClass is ExteriorVenetianBlind
    OverkizCoverDescription(
        key=UIWidget.UP_DOWN_EXTERIOR_VENETIAN_BLIND,
        device_class=CoverDeviceClass.BLIND,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        stop_command=OverkizCommand.STOP,
        # position (1-127), execution duration (0-15, optional)
        open_tilt_command=OverkizCommand.TILT_POSITIVE,
        open_tilt_command_args=(TILT_STEP_SIZE,),
        close_tilt_command=OverkizCommand.TILT_NEGATIVE,
        close_tilt_command_args=(TILT_STEP_SIZE,),
        stop_tilt_command=OverkizCommand.STOP,
    ),
    # Needs override to support very specific tilt commands
    # (rts:VenetianBlindRTSComponent)
    # uiClass is VenetianBlind
    OverkizCoverDescription(
        key=UIWidget.UP_DOWN_VENETIAN_BLIND,
        device_class=CoverDeviceClass.BLIND,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        stop_command=OverkizCommand.STOP,
        # position (1-127), execution duration (0-15, optional)
        open_tilt_command=OverkizCommand.TILT_POSITIVE,
        open_tilt_command_args=(TILT_STEP_SIZE,),
        close_tilt_command=OverkizCommand.TILT_NEGATIVE,
        close_tilt_command_args=(TILT_STEP_SIZE,),
        stop_tilt_command=OverkizCommand.STOP,
    ),
    # Needs override to support very specific tilt commands (rts:SheerBlindRTSComponent)
    # uiClass is VenetianBlind
    OverkizCoverDescription(
        key=UIWidget.UP_DOWN_SHEER_SCREEN,
        device_class=CoverDeviceClass.BLIND,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        stop_command=OverkizCommand.STOP,
        # position (1-127), execution duration (0-15, optional)
        open_tilt_command=OverkizCommand.TILT_POSITIVE,
        open_tilt_command_args=(TILT_STEP_SIZE,),
        close_tilt_command=OverkizCommand.TILT_NEGATIVE,
        close_tilt_command_args=(TILT_STEP_SIZE,),
        stop_tilt_command=OverkizCommand.STOP,
    ),
    # Needs override since BioclimaticPergola uses core:SlatsOpenClosedState
    # and core:SlateOrientationState (tilt-only, no position)
    # uiClass is Pergola
    OverkizCoverDescription(
        key=UIWidget.BIOCLIMATIC_PERGOLA,
        device_class=CoverDeviceClass.AWNING,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        stop_command=OverkizCommand.STOP,
        is_closed_state=OverkizState.CORE_SLATS_OPEN_CLOSED,
        current_tilt_position_state=OverkizState.CORE_SLATE_ORIENTATION,
        set_tilt_position_command=OverkizCommand.SET_ORIENTATION,
        open_tilt_command=OverkizCommand.OPEN_SLATS,
        close_tilt_command=OverkizCommand.CLOSE_SLATS,
        stop_tilt_command=OverkizCommand.STOP,
        open_tilt_position=60,
        tilt_start_angle=-90,
        tilt_end_angle=60,
    ),
    # Needs override since PositionableGarageDoor reports
    # core:OpenClosedUnknownState instead of core:OpenClosedState
    # uiClass is GarageDoor
    OverkizCoverDescription(
        key=UIWidget.POSITIONABLE_GARAGE_DOOR,
        device_class=CoverDeviceClass.GARAGE,
        current_position_state=OverkizState.CORE_CLOSURE,
        set_position_command=OverkizCommand.SET_CLOSURE,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        stop_command=OverkizCommand.STOP,
        is_closed_state=OverkizState.CORE_OPEN_CLOSED_UNKNOWN,
    ),
    # Needs override since DiscretePositionableGarageDoor reports
    # core:OpenClosedUnknownState instead of core:OpenClosedState
    # uiClass is GarageDoor
    OverkizCoverDescription(
        key=UIWidget.DISCRETE_POSITIONABLE_GARAGE_DOOR,
        device_class=CoverDeviceClass.GARAGE,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        stop_command=OverkizCommand.STOP,
        is_closed_state=OverkizState.CORE_OPEN_CLOSED_UNKNOWN,
    ),
    # Needs override since PositionableGarageDoorWithPartialPosition reports
    # core:OpenClosedPartialState instead of core:OpenClosedState
    # uiClass is GarageDoor
    OverkizCoverDescription(
        key=UIWidget.POSITIONABLE_GARAGE_DOOR_WITH_PARTIAL_POSITION,
        device_class=CoverDeviceClass.GARAGE,
        current_position_state=OverkizState.CORE_CLOSURE,
        set_position_command=OverkizCommand.SET_CLOSURE,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        stop_command=OverkizCommand.STOP,
        is_closed_state=OverkizState.CORE_OPEN_CLOSED_PARTIAL,
    ),
    # Needs override since DiscreteGateWithPedestrianPosition reports
    # core:OpenClosedPedestrianState instead of core:OpenClosedState
    # uiClass is Gate
    OverkizCoverDescription(
        key=UIWidget.DISCRETE_GATE_WITH_PEDESTRIAN_POSITION,
        device_class=CoverDeviceClass.GATE,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        is_closed_state=OverkizState.CORE_OPEN_CLOSED_PEDESTRIAN,
        stop_command=OverkizCommand.STOP,
    ),
    # Needs override since OpenCloseGate4T only supports the cycle command
    # (rts:GateOpenerRTS4TComponent)
    # uiClass is Gate
    OverkizCoverDescription(
        key=UIWidget.OPEN_CLOSE_GATE_4T,
        device_class=CoverDeviceClass.GATE,
        open_command=OverkizCommand.CYCLE,
        close_command=OverkizCommand.CYCLE,
    ),
    # Needs override since UpDownGarageDoor4T only supports the cycle command
    # (rts:GarageDoor4TRTSComponent)
    # uiClass is GarageDoor
    OverkizCoverDescription(
        key=UIWidget.UP_DOWN_GARAGE_DOOR_4T,
        device_class=CoverDeviceClass.GARAGE,
        open_command=OverkizCommand.CYCLE,
        close_command=OverkizCommand.CYCLE,
    ),
    # Needs override since OpenCloseSlidingGarageDoor4T only supports the cycle command
    # uiClass is GarageDoor
    OverkizCoverDescription(
        key=UIWidget.OPEN_CLOSE_SLIDING_GARAGE_DOOR_4T,
        device_class=CoverDeviceClass.GARAGE,
        open_command=OverkizCommand.CYCLE,
        close_command=OverkizCommand.CYCLE,
    ),
    # Needs override since OpenCloseSlidingGate4T only supports the cycle command
    # uiClass is Gate
    OverkizCoverDescription(
        key=UIWidget.OPEN_CLOSE_SLIDING_GATE_4T,
        device_class=CoverDeviceClass.GATE,
        open_command=OverkizCommand.CYCLE,
        close_command=OverkizCommand.CYCLE,
    ),
    # Needs override since CyclicGarageDoor only supports the cycle command
    # (io:CyclicGarageOpenerIOComponent)
    # uiClass is GarageDoor
    OverkizCoverDescription(
        key=UIWidget.CYCLIC_GARAGE_DOOR,
        device_class=CoverDeviceClass.GARAGE,
        open_command=OverkizCommand.CYCLE,
        close_command=OverkizCommand.CYCLE,
    ),
    # Needs override since CyclicSlidingGateOpener only supports the cycle command
    # uiClass is Gate
    OverkizCoverDescription(
        key=UIWidget.CYCLIC_SLIDING_GATE_OPENER,
        device_class=CoverDeviceClass.GATE,
        open_command=OverkizCommand.CYCLE,
        close_command=OverkizCommand.CYCLE,
    ),
    # Needs override since CyclicSwingingGateOpener only supports the cycle command
    # uiClass is Gate
    OverkizCoverDescription(
        key=UIWidget.CYCLIC_SWINGING_GATE_OPENER,
        device_class=CoverDeviceClass.GATE,
        open_command=OverkizCommand.CYCLE,
        close_command=OverkizCommand.CYCLE,
    ),
    # Needs override since SlidingDiscreteGateWithPedestrianPosition reports
    # core:OpenClosedPedestrianState instead of core:OpenClosedState
    # uiClass is Gate
    OverkizCoverDescription(
        key=UIWidget.SLIDING_DISCRETE_GATE_WITH_PEDESTRIAN_POSITION,
        device_class=CoverDeviceClass.GATE,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        is_closed_state=OverkizState.CORE_OPEN_CLOSED_PEDESTRIAN,
        stop_command=OverkizCommand.STOP,
    ),
    # Needs override since OpenCloseGateWithPedestrianPosition reports
    # core:OpenClosedPedestrianState instead of core:OpenClosedState
    # uiClass is Gate
    OverkizCoverDescription(
        key=UIWidget.OPEN_CLOSE_GATE_WITH_PEDESTRIAN_POSITION,
        device_class=CoverDeviceClass.GATE,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        is_closed_state=OverkizState.CORE_OPEN_CLOSED_PEDESTRIAN,
        stop_command=OverkizCommand.STOP,
    ),
    # Needs override since OpenCloseSlidingGateWithPedestrianPosition reports
    # core:OpenClosedPedestrianState instead of core:OpenClosedState
    # uiClass is Gate
    OverkizCoverDescription(
        key=UIWidget.OPEN_CLOSE_SLIDING_GATE_WITH_PEDESTRIAN_POSITION,
        device_class=CoverDeviceClass.GATE,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        is_closed_state=OverkizState.CORE_OPEN_CLOSED_PEDESTRIAN,
        stop_command=OverkizCommand.STOP,
    ),
    # Needs override since PositionableGateWithPedestrianPosition reports
    # core:OpenClosedPedestrianState instead of core:OpenClosedState
    # uiClass is Gate
    OverkizCoverDescription(
        key=UIWidget.POSITIONABLE_GATE_WITH_PEDESTRIAN_POSITION,
        device_class=CoverDeviceClass.GATE,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        is_closed_state=OverkizState.CORE_OPEN_CLOSED_PEDESTRIAN,
        current_position_state=OverkizState.CORE_CLOSURE,
        set_position_command=OverkizCommand.SET_CLOSURE,
        stop_command=OverkizCommand.STOP,
    ),
    # Needs override to support this Generic device (rts:GenericRTSComponent)
    # uiClass is Generic (not mapped to cover as this is a Generic device class)
    OverkizCoverDescription(
        key=UIWidget.RTS_GENERIC,
        open_command=OverkizCommand.UP,
        close_command=OverkizCommand.DOWN,
        stop_command=OverkizCommand.STOP,
    ),
    ##
    ## Default cover behavior (via UIClass)
    ##
    OverkizCoverDescription(
        key=UIClass.ADJUSTABLE_SLATS_ROLLER_SHUTTER,
        device_class=CoverDeviceClass.BLIND,
        current_position_state=OverkizState.CORE_CLOSURE,
        set_position_command=OverkizCommand.SET_CLOSURE,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        stop_command=OverkizCommand.STOP,
        current_tilt_position_state=OverkizState.CORE_SLATE_ORIENTATION,
        set_tilt_position_command=OverkizCommand.SET_ORIENTATION,
        stop_tilt_command=OverkizCommand.STOP,
    ),
    OverkizCoverDescription(
        key=UIClass.AWNING,
        device_class=CoverDeviceClass.AWNING,
        current_position_state=OverkizState.CORE_DEPLOYMENT,
        set_position_command=OverkizCommand.SET_DEPLOYMENT,
        open_command=OverkizCommand.DEPLOY,
        close_command=OverkizCommand.UNDEPLOY,
        invert_position=False,
        is_closed_state=OverkizState.CORE_OPEN_CLOSED,
        stop_command=OverkizCommand.STOP,
    ),
    OverkizCoverDescription(
        key=UIClass.CURTAIN,
        device_class=CoverDeviceClass.CURTAIN,
        current_position_state=OverkizState.CORE_CLOSURE,
        set_position_command=OverkizCommand.SET_CLOSURE,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        is_closed_state=OverkizState.CORE_OPEN_CLOSED,
        stop_command=OverkizCommand.STOP,
    ),
    OverkizCoverDescription(
        key=UIClass.EXTERIOR_SCREEN,
        device_class=CoverDeviceClass.BLIND,
        current_position_state=OverkizState.CORE_CLOSURE,
        set_position_command=OverkizCommand.SET_CLOSURE,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        is_closed_state=OverkizState.CORE_OPEN_CLOSED,
        stop_command=OverkizCommand.STOP,
    ),
    OverkizCoverDescription(
        key=UIClass.EXTERIOR_VENETIAN_BLIND,
        device_class=CoverDeviceClass.BLIND,
        current_position_state=OverkizState.CORE_CLOSURE,
        set_position_command=OverkizCommand.SET_CLOSURE,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        is_closed_state=OverkizState.CORE_OPEN_CLOSED,
        stop_command=OverkizCommand.STOP,
        current_tilt_position_state=OverkizState.CORE_SLATE_ORIENTATION,
        set_tilt_position_command=OverkizCommand.SET_ORIENTATION,
        open_tilt_command=OverkizCommand.TILT_DOWN,
        close_tilt_command=OverkizCommand.TILT_UP,
        stop_tilt_command=OverkizCommand.STOP,
    ),
    OverkizCoverDescription(
        key=UIClass.GARAGE_DOOR,
        device_class=CoverDeviceClass.GARAGE,
        current_position_state=OverkizState.CORE_CLOSURE,
        set_position_command=OverkizCommand.SET_CLOSURE,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        is_closed_state=OverkizState.CORE_OPEN_CLOSED,
        stop_command=OverkizCommand.STOP,
    ),
    OverkizCoverDescription(
        key=UIClass.GATE,
        device_class=CoverDeviceClass.GATE,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        is_closed_state=OverkizState.CORE_OPEN_CLOSED,
        stop_command=OverkizCommand.STOP,
    ),
    OverkizCoverDescription(
        key=UIClass.PERGOLA,
        device_class=CoverDeviceClass.AWNING,
        current_position_state=OverkizState.CORE_CLOSURE,
        set_position_command=OverkizCommand.SET_CLOSURE,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        stop_command=OverkizCommand.STOP,
        is_closed_state=OverkizState.CORE_OPEN_CLOSED,
        current_tilt_position_state=OverkizState.CORE_SLATE_ORIENTATION,
        set_tilt_position_command=OverkizCommand.SET_ORIENTATION,
        stop_tilt_command=OverkizCommand.STOP,
    ),
    OverkizCoverDescription(
        key=UIClass.ROLLER_SHUTTER,
        device_class=CoverDeviceClass.SHUTTER,
        current_position_state=OverkizState.CORE_CLOSURE,
        set_position_command=OverkizCommand.SET_CLOSURE,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        is_closed_state=OverkizState.CORE_OPEN_CLOSED,
        stop_command=OverkizCommand.STOP,
        current_tilt_position_state=OverkizState.CORE_SLATE_ORIENTATION,
        set_tilt_position_command=OverkizCommand.SET_ORIENTATION,
        stop_tilt_command=OverkizCommand.STOP,
    ),
    OverkizCoverDescription(
        key=UIClass.SCREEN,
        device_class=CoverDeviceClass.BLIND,
        current_position_state=OverkizState.CORE_CLOSURE,
        set_position_command=OverkizCommand.SET_CLOSURE,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        is_closed_state=OverkizState.CORE_OPEN_CLOSED,
        stop_command=OverkizCommand.STOP,
    ),
    OverkizCoverDescription(
        key=UIClass.SHUTTER,
        device_class=CoverDeviceClass.SHUTTER,
        current_position_state=OverkizState.CORE_CLOSURE,
        set_position_command=OverkizCommand.SET_CLOSURE,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        is_closed_state=OverkizState.CORE_OPEN_CLOSED,
        stop_command=OverkizCommand.STOP,
    ),
    OverkizCoverDescription(
        key=UIClass.SWINGING_SHUTTER,
        device_class=CoverDeviceClass.SHUTTER,
        current_position_state=OverkizState.CORE_CLOSURE,
        set_position_command=OverkizCommand.SET_CLOSURE,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        is_closed_state=OverkizState.CORE_OPEN_CLOSED,
        stop_command=OverkizCommand.STOP,
    ),
    OverkizCoverDescription(
        key=UIClass.VENETIAN_BLIND,
        device_class=CoverDeviceClass.BLIND,
        current_position_state=OverkizState.CORE_CLOSURE,
        set_position_command=OverkizCommand.SET_CLOSURE,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        stop_command=OverkizCommand.STOP,
        is_closed_state=OverkizState.CORE_OPEN_CLOSED,
        current_tilt_position_state=OverkizState.CORE_SLATE_ORIENTATION,
        set_tilt_position_command=OverkizCommand.SET_ORIENTATION,
        open_tilt_command=OverkizCommand.TILT_UP,
        close_tilt_command=OverkizCommand.TILT_DOWN,
        stop_tilt_command=OverkizCommand.STOP,
    ),
    OverkizCoverDescription(
        key=UIClass.WINDOW,
        device_class=CoverDeviceClass.WINDOW,
        current_position_state=OverkizState.CORE_CLOSURE,
        set_position_command=OverkizCommand.SET_CLOSURE,
        open_command=OverkizCommand.OPEN,
        close_command=OverkizCommand.CLOSE,
        is_closed_state=OverkizState.CORE_OPEN_CLOSED,
        stop_command=OverkizCommand.STOP,
    ),
]

SUPPORTED_DEVICES = {description.key: description for description in COVER_DESCRIPTIONS}


PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OverkizDataConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Overkiz covers from a config entry."""
    data = entry.runtime_data
    entity_registry = er.async_get(hass)

    entities: list[OverkizCover] = []

    for device in data.platforms[Platform.COVER]:
        if description := (
            SUPPORTED_DEVICES.get(device.widget)
            or SUPPORTED_DEVICES.get(device.ui_class)
        ):
            entities.append(
                OverkizCover(device.device_url, data.coordinator, description)
            )

            if device.supports_command(
                OverkizCommand.SET_CLOSURE_AND_LINEAR_SPEED
            ) and _async_keep_deprecated_low_speed_cover(
                hass, entry, entity_registry, device.device_url
            ):
                entities.append(
                    OverkizLowSpeedCover(
                        device.device_url, data.coordinator, description
                    )
                )

    async_add_entities(entities)


# Remove in 2027.5.0 together with OverkizLowSpeedCover and its repair issue
@callback
def _async_keep_deprecated_low_speed_cover(
    hass: HomeAssistant,
    entry: OverkizDataConfigEntry,
    entity_registry: er.EntityRegistry,
    device_url: str,
) -> bool:
    """Return if the deprecated low speed cover should still be created.

    Only kept for existing installations, until the user disables it and no
    automation or script uses it anymore.
    """
    if hass.state is not CoreState.running and entity_registry.async_get_entity_id(
        Platform.COVER, DOMAIN, f"{device_url}_low_speed"
    ):
        # Automations and scripts may not be loaded yet during startup, so an
        # entity still used by them would wrongly be seen as unused
        @callback
        def _async_check_at_started(hass: HomeAssistant) -> None:
            _async_check_deprecated_low_speed_cover(hass, entity_registry, device_url)

        entry.async_on_unload(async_at_started(hass, _async_check_at_started))
        return True

    return _async_check_deprecated_low_speed_cover(hass, entity_registry, device_url)


@callback
def _async_check_deprecated_low_speed_cover(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, device_url: str
) -> bool:
    """Update the repair issue and return if the low speed cover is kept."""
    issue_id = f"deprecated_low_speed_cover_{device_url}"

    entity_id = entity_registry.async_get_entity_id(
        Platform.COVER, DOMAIN, f"{device_url}_low_speed"
    )
    if (
        entity_id is None
        or (entity_entry := entity_registry.async_get(entity_id)) is None
    ):
        async_delete_issue(hass, DOMAIN, issue_id)
        return False

    items: list[str] = []
    for integration, item_entity_ids in (
        ("automation", automations_with_entity(hass, entity_id)),
        ("script", scripts_with_entity(hass, entity_id)),
    ):
        for item_entity_id in item_entity_ids:
            # Only items with a unique ID can be opened in the editor
            if (
                item_entry := entity_registry.async_get(item_entity_id)
            ) and item_entry.unique_id:
                name = item_entry.name or item_entry.original_name or item_entity_id
                items.append(
                    f"- [{name}](/config/{integration}/edit/{item_entry.unique_id})"
                )
            else:
                items.append(f"- `{item_entity_id}`")

    if entity_entry.disabled and not items:
        entity_registry.async_remove(entity_id)
        async_delete_issue(hass, DOMAIN, issue_id)
        return False

    placeholders = {
        "entity_id": entity_id,
        "replacement_entity_id": entity_registry.async_get_entity_id(
            Platform.COVER, DOMAIN, device_url
        )
        or device_url,
    }
    if items:
        placeholders["items"] = "\n".join(items)

    async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        breaks_in_ha_version="2027.5.0",
        config_entry_id=entity_entry.config_entry_id,
        is_fixable=False,
        severity=IssueSeverity.WARNING,
        translation_key=(
            "deprecated_low_speed_cover_used" if items else "deprecated_low_speed_cover"
        ),
        translation_placeholders=placeholders,
    )
    return True


class OverkizCover(OverkizDescriptiveEntity, CoverEntity, RestoreEntity):
    """Representation of an Overkiz Cover."""

    entity_description: OverkizCoverDescription
    _attr_translation_key = "cover"
    # Devices without state feedback assume the state of their last command
    _assumed_is_closed: bool | None = None

    def __init__(
        self,
        device_url: str,
        coordinator: OverkizDataUpdateCoordinator,
        description: OverkizCoverDescription,
    ) -> None:
        """Initialize the device."""
        super().__init__(device_url, coordinator, description)

        # Use device url as unique ID for backwards compatibility
        self._attr_unique_id = self.device.device_url

        self._attr_open_tilt_position = description.open_tilt_position
        self._attr_tilt_start_angle = description.tilt_start_angle
        self._attr_tilt_end_angle = description.tilt_end_angle

        # Overkiz does support covers where only tilt commands are supported
        # and HA sets by default open/close as supported feature which conflicts
        supported_features = CoverEntityFeature(0)

        if self.entity_description.open_command and self.device.supports_command(
            self.entity_description.open_command
        ):
            supported_features |= CoverEntityFeature.OPEN

            if self.entity_description.stop_command and self.device.supports_command(
                self.entity_description.stop_command
            ):
                supported_features |= CoverEntityFeature.STOP

        if self.entity_description.close_command and self.device.supports_command(
            self.entity_description.close_command
        ):
            supported_features |= CoverEntityFeature.CLOSE

        if self.entity_description.open_tilt_command and self.device.supports_command(
            self.entity_description.open_tilt_command
        ):
            supported_features |= CoverEntityFeature.OPEN_TILT

            if (
                self.entity_description.stop_tilt_command
                and self.device.supports_command(
                    self.entity_description.stop_tilt_command
                )
            ):
                supported_features |= CoverEntityFeature.STOP_TILT

        if self.entity_description.close_tilt_command and self.device.supports_command(
            self.entity_description.close_tilt_command
        ):
            supported_features |= CoverEntityFeature.CLOSE_TILT

        if (
            self.entity_description.set_tilt_position_command
            and self.device.supports_command(
                self.entity_description.set_tilt_position_command
            )
        ):
            supported_features |= CoverEntityFeature.SET_TILT_POSITION

        if (
            self.entity_description.set_position_command
            and self.device.supports_command(
                self.entity_description.set_position_command
            )
        ):
            supported_features |= CoverEntityFeature.SET_POSITION

        if self.device.supports_command(OverkizCommand.SET_CLOSURE_AND_LINEAR_SPEED):
            supported_features |= CoverEntityFeature.SPEED
            self._attr_supported_speeds = [CoverSpeed.FAST, CoverSpeed.SLOW]

        self._attr_supported_features = supported_features

        if self.device_class in RETRY_DEVICE_CLASSES:
            self.executor.retry_commands = True
            self.executor.position_states = tuple(
                state
                for state in (
                    description.current_position_state,
                    description.current_tilt_position_state,
                )
                if state
            )

    @property
    @override
    def available(self) -> bool:
        """Return if entity is available."""
        # A first failure on one device is assumed transient. Home Assistant skips
        # actions on unavailable entities, so keep sending commands for a while
        if (
            self.coordinator.client.server_config.api_type == APIType.LOCAL
            and self.device.identifier.gateway_id
            not in self.coordinator.unreachable_gateways
        ):
            # Repeated failures count for more than what the gateway reports
            if (
                self.coordinator.command_failures.get(self.device_url, 0)
                >= MAX_COMMAND_FAILURES
            ):
                return False
            return self.coordinator.last_update_success
        return super().available

    @property
    @override
    def is_closed(self) -> bool | None:
        """Return if the cover is closed."""
        if is_closed_state := self.entity_description.is_closed_state:
            if state := self.device.states.get(is_closed_state):
                if state.value == OverkizCommandParam.UNKNOWN:
                    return None
                return state.value == OverkizCommandParam.CLOSED

        if (position := self.current_cover_position) is not None:
            return position == 0

        if (tilt_position := self.current_cover_tilt_position) is not None:
            return tilt_position == 0

        if self.assumed_state:
            return self._assumed_is_closed

        return None

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the assumed state of a device without state feedback."""
        await super().async_added_to_hass()

        if not self.assumed_state:
            return

        if (last_state := await self.async_get_last_state()) and last_state.state in (
            CoverState.OPEN,
            CoverState.CLOSED,
        ):
            self._assumed_is_closed = last_state.state == CoverState.CLOSED

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Assume the state of the last full movement of the device.

        Running commands of the device are followed whatever started them, for
        example the my position button or the vendor app.
        """
        if self.assumed_state:
            for device_commands in self.coordinator.executions.values():
                for device_command in device_commands:
                    if (
                        device_command.device_url == self.device.device_url
                        and (closed := self._closed_after(device_command.command_name))
                        is not None
                    ):
                        self._assumed_is_closed = closed

        super()._handle_coordinator_update()

    def _closed_after(self, command_name: str) -> bool | None:
        """Return if a command fully closes the cover, None if it is not known."""
        description = self.entity_description
        # A cycle command toggles the cover, so its end state is not known
        if command_name == OverkizCommand.CYCLE:
            return None
        if command_name == description.close_command:
            return True
        if command_name == description.open_command:
            return False
        # Tilt commands with arguments only move the tilt one step
        if (
            command_name == description.close_tilt_command
            and not description.close_tilt_command_args
        ):
            return True
        if (
            command_name == description.open_tilt_command
            and not description.open_tilt_command_args
        ):
            return False
        return None

    @property
    @override
    def current_cover_position(self) -> int | None:
        """Return current position of cover.

        None is unknown, 0 is closed, 100 is fully open.
        """
        state_name = self.entity_description.current_position_state

        if not state_name or not (state := self.device.states.get(state_name)):
            return None

        position = state.value_as_int

        # Fallback for "My position" preset
        if position == _POSITION_MY:
            LOGGER.debug(
                "Overkiz cover position is invalid (%s). Device: %s, State: %s",
                _POSITION_MY,
                self.device.device_url,
                state_name,
            )

            if fallback_state := self.device.states.get(
                OverkizState.CORE_MEMORIZED_1_POSITION
            ):
                position = fallback_state.value_as_int
            else:
                return None

        # Fallback for "Unknown position" preset
        if position == _POSITION_UNKNOWN:
            LOGGER.debug(
                "Overkiz cover position is invalid (%s). Device: %s, State: %s",
                _POSITION_UNKNOWN,
                self.device.device_url,
                state_name,
            )

            # TargetClosureState may be 124 as well, e.g. when it is the position
            # state itself (PositionableScreenUno)
            if (
                fallback_state := self.device.states.get(
                    OverkizState.CORE_TARGET_CLOSURE
                )
            ) and fallback_state.value_as_int != _POSITION_UNKNOWN:
                position = fallback_state.value_as_int
            else:
                return None

        if position is None:
            return None

        # Invert position if needed (some devices report 0 as open and 100 as closed)
        if self.entity_description.invert_position:
            position = 100 - position

        return position

    @override
    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Move the cover to a specific position."""
        position = kwargs[CoverServiceArgument.POSITION]
        if kwargs.get(CoverServiceArgument.SPEED) == CoverSpeed.SLOW:
            await self._async_set_cover_position_low_speed(position)
            return

        if self.entity_description.invert_position:
            position = 100 - position

        if command := self.entity_description.set_position_command:
            await self.executor.async_execute_command(command, position)

    @override
    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the cover."""
        if kwargs.get(CoverServiceArgument.SPEED) == CoverSpeed.SLOW:
            await self._async_set_cover_position_low_speed(100)
            return

        if command := self.entity_description.open_command:
            await self.executor.async_execute_command(command)

    @override
    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close the cover."""
        if kwargs.get(CoverServiceArgument.SPEED) == CoverSpeed.SLOW:
            await self._async_set_cover_position_low_speed(0)
            return

        if command := self.entity_description.close_command:
            await self.executor.async_execute_command(command)

    @override
    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop the cover."""
        if command := self.entity_description.stop_command:
            await self.executor.async_execute_command(command)

    async def _async_set_cover_position_low_speed(self, position: int) -> None:
        """Move the cover to a specific position with a low speed."""
        await self.executor.async_execute_command(
            OverkizCommand.SET_CLOSURE_AND_LINEAR_SPEED,
            100 - position,
            OverkizCommandParam.LOWSPEED,
        )

    @property
    @override
    def current_cover_tilt_position(self) -> int | None:
        """Return current position of cover tilt.

        None is unknown, 0 is closed, 100 is fully open.
        """
        state_name = self.entity_description.current_tilt_position_state

        if state_name and (state := self.device.states.get(state_name)):
            position = state.value_as_int
            if position is None:
                return None

            if self.entity_description.invert_tilt_position:
                position = 100 - position

            return position

        return None

    @override
    async def async_set_cover_tilt_position(self, **kwargs: Any) -> None:
        """Move the cover tilt to a specific position."""
        position = kwargs[CoverServiceArgument.TILT_POSITION]

        if self.entity_description.invert_tilt_position:
            position = 100 - position

        if command := self.entity_description.set_tilt_position_command:
            await self.executor.async_execute_command(command, position)

    async def async_set_cover_position_and_tilt(self, **kwargs: Any) -> None:
        """Move cover and tilt to a specific position.

        Exposed as the `overkiz.set_cover_position_and_tilt`
        service action. Uses the setClosureAndOrientation
        command to move slats and closure in a single
        instruction. Calling set_cover_position and
        set_cover_tilt_position sequentially will cause the
        motor to stop between commands on some devices (e.g.
        Somfy DynamicExteriorVenetianBlind).
        """
        if not self.device.supports_command(OverkizCommand.SET_CLOSURE_AND_ORIENTATION):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unsupported_set_position_and_tilt",
            )

        position = kwargs[OverkizServiceArgument.POSITION]
        tilt_position = kwargs[OverkizServiceArgument.TILT_POSITION]

        if self.entity_description.invert_position:
            position = 100 - position
        if self.entity_description.invert_tilt_position:
            tilt_position = 100 - tilt_position

        await self.executor.async_execute_command(
            OverkizCommand.SET_CLOSURE_AND_ORIENTATION,
            position,
            tilt_position,
        )

    @override
    async def async_open_cover_tilt(self, **kwargs: Any) -> None:
        """Open the cover tilt."""
        if (position := self.entity_description.open_tilt_position) is not None:
            await self.async_set_cover_tilt_position(
                **{CoverServiceArgument.TILT_POSITION: position}
            )
        elif command := self.entity_description.open_tilt_command:
            await self.executor.async_execute_command(
                command, *self.entity_description.open_tilt_command_args
            )

    @override
    async def async_close_cover_tilt(self, **kwargs: Any) -> None:
        """Close the cover tilt."""
        if command := self.entity_description.close_tilt_command:
            await self.executor.async_execute_command(
                command, *self.entity_description.close_tilt_command_args
            )

    @override
    async def async_stop_cover_tilt(self, **kwargs: Any) -> None:
        """Stop the cover tilt."""
        if command := self.entity_description.stop_tilt_command:
            await self.executor.async_execute_command(command)

    @property
    @override
    def is_opening(self) -> bool | None:
        """Return if the cover is opening or not."""
        # Check if any open() commands are currently running for this device
        if (command := self.entity_description.open_command) and self.is_running(
            command
        ):
            return True

        # Check if any open_tilt() commands are currently running for this device
        if (command := self.entity_description.open_tilt_command) and self.is_running(
            command
        ):
            return True

        if self.moving_offset is None:
            return None

        # Check if the cover is moving in a direction consistent with opening
        if self.entity_description.invert_position:
            return self.moving_offset > 0
        return self.moving_offset < 0

    @property
    @override
    def is_closing(self) -> bool | None:
        """Return if the cover is closing or not."""
        # Check if any close() commands are currently running for this device
        if (command := self.entity_description.close_command) and self.is_running(
            command
        ):
            return True

        # Check if any close_tilt() commands are currently running for this device
        if (command := self.entity_description.close_tilt_command) and self.is_running(
            command
        ):
            return True

        if self.moving_offset is None:
            return None

        # Check if the cover is moving in a direction consistent with closing
        if self.entity_description.invert_position:
            return self.moving_offset < 0
        return self.moving_offset > 0

    def is_running(self, command: OverkizCommand) -> bool:
        """Return if the given commands are currently running."""
        device_command = OverkizDeviceCommand(
            device_url=self.device.device_url, command_name=command
        )
        return any(
            device_command in device_commands
            for device_commands in self.coordinator.executions.values()
        )

    @property
    def moving_offset(self) -> int | None:
        """Return the offset between targeted and current position."""
        moving_state = self.device.states.get(OverkizState.CORE_MOVING)
        if moving_state is None or moving_state.value_as_bool is not True:
            return None

        current_closure = self.device.states.get(
            self.entity_description.current_position_state or OverkizState.CORE_CLOSURE
        )
        target_closure = self.device.states.get(OverkizState.CORE_TARGET_CLOSURE)

        if not current_closure or not target_closure:
            return None

        current_value = current_closure.value_as_int
        target_value = target_closure.value_as_int

        if current_value is None or target_value is None:
            return None

        if current_value in (_POSITION_MY, _POSITION_UNKNOWN):
            return None

        return current_value - target_value


class OverkizLowSpeedCover(OverkizCover):
    """Representation of an Overkiz Low Speed cover.

    Deprecated in favor of the speed option on the main cover entity.
    """

    def __init__(
        self,
        device_url: str,
        coordinator: OverkizDataUpdateCoordinator,
        description: OverkizCoverDescription,
    ) -> None:
        """Initialize the device."""
        super().__init__(device_url, coordinator, description)

        self._attr_name = "Low speed"
        self._attr_unique_id = f"{self._attr_unique_id}_low_speed"
        self._attr_supported_speeds = None
        self._attr_supported_features = (
            self.supported_features & ~CoverEntityFeature.SPEED
        )

    @override
    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Move the cover to a specific position."""
        await self._async_set_cover_position_low_speed(
            kwargs[CoverServiceArgument.POSITION]
        )

    @override
    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the cover."""
        await self._async_set_cover_position_low_speed(100)

    @override
    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close the cover."""
        await self._async_set_cover_position_low_speed(0)
