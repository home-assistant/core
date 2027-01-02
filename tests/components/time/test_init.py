"""The tests for the time component."""

from datetime import time
from types import ModuleType

import pytest
from pytest_homeassistant.common import (
    import_and_test_deprecated_constant_enum,
    setup_test_component_platform,
)

from homeassistant.components import time as time_module
from homeassistant.components.time import DOMAIN, TimeService, TimeServiceArgument
from homeassistant.const import CONF_PLATFORM, EntityStateAttribute, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from .common import MockTimeEntity


async def test_date(hass: HomeAssistant) -> None:
    """Test time entity."""
    entity = MockTimeEntity(
        name="test",
        unique_id="unique_time",
        native_value=time(1, 2, 3),
    )
    setup_test_component_platform(hass, DOMAIN, [entity])

    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {CONF_PLATFORM: "test"}})
    await hass.async_block_till_done()

    state = hass.states.get("time.test")
    assert state.state == "01:02:03"
    assert state.attributes == {EntityStateAttribute.FRIENDLY_NAME: "test"}

    await hass.services.async_call(
        DOMAIN,
        TimeService.SET_VALUE,
        {
            TimeServiceArgument.TIME: time(2, 3, 4),
            TargetKey.ENTITY_ID: "time.test",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get("time.test")
    assert state.state == "02:03:04"

    date_entity = MockTimeEntity(native_value=None)
    assert date_entity.state is None
    assert date_entity.state_attributes is None


@pytest.mark.parametrize(
    "module",
    [
        pytest.param(time_module, id="time"),
        pytest.param(time_module.const, id="time.const"),
    ],
)
def test_deprecated_constants(
    caplog: pytest.LogCaptureFixture,
    module: ModuleType,
) -> None:
    """Test deprecated constants."""
    import_and_test_deprecated_constant_enum(
        caplog, module, TimeService.SET_VALUE, "SERVICE_", "2028.2.0"
    )


def test_deprecated_core_constant_reexports(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the deprecated re-exports of core constants."""
    import_and_test_deprecated_constant_enum(
        caplog, time_module, TimeServiceArgument.TIME, "ATTR_", "2028.2.0"
    )
