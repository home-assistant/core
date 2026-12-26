"""Test Zeroconf multiple instance protection."""

from collections.abc import Callable
from typing import Self
from unittest.mock import Mock, patch

import pytest
from pytest_homeassistant.common import extract_stack_to_frame

from homeassistant.components.zeroconf import async_get_instance
from homeassistant.components.zeroconf.usage import install_multiple_zeroconf_catcher
from homeassistant.const import EVENT_HOMEASSISTANT_CLOSE
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

DOMAIN = "zeroconf"


class MockZeroconf:
    """Mock Zeroconf class."""

    def __init__(self, *args, **kwargs) -> None:
        """Initialize the mock."""

    def __new__(cls, *args, **kwargs) -> Self:
        """Return the shared instance."""


@pytest.mark.usefixtures("mock_async_zeroconf", "mock_zeroconf")
async def test_multiple_zeroconf_instances(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test creating multiple zeroconf throws without an integration."""
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {}})

    zeroconf_instance = await async_get_instance(hass)

    with patch("zeroconf.Zeroconf", MockZeroconf):
        install_multiple_zeroconf_catcher(zeroconf_instance)

        new_zeroconf_instance = MockZeroconf()
        assert new_zeroconf_instance == zeroconf_instance

        assert "Zeroconf" in caplog.text


@pytest.mark.usefixtures("mock_async_zeroconf", "mock_zeroconf")
async def test_multiple_zeroconf_instances_gives_shared(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test creating multiple zeroconf gives the shared instance to an integration."""
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {}})

    zeroconf_instance = await async_get_instance(hass)

    with patch("zeroconf.Zeroconf", MockZeroconf):
        install_multiple_zeroconf_catcher(zeroconf_instance)

        correct_frame = Mock(
            filename="/config/custom_components/burncpu/light.py",
            lineno="23",
            line="self.light.is_on",
        )
        with (
            patch(
                "homeassistant.helpers.frame.linecache.getline",
                return_value=correct_frame.line,
            ),
            patch(
                "homeassistant.helpers.frame.get_current_frame",
                return_value=extract_stack_to_frame(
                    [
                        Mock(
                            filename="/home/dev/homeassistant/core.py",
                            lineno="23",
                            line="do_something()",
                        ),
                        correct_frame,
                        Mock(
                            filename="/home/dev/homeassistant/components/zeroconf/usage.py",
                            lineno="23",
                            line="self.light.is_on",
                        ),
                        Mock(
                            filename="/home/dev/mdns/lights.py",
                            lineno="2",
                            line="something()",
                        ),
                    ]
                ),
            ),
        ):
            assert MockZeroconf() == zeroconf_instance

        assert "custom_components/burncpu/light.py" in caplog.text
        assert "23" in caplog.text
        assert "self.light.is_on" in caplog.text


class _MockZeroconfBase:
    """Base for the mock Zeroconf classes."""

    created_by_custom_new = False

    def __init__(self, *args, **kwargs) -> None:
        """Initialize the mock."""
        self.args = args
        self.kwargs = kwargs


def _make_class_with_own_new() -> type:
    """Return a fresh mock Zeroconf class that defines its own __new__."""

    class MockZeroconfOwnNew(_MockZeroconfBase):
        """Mock Zeroconf class that defines its own __new__."""

        def __new__(cls, *args, **kwargs) -> Self:
            """Create the instance and mark it."""
            instance = super().__new__(cls)
            instance.created_by_custom_new = True
            return instance

    return MockZeroconfOwnNew


def _make_class_with_base_new() -> type:
    """Return a fresh mock Zeroconf class whose base class defines __new__."""

    class MockZeroconfBaseWithNew(_MockZeroconfBase):
        """Base class that defines __new__."""

        def __new__(cls, *args, **kwargs) -> Self:
            """Create the instance and mark it."""
            instance = super().__new__(cls)
            instance.created_by_custom_new = True
            return instance

    class MockZeroconfBaseNew(MockZeroconfBaseWithNew):
        """Mock Zeroconf class that inherits __new__ from its base."""

    return MockZeroconfBaseNew


def _make_class_with_object_new() -> type:
    """Return a fresh mock Zeroconf class that inherits __new__ from object."""

    class MockZeroconfObjectNew(_MockZeroconfBase):
        """Mock Zeroconf class that inherits __new__ from object."""

    return MockZeroconfObjectNew


MAKE_CLASS_PARAMS = [
    pytest.param(_make_class_with_own_new, True, id="own_new"),
    pytest.param(_make_class_with_base_new, True, id="base_new"),
    pytest.param(_make_class_with_object_new, False, id="object_new"),
]


@pytest.mark.parametrize(("make_class", "created_by_custom_new"), MAKE_CLASS_PARAMS)
def test_disabled_catcher_creates_new_instance(
    caplog: pytest.LogCaptureFixture,
    make_class: Callable[[], type],
    created_by_custom_new: bool,
) -> None:
    """Test a disabled catcher lets new Zeroconf instances be created."""
    # A fresh class per test, as the catcher patches it permanently
    zc_class = make_class()
    shared_instance = Mock()

    with patch("zeroconf.Zeroconf", zc_class):
        disable = install_multiple_zeroconf_catcher(shared_instance)
        disable()

        new_instance = zc_class("arg", key="value")

    assert isinstance(new_instance, zc_class)
    assert new_instance.created_by_custom_new is created_by_custom_new
    assert new_instance.args == ("arg",)
    assert new_instance.kwargs == {"key": "value"}
    assert "Zeroconf" not in caplog.text


@pytest.mark.parametrize(("make_class", "created_by_custom_new"), MAKE_CLASS_PARAMS)
async def test_catcher_installed_again_after_disable(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    make_class: Callable[[], type],
    created_by_custom_new: bool,
) -> None:
    """Test installing the catcher again on top of a disabled one, as recovery mode does."""
    zc_class = make_class()
    first_shared = Mock()
    second_shared = Mock()

    with patch("zeroconf.Zeroconf", zc_class):
        disable_first = install_multiple_zeroconf_catcher(first_shared)
        disable_first()
        disable_second = install_multiple_zeroconf_catcher(second_shared)

        assert zc_class() is second_shared
        assert "attempted to create another Zeroconf instance" in caplog.text

        disable_second()
        new_instance = zc_class("arg", key="value")

    assert isinstance(new_instance, zc_class)
    assert new_instance.created_by_custom_new is created_by_custom_new
    assert new_instance.args == ("arg",)
    assert new_instance.kwargs == {"key": "value"}


@pytest.mark.usefixtures("mock_async_zeroconf", "mock_zeroconf")
async def test_close_disables_catcher(hass: HomeAssistant) -> None:
    """Test the catcher is disabled when the shared instance is closed."""
    disable = Mock()
    with patch(
        "homeassistant.components.zeroconf.install_multiple_zeroconf_catcher",
        return_value=disable,
    ):
        assert await async_setup_component(hass, DOMAIN, {DOMAIN: {}})
        await async_get_instance(hass)

    disable.assert_not_called()

    hass.bus.async_fire(EVENT_HOMEASSISTANT_CLOSE)
    await hass.async_block_till_done()

    disable.assert_called_once_with()
