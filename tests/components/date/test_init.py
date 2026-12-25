"""The tests for the date component."""

from datetime import date
from enum import StrEnum
from types import ModuleType

import pytest
from pytest_homeassistant.common import (
    import_and_test_deprecated_constant_enum,
    setup_test_component_platform,
)

from homeassistant.components import date as date_module
from homeassistant.components.date import (
    DOMAIN,
    DateService,
    DateServiceArgument,
    const as date_const,
)
from homeassistant.const import CONF_PLATFORM, EntityStateAttribute, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from .common import MockDateEntity


async def test_date(hass: HomeAssistant) -> None:
    """Test date entity."""
    entity = MockDateEntity(
        name="test",
        unique_id="unique_date",
        native_value=date(2020, 1, 1),
    )
    setup_test_component_platform(hass, DOMAIN, [entity])

    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {CONF_PLATFORM: "test"}})
    await hass.async_block_till_done()

    state = hass.states.get("date.test")
    assert state.state == "2020-01-01"
    assert state.attributes == {EntityStateAttribute.FRIENDLY_NAME: "test"}

    await hass.services.async_call(
        DOMAIN,
        DateService.SET_VALUE,
        {DateServiceArgument.DATE: date(2021, 1, 1), TargetKey.ENTITY_ID: "date.test"},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get("date.test")
    assert state.state == "2021-01-01"

    date_entity = MockDateEntity(native_value=None)
    assert date_entity.state is None
    assert date_entity.state_attributes is None


@pytest.mark.parametrize(
    ("module", "replacement", "constant_prefix"),
    [
        pytest.param(
            date_module, DateService.SET_VALUE, "SERVICE_", id="SERVICE_SET_VALUE"
        ),
        pytest.param(
            date_const,
            DateService.SET_VALUE,
            "SERVICE_",
            id="const-SERVICE_SET_VALUE",
        ),
        pytest.param(date_module, DateServiceArgument.DATE, "ATTR_", id="ATTR_DATE"),
    ],
)
def test_deprecated_constants(
    caplog: pytest.LogCaptureFixture,
    module: ModuleType,
    replacement: StrEnum,
    constant_prefix: str,
) -> None:
    """Test deprecated constants."""
    import_and_test_deprecated_constant_enum(
        caplog, module, replacement, constant_prefix, "2028.2.0"
    )
