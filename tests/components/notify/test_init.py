"""The tests for notify entity platform."""

import copy
from types import ModuleType
from typing import Any
from unittest.mock import MagicMock

import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockEntity,
    MockModule,
    import_and_test_deprecated_constant_enum,
    mock_integration,
    mock_platform,
    mock_restore_cache,
    setup_test_component_platform,
)

from homeassistant.components import notify
from homeassistant.components.notify import (
    DOMAIN,
    NotifyEntity,
    NotifyEntityDescription,
    NotifyEntityFeature,
    NotifyService,
    NotifyServiceArgument,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError

TEST_KWARGS = {NotifyServiceArgument.MESSAGE: "Test message"}
TEST_KWARGS_TITLE = {
    NotifyServiceArgument.MESSAGE: "Test message",
    NotifyServiceArgument.TITLE: "My title",
}


class MockNotifyEntity(MockEntity, NotifyEntity):
    """Mock Email notitier entity to use in tests."""

    send_message_mock_calls = MagicMock()

    async def async_send_message(
        self, message: str, title: str | None = None, **kwargs: Any
    ) -> None:
        """Send a notification message."""
        self.send_message_mock_calls(message, title=title)


class MockNotifyEntityNonAsync(MockEntity, NotifyEntity):
    """Mock Email notitier entity to use in tests."""

    send_message_mock_calls = MagicMock()

    def send_message(
        self, message: str, title: str | None = None, **kwargs: Any
    ) -> None:
        """Send a notification message."""
        self.send_message_mock_calls(message, title=title)


class MockNotifyEntitySyncKwargs(MockEntity, NotifyEntity):
    """Mock sync notify entity that records keyword arguments."""

    def __init__(self, **values: Any) -> None:
        """Initialize the entity."""
        super().__init__(**values)
        self.send_message_mock_calls = MagicMock()

    def send_message(
        self, message: str, title: str | None = None, **kwargs: Any
    ) -> None:
        """Send a notification message."""
        self.send_message_mock_calls(message, title=title, **kwargs)


class MockNotifyEntityWithException(MockEntity, NotifyEntity):
    """Mock Email notitier entity to use in tests."""

    send_message_mock_calls = MagicMock()

    async def async_send_message(
        self, message: str, title: str | None = None, **kwargs: Any
    ) -> None:
        """Send a notification message."""
        self.send_message_mock_calls(message, title=title)
        raise HomeAssistantError


async def help_async_setup_entry_init(
    hass: HomeAssistant, config_entry: ConfigEntry
) -> None:
    """Set up test config entry."""
    await hass.config_entries.async_forward_entry_setups(
        config_entry, [Platform.NOTIFY]
    )


async def help_async_unload_entry(
    hass: HomeAssistant, config_entry: ConfigEntry
) -> None:
    """Unload test config emntry."""
    await hass.config_entries.async_unload_platforms_or_raise(
        config_entry, [Platform.NOTIFY]
    )


@pytest.mark.parametrize(
    "entity",
    [
        MockNotifyEntityNonAsync(name="test", entity_id="notify.test"),
        MockNotifyEntity(name="test", entity_id="notify.test"),
    ],
    ids=["non_async", "async"],
)
async def test_send_message_service(
    hass: HomeAssistant, config_flow_fixture: None, entity: NotifyEntity
) -> None:
    """Test send_message service."""

    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=help_async_setup_entry_init,
            async_unload_entry=help_async_unload_entry,
        ),
    )
    setup_test_component_platform(hass, DOMAIN, [entity], from_config_entry=True)
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    state = hass.states.get("notify.test")
    assert state.state is STATE_UNKNOWN

    await hass.services.async_call(
        DOMAIN,
        NotifyService.SEND_MESSAGE,
        copy.deepcopy(TEST_KWARGS) | {"entity_id": "notify.test"},
        blocking=True,
    )
    await hass.async_block_till_done()

    entity.send_message_mock_calls.assert_called_once()
    entity.send_message_mock_calls.reset_mock()

    # Test schema: `None` message fails
    with pytest.raises(probatio.Invalid) as exc:
        await hass.services.async_call(
            notify.DOMAIN,
            NotifyService.SEND_MESSAGE,
            {"entity_id": "notify.test", NotifyServiceArgument.MESSAGE: None},
        )
    assert str(exc.value) == "string value is None at 'message'"
    entity.send_message_mock_calls.assert_not_called()

    # Test schema: No message fails
    with pytest.raises(probatio.Invalid) as exc:
        await hass.services.async_call(
            notify.DOMAIN, NotifyService.SEND_MESSAGE, {"entity_id": "notify.test"}
        )
    assert str(exc.value) == "required key not provided at 'message'"
    entity.send_message_mock_calls.assert_not_called()

    # Test unloading the entry succeeds
    assert await hass.config_entries.async_unload(config_entry.entry_id)


@pytest.mark.parametrize(
    "entity",
    [
        MockNotifyEntityNonAsync(
            name="test",
            entity_id="notify.test",
            supported_features=NotifyEntityFeature.TITLE,
        ),
        MockNotifyEntity(
            name="test",
            entity_id="notify.test",
            supported_features=NotifyEntityFeature.TITLE,
        ),
    ],
    ids=["non_async", "async"],
)
async def test_send_message_service_with_title(
    hass: HomeAssistant, config_flow_fixture: None, entity: NotifyEntity
) -> None:
    """Test send_message service."""

    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=help_async_setup_entry_init,
            async_unload_entry=help_async_unload_entry,
        ),
    )
    setup_test_component_platform(hass, DOMAIN, [entity], from_config_entry=True)
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    state = hass.states.get("notify.test")
    assert state.state is STATE_UNKNOWN

    await hass.services.async_call(
        DOMAIN,
        NotifyService.SEND_MESSAGE,
        copy.deepcopy(TEST_KWARGS_TITLE) | {"entity_id": "notify.test"},
        blocking=True,
    )
    await hass.async_block_till_done()

    entity.send_message_mock_calls.assert_called_once_with(
        TEST_KWARGS_TITLE[NotifyServiceArgument.MESSAGE],
        title=TEST_KWARGS_TITLE[NotifyServiceArgument.TITLE],
    )


async def test_send_message_exception(
    hass: HomeAssistant, config_flow_fixture: None
) -> None:
    """Test send_message service."""

    entity = MockNotifyEntityWithException(
        name="test",
        entity_id="notify.test",
        supported_features=NotifyEntityFeature.TITLE,
    )

    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=help_async_setup_entry_init,
            async_unload_entry=help_async_unload_entry,
        ),
    )
    setup_test_component_platform(hass, DOMAIN, [entity], from_config_entry=True)
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    state = hass.states.get("notify.test")
    assert state.state is STATE_UNKNOWN

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            NotifyService.SEND_MESSAGE,
            copy.deepcopy(TEST_KWARGS_TITLE) | {"entity_id": "notify.test"},
            blocking=True,
        )
    await hass.async_block_till_done()

    entity.send_message_mock_calls.assert_called_once_with(
        TEST_KWARGS_TITLE[NotifyServiceArgument.MESSAGE],
        title=TEST_KWARGS_TITLE[NotifyServiceArgument.TITLE],
    )

    # assert last notification timestamp has not been updated
    state = hass.states.get("notify.test")
    assert state.state is STATE_UNKNOWN


@pytest.mark.parametrize(
    ("state", "init_state"),
    [
        ("2021-01-01T23:59:59+00:00", "2021-01-01T23:59:59+00:00"),
        (STATE_UNAVAILABLE, STATE_UNKNOWN),
    ],
)
async def test_restore_state(
    hass: HomeAssistant, config_flow_fixture: None, state: str, init_state: str
) -> None:
    """Test we restore state integration."""
    mock_restore_cache(hass, (State("notify.test", state),))

    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=help_async_setup_entry_init,
        ),
    )

    entity = MockNotifyEntity(name="test", entity_id="notify.test")
    setup_test_component_platform(hass, DOMAIN, [entity], from_config_entry=True)

    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    state = hass.states.get("notify.test")
    assert state is not None
    assert state.state is init_state


async def test_name(hass: HomeAssistant, config_flow_fixture: None) -> None:
    """Test notify name."""

    mock_platform(hass, "test.config_flow")
    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=help_async_setup_entry_init,
        ),
    )

    # Unnamed notify entity -> no name
    entity1 = NotifyEntity()
    entity1.entity_id = "notify.test1"

    # Unnamed notify entity and has_entity_name True -> unnamed
    entity2 = NotifyEntity()
    entity2.entity_id = "notify.test3"
    entity2._attr_has_entity_name = True

    # Named notify entity and has_entity_name True -> named
    entity3 = NotifyEntity()
    entity3.entity_id = "notify.test4"
    entity3.entity_description = NotifyEntityDescription("test", has_entity_name=True)

    setup_test_component_platform(
        hass, DOMAIN, [entity1, entity2, entity3], from_config_entry=True
    )

    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity1.entity_id)
    assert state
    assert state.attributes == {"supported_features": NotifyEntityFeature(0)}

    state = hass.states.get(entity2.entity_id)
    assert state
    assert state.attributes == {"supported_features": NotifyEntityFeature(0)}

    state = hass.states.get(entity3.entity_id)
    assert state
    assert state.attributes == {"supported_features": NotifyEntityFeature(0)}


@pytest.mark.freeze_time("2021-01-01T23:59:59+00:00")
async def test_async_record_notification(
    hass: HomeAssistant, config_flow_fixture: None
) -> None:
    """Test record notification."""

    entity = MockNotifyEntity(name="test", entity_id="notify.test")
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=help_async_setup_entry_init,
            async_unload_entry=help_async_unload_entry,
        ),
    )
    setup_test_component_platform(hass, DOMAIN, [entity], from_config_entry=True)
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    state = hass.states.get("notify.test")
    assert state.state is STATE_UNKNOWN

    entity._async_record_notification()

    state = hass.states.get("notify.test")
    assert state.state == "2021-01-01T23:59:59+00:00"


@pytest.mark.freeze_time("2021-01-01T23:59:59+00:00")
async def test_record_notification(
    hass: HomeAssistant, config_flow_fixture: None
) -> None:
    """Test record notification thread-safe."""

    entity = MockNotifyEntity(name="test", entity_id="notify.test")
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=help_async_setup_entry_init,
            async_unload_entry=help_async_unload_entry,
        ),
    )
    setup_test_component_platform(hass, DOMAIN, [entity], from_config_entry=True)
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    state = hass.states.get("notify.test")
    assert state.state is STATE_UNKNOWN

    await hass.async_add_executor_job(entity._record_notification)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get("notify.test")
    assert state.state == "2021-01-01T23:59:59+00:00"


@pytest.mark.parametrize(
    "module",
    [
        pytest.param(notify, id="notify"),
        pytest.param(notify.const, id="notify.const"),
    ],
)
@pytest.mark.parametrize(
    ("replacement", "prefix"),
    [
        pytest.param(NotifyServiceArgument.DATA, "ATTR_", id="ATTR_DATA"),
        pytest.param(NotifyServiceArgument.MESSAGE, "ATTR_", id="ATTR_MESSAGE"),
        pytest.param(NotifyServiceArgument.TARGET, "ATTR_", id="ATTR_TARGET"),
        pytest.param(NotifyServiceArgument.TITLE, "ATTR_", id="ATTR_TITLE"),
        pytest.param(NotifyService.NOTIFY, "SERVICE_", id="SERVICE_NOTIFY"),
        pytest.param(
            NotifyService.PERSISTENT_NOTIFICATION,
            "SERVICE_",
            id="SERVICE_PERSISTENT_NOTIFICATION",
        ),
        pytest.param(NotifyService.SEND_MESSAGE, "SERVICE_", id="SERVICE_SEND_MESSAGE"),
    ],
)
def test_deprecated_constants(
    caplog: pytest.LogCaptureFixture,
    module: ModuleType,
    replacement: NotifyService | NotifyServiceArgument,
    prefix: str,
) -> None:
    """Test deprecated constants."""
    import_and_test_deprecated_constant_enum(
        caplog, module, replacement, prefix, "2028.2.0"
    )


@pytest.mark.usefixtures("config_flow_fixture")
@pytest.mark.parametrize(
    ("supported_features", "expected_title"),
    [
        pytest.param(NotifyEntityFeature.TITLE, "My title", id="title"),
        pytest.param(NotifyEntityFeature(0), None, id="no_title"),
    ],
)
async def test_async_send_message_forwards_kwargs(
    hass: HomeAssistant,
    supported_features: NotifyEntityFeature,
    expected_title: str | None,
) -> None:
    """Test the base async_send_message forwards extra keyword arguments."""
    entity = MockNotifyEntitySyncKwargs(
        name="test", entity_id="notify.test", supported_features=supported_features
    )
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    mock_integration(
        hass,
        MockModule(
            "test",
            async_setup_entry=help_async_setup_entry_init,
            async_unload_entry=help_async_unload_entry,
        ),
    )
    setup_test_component_platform(hass, DOMAIN, [entity], from_config_entry=True)
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    await entity.async_send_message("Test message", "My title", extra="value")

    entity.send_message_mock_calls.assert_called_once_with(
        "Test message", title=expected_title, extra="value"
    )
