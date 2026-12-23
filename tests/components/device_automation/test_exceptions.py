"""Test device automation exceptions."""

from collections.abc import Callable
import copy
import pickle
from typing import Any

import probatio
import pytest

from homeassistant.components.device_automation import InvalidDeviceAutomationConfig
from homeassistant.exceptions import HomeAssistantError


def _translated_error(**kwargs: Any) -> InvalidDeviceAutomationConfig:
    """Return a translated error."""
    return InvalidDeviceAutomationConfig(
        translation_domain="homeassistant",
        translation_key="service_not_found",
        translation_placeholders={"domain": "test", "service": "missing"},
        **kwargs,
    )


def test_is_invalid_and_home_assistant_error() -> None:
    """Test the error can be caught as both base classes."""
    with pytest.raises(probatio.Invalid):
        raise InvalidDeviceAutomationConfig("bad")
    with pytest.raises(HomeAssistantError):
        raise InvalidDeviceAutomationConfig("bad")


def test_message() -> None:
    """Test the message of an untranslated error."""
    err = InvalidDeviceAutomationConfig("Unknown device 'abc'")

    assert err.msg == "Unknown device 'abc'"
    assert err.error_message == "Unknown device 'abc'"
    assert err.path == []
    assert str(err) == "Unknown device 'abc'"


def test_no_message() -> None:
    """Test the error can be raised without arguments."""
    with pytest.raises(InvalidDeviceAutomationConfig) as exc_info:
        raise InvalidDeviceAutomationConfig

    assert exc_info.value.msg == ""
    assert str(exc_info.value) == ""


def test_path() -> None:
    """Test the path is in the text, also when prepended after it was read."""
    err = InvalidDeviceAutomationConfig("Unknown device 'abc'", path=["device_id"])
    assert str(err) == "Unknown device 'abc' at 'device_id'"

    err.prepend(["triggers", 0])

    assert err.path == ["triggers", 0, "device_id"]
    assert err.error_message == "Unknown device 'abc'"
    assert str(err) == "Unknown device 'abc' at 'triggers[0].device_id'"


@pytest.mark.usefixtures("hass")
def test_translated_message() -> None:
    """Test the message of a translated error is the translation, not the key."""
    err = _translated_error()
    assert str(err) == "Action test.missing not found"

    err.prepend([0])

    assert err.msg == "Action test.missing not found"
    assert err.error_message == "Action test.missing not found"
    assert str(err) == "Action test.missing not found at '[0]'"
    assert err.translation_domain == "homeassistant"
    assert err.translation_key == "service_not_found"
    assert err.translation_placeholders == {"domain": "test", "service": "missing"}


@pytest.mark.parametrize(
    "copy_error",
    [
        pytest.param(copy.copy, id="copy"),
        pytest.param(
            lambda err: pickle.loads(pickle.dumps(err)),  # noqa: S301
            id="pickle",
        ),
    ],
)
@pytest.mark.usefixtures("hass")
def test_copy(
    copy_error: Callable[
        [InvalidDeviceAutomationConfig], InvalidDeviceAutomationConfig
    ],
) -> None:
    """Test the path and the translation are kept by a copy."""
    err = copy_error(_translated_error(path=["device_id"]))

    assert type(err) is InvalidDeviceAutomationConfig
    assert err.path == ["device_id"]
    assert err.translation_domain == "homeassistant"
    assert err.translation_key == "service_not_found"
    assert err.translation_placeholders == {"domain": "test", "service": "missing"}
    assert str(err) == "Action test.missing not found at 'device_id'"
