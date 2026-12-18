"""Tests for the coordinator entity redundant coordinator checker."""

import astroid
from astroid import nodes
from pylint.testutils import MessageTest, UnittestLinter
from pylint_homeassistant.checkers.coordinator_entity_redundant_coordinator import (
    CoordinatorEntityRedundantCoordinatorChecker,
)
import pytest

from . import assert_adds_messages, assert_no_messages, walk_checker

# Pre-load so astroid can resolve CoordinatorEntity in parsed snippets
astroid.MANAGER.ast_from_module_name("homeassistant.helpers.update_coordinator")

_MODULE = "homeassistant.components.test_int.climate"


@pytest.fixture(name="checker")
def checker_fixture(
    linter: UnittestLinter,
) -> CoordinatorEntityRedundantCoordinatorChecker:
    """Fixture to provide a coordinator entity redundant coordinator checker."""
    return CoordinatorEntityRedundantCoordinatorChecker(linter)


@pytest.mark.parametrize(
    ("code", "module_name"),
    [
        pytest.param(
            """
from homeassistant.helpers.update_coordinator import CoordinatorEntity

class MyEntity(CoordinatorEntity[MyCoordinator]):
    def __init__(self, coordinator: MyCoordinator, device: Device) -> None:
        super().__init__(coordinator)
        self._device = device
""",
            _MODULE,
            id="other_attribute",
        ),
        pytest.param(
            """
from homeassistant.helpers.update_coordinator import CoordinatorEntity

class MyEntity(CoordinatorEntity[MyCoordinator]):
    def __init__(self, coordinator: MyCoordinator) -> None:
        super().__init__(coordinator)
        self._data = coordinator.data
        self._api = coordinator.api
""",
            _MODULE,
            id="derived_from_coordinator",
        ),
        pytest.param(
            """
from homeassistant.helpers.update_coordinator import CoordinatorEntity

class MyEntity(CoordinatorEntity[MyCoordinator]):
    def __init__(
        self, coordinator: MyCoordinator, status_coordinator: StatusCoordinator
    ) -> None:
        super().__init__(coordinator)
        self._status_coordinator = status_coordinator
""",
            _MODULE,
            id="second_coordinator",
        ),
        pytest.param(
            """
from homeassistant.helpers.update_coordinator import CoordinatorEntity

class MyBaseEntity(CoordinatorEntity[MyCoordinator]):
    def __init__(self, device: Device, coordinator: MyCoordinator) -> None:
        super().__init__(coordinator)

class MyEntity(MyBaseEntity):
    def __init__(self, device: Device, coordinator: MyCoordinator) -> None:
        super().__init__(device, coordinator)
        self._device = device
""",
            _MODULE,
            id="base_entity_other_argument",
        ),
        pytest.param(
            """
from homeassistant.helpers.update_coordinator import CoordinatorEntity

class MyEntity(CoordinatorEntity[MyCoordinator]):
    def __init__(self, coordinator: MyCoordinator) -> None:
        super().__init__(coordinator)
        self._coordinator: MyCoordinator
""",
            _MODULE,
            id="annotation_only",
        ),
        pytest.param(
            """
from homeassistant.helpers.update_coordinator import CoordinatorEntity

class MyEntity(CoordinatorEntity[MyCoordinator]):
    def __init__(self, coordinator: MyCoordinator) -> None:
        super().__init__(coordinator)
        coordinator = coordinator.secondary_coordinator
        self._secondary_coordinator = coordinator
""",
            _MODULE,
            id="parameter_reassigned",
        ),
        pytest.param(
            """
from homeassistant.helpers.update_coordinator import CoordinatorEntity

class LeftEntity(CoordinatorEntity[MyCoordinator]):
    def __init__(self, primary: MyCoordinator, secondary: MyCoordinator) -> None:
        super().__init__(primary, secondary)

class RightEntity(CoordinatorEntity[MyCoordinator]):
    def __init__(self, primary: MyCoordinator, secondary: MyCoordinator) -> None:
        super().__init__(secondary)

class MyEntity(LeftEntity, RightEntity):
    def __init__(self, primary: MyCoordinator, secondary: MyCoordinator) -> None:
        super().__init__(primary, secondary)
        self._primary = primary
""",
            _MODULE,
            id="cooperative_diamond",
        ),
        pytest.param(
            """
from homeassistant.helpers.update_coordinator import CoordinatorEntity

class LeftEntity(CoordinatorEntity[MyCoordinator]):
    pass

class RightEntity(CoordinatorEntity[MyCoordinator]):
    def __init__(self, primary: MyCoordinator, secondary: MyCoordinator) -> None:
        super().__init__(secondary)

class MyEntity(LeftEntity, RightEntity):
    def __init__(self, primary: MyCoordinator, secondary: MyCoordinator) -> None:
        super().__init__(primary, secondary)
        self._primary = primary
""",
            _MODULE,
            id="diamond_init_on_second_base",
        ),
        pytest.param(
            """
from homeassistant.helpers.update_coordinator import CoordinatorEntity

class MyEntity(CoordinatorEntity[MyCoordinator]):
    def __init__(
        self, primary: MyCoordinator, secondary: MyCoordinator, use_primary: bool
    ) -> None:
        if use_primary:
            super().__init__(primary)
        else:
            super().__init__(secondary)
        self._primary = primary
""",
            _MODULE,
            id="multiple_parent_init_calls",
        ),
        pytest.param(
            """
from homeassistant.helpers.update_coordinator import CoordinatorEntity

class MyBaseEntity(CoordinatorEntity[MyCoordinator]):
    def __init__(self, primary: MyCoordinator, secondary: MyCoordinator) -> None:
        super().__init__(secondary)

class MyEntity(MyBaseEntity):
    def __init__(self, primary: MyCoordinator, secondary: MyCoordinator) -> None:
        super(MyBaseEntity, self).__init__(primary, secondary)
        self._secondary = secondary
""",
            _MODULE,
            id="super_with_arguments",
        ),
        pytest.param(
            """
from homeassistant.helpers.update_coordinator import CoordinatorEntity

class MyEntity(CoordinatorEntity[MyCoordinator]):
    def __init__(self, coordinator: MyCoordinator) -> None:
        self.coordinator = coordinator
        super().__init__(coordinator, context=self.coordinator.data)
""",
            _MODULE,
            id="assigned_before_parent_init",
        ),
        pytest.param(
            """
from homeassistant.helpers.update_coordinator import (
    BaseCoordinatorEntity,
    CoordinatorEntity,
)

class RedirectEntity(BaseCoordinatorEntity):
    def __init__(self, coordinator: MyCoordinator, context: Any = None) -> None:
        super().__init__(coordinator.secondary, context)

class MyEntity(CoordinatorEntity, RedirectEntity):
    def __init__(self, primary: MyCoordinator) -> None:
        super().__init__(primary)
        self._primary = primary
""",
            _MODULE,
            id="intermediate_init_passes_other_coordinator",
        ),
        pytest.param(
            """
from homeassistant.helpers.update_coordinator import CoordinatorEntity

class MyEntity(CoordinatorEntity):
    def __init__(self, primary: MyCoordinator, secondary: MyCoordinator) -> None:
        super().__init__(primary)
        self.coordinator = secondary
        self._primary = primary
""",
            _MODULE,
            id="coordinator_reassigned",
        ),
        pytest.param(
            """
from homeassistant.helpers.update_coordinator import CoordinatorEntity

class MyBaseEntity(CoordinatorEntity):
    def __init__(self, primary: MyCoordinator, secondary: MyCoordinator) -> None:
        super().__init__(primary)
        self.coordinator = secondary

class MyEntity(MyBaseEntity):
    def __init__(self, primary: MyCoordinator, secondary: MyCoordinator) -> None:
        super().__init__(primary, secondary)
        self._primary = primary
""",
            _MODULE,
            id="coordinator_reassigned_in_base",
        ),
        pytest.param(
            """
class MyEntity:
    def __init__(self, coordinator: MyCoordinator) -> None:
        self._coordinator = coordinator
""",
            _MODULE,
            id="not_a_coordinator_entity",
        ),
        pytest.param(
            """
from homeassistant.helpers.update_coordinator import CoordinatorEntity

class MyEntity(CoordinatorEntity[MyCoordinator]):
    def __init__(self, coordinator: MyCoordinator) -> None:
        super().__init__(coordinator)
        self._coordinator = coordinator
""",
            "homeassistant.helpers.my_helper",
            id="not_an_integration",
        ),
    ],
)
def test_no_warning(
    linter: UnittestLinter,
    checker: CoordinatorEntityRedundantCoordinatorChecker,
    code: str,
    module_name: str,
) -> None:
    """Test cases that should not trigger a warning."""
    root = astroid.parse(code, module_name)

    with assert_no_messages(linter):
        walk_checker(linter, checker, root)


@pytest.mark.parametrize(
    ("code", "args"),
    [
        pytest.param(
            """
from homeassistant.components.climate import ClimateEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

class MyEntity(CoordinatorEntity[MyCoordinator], ClimateEntity):
    def __init__(self, coordinator: MyCoordinator, device: Device) -> None:
        super().__init__(coordinator)
        self._coordinator = coordinator
""",
            ("use it instead of `self._coordinator`",),
            id="super_init",
        ),
        pytest.param(
            """
from homeassistant.helpers.update_coordinator import CoordinatorEntity

class MyEntity(CoordinatorEntity[MyCoordinator]):
    def __init__(self, coordinator: MyCoordinator) -> None:
        super().__init__(coordinator)
        self._coordinator: MyCoordinator = coordinator
""",
            ("use it instead of `self._coordinator`",),
            id="annotated",
        ),
        pytest.param(
            """
from homeassistant.helpers.update_coordinator import CoordinatorEntity

class MyEntity(CoordinatorEntity[MyCoordinator]):
    def __init__(self, data_handler: MyCoordinator) -> None:
        super().__init__(coordinator=data_handler)
        self.data_handler = data_handler
""",
            ("use it instead of `self.data_handler`",),
            id="other_name_keyword",
        ),
        pytest.param(
            """
from homeassistant.helpers.update_coordinator import CoordinatorEntity

class MyEntity(CoordinatorEntity[MyCoordinator]):
    def __init__(self, coordinator: MyCoordinator) -> None:
        CoordinatorEntity.__init__(self, coordinator)
        self._coordinator = coordinator
""",
            ("use it instead of `self._coordinator`",),
            id="explicit_coordinator_entity_init",
        ),
        pytest.param(
            """
from homeassistant.helpers.update_coordinator import CoordinatorEntity

class MyBaseEntity(CoordinatorEntity[MyCoordinator]):
    def __init__(self, device: Device, hub: MyCoordinator) -> None:
        super().__init__(hub)

class MyEntity(MyBaseEntity):
    def __init__(self, device: Device, coordinator: MyCoordinator) -> None:
        super().__init__(device, coordinator)
        self._coordinator = coordinator
""",
            ("use it instead of `self._coordinator`",),
            id="through_base_entity",
        ),
        pytest.param(
            """
from homeassistant.helpers.update_coordinator import CoordinatorEntity

class MyEntity(CoordinatorEntity[MyCoordinator]):
    def __init__(self, coordinator: MyCoordinator) -> None:
        super().__init__(coordinator)
        self.coordinator = coordinator
""",
            ("remove this assignment",),
            id="same_attribute",
        ),
    ],
)
def test_redundant_coordinator(
    linter: UnittestLinter,
    checker: CoordinatorEntityRedundantCoordinatorChecker,
    code: str,
    args: tuple[str],
) -> None:
    """Test storing the coordinator passed to CoordinatorEntity is flagged."""
    root = astroid.parse(code, _MODULE)
    entity = root.body[-1]
    assign = next(entity.nodes_of_class(nodes.AssignAttr)).parent

    with assert_adds_messages(
        linter,
        MessageTest(
            msg_id="home-assistant-coordinator-entity-redundant-coordinator",
            node=assign,
            args=args,
            line=assign.lineno,
            col_offset=assign.col_offset,
            end_line=assign.end_lineno,
            end_col_offset=assign.end_col_offset,
        ),
    ):
        walk_checker(linter, checker, root)
