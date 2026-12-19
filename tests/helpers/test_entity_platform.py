"""Tests for the EntityPlatform helper."""

import asyncio
from collections.abc import Callable, Iterable
from datetime import timedelta
import logging
import types
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock, Mock, patch

import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockEntity,
    MockEntityPlatform,
    MockPlatform,
    RegistryEntryWithDefaults,
    async_fire_time_changed,
    mock_platform,
    mock_registry,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.config_entries import ConfigEntry, ConfigSubentryData
from homeassistant.const import (
    ATTR_FRIENDLY_NAME,
    EVENT_HOMEASSISTANT_STARTED,
    PERCENTAGE,
    EntityCategory,
)
from homeassistant.core import (
    CoreState,
    Event,
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, PlatformNotReady
from homeassistant.helpers import (
    area_registry as ar,
    config_validation as cv,
    device_registry as dr,
    entity_platform,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity, async_generate_entity_id
from homeassistant.helpers.entity_component import (
    DEFAULT_SCAN_INTERVAL,
    EntityComponent,
)
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
)
from homeassistant.helpers.service import async_get_all_descriptions
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.util import dt as dt_util

_LOGGER = logging.getLogger(__name__)
DOMAIN = "test_domain"


async def test_polling_only_updates_entities_it_should_poll(
    hass: HomeAssistant,
) -> None:
    """Test the polling of only updated entities."""
    component = EntityComponent(_LOGGER, DOMAIN, hass, timedelta(seconds=20))
    await component.async_setup({})

    no_poll_ent = MockEntity(should_poll=False)
    no_poll_ent.async_update = Mock()
    poll_ent = MockEntity(should_poll=True)
    poll_ent.async_update = Mock()

    await component.async_add_entities([no_poll_ent, poll_ent])

    no_poll_ent.async_update.reset_mock()
    poll_ent.async_update.reset_mock()

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=20))
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not no_poll_ent.async_update.called
    assert poll_ent.async_update.called


async def test_polling_check_works_if_entity_add_fails(
    hass: HomeAssistant,
) -> None:
    """Test the polling check works if an entity add fails."""
    component = EntityComponent(_LOGGER, DOMAIN, hass, timedelta(seconds=20))
    await component.async_setup({})

    class MockEntityNeedsSelfHassInShouldPoll(MockEntity):
        """Mock entity that needs self.hass in should_poll."""

        @property
        def should_poll(self) -> bool:
            """Return True if entity has to be polled."""
            return self.hass.data is not None

    working_poll_ent = MockEntityNeedsSelfHassInShouldPoll(should_poll=True)
    # pylint: disable-next=attribute-defined-outside-init
    working_poll_ent.async_update = AsyncMock()
    broken_poll_ent = MockEntityNeedsSelfHassInShouldPoll(should_poll=True)
    # pylint: disable-next=attribute-defined-outside-init
    broken_poll_ent.async_update = AsyncMock(side_effect=Exception("Broken"))

    await component.async_add_entities(
        [broken_poll_ent, working_poll_ent], update_before_add=True
    )

    working_poll_ent.async_update.reset_mock()
    broken_poll_ent.async_update.reset_mock()

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=20))
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not broken_poll_ent.async_update.called
    assert working_poll_ent.async_update.called


async def test_polling_disabled_by_config_entry(hass: HomeAssistant) -> None:
    """Test the polling of only updated entities."""
    entity_platform = MockEntityPlatform(hass)
    entity_platform.config_entry = MockConfigEntry(pref_disable_polling=True)

    poll_ent = MockEntity(should_poll=True)

    await entity_platform.async_add_entities([poll_ent])
    assert entity_platform._async_polling_timer is None


async def test_polling_updates_entities_with_exception(hass: HomeAssistant) -> None:
    """Test the updated entities that not break with an exception."""
    component = EntityComponent(_LOGGER, DOMAIN, hass, timedelta(seconds=20))
    await component.async_setup({})

    update_ok = []
    update_err = []

    def update_mock() -> None:
        """Mock normal update."""
        update_ok.append(None)

    def update_mock_err() -> None:
        """Mock error update."""
        update_err.append(None)
        raise AssertionError("Fake error update")

    ent1 = MockEntity(should_poll=True)
    ent1.update = update_mock_err
    ent2 = MockEntity(should_poll=True)
    ent2.update = update_mock
    ent3 = MockEntity(should_poll=True)
    ent3.update = update_mock
    ent4 = MockEntity(should_poll=True)
    ent4.update = update_mock

    await component.async_add_entities([ent1, ent2, ent3, ent4])

    update_ok.clear()
    update_err.clear()

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=20))
    await hass.async_block_till_done(wait_background_tasks=True)

    assert len(update_ok) == 3
    assert len(update_err) == 1


async def test_update_state_adds_entities(hass: HomeAssistant) -> None:
    """Test if updating poll entities cause an entity to be added works."""
    component = EntityComponent(_LOGGER, DOMAIN, hass)
    await component.async_setup({})

    ent1 = MockEntity()
    ent2 = MockEntity(should_poll=True)

    await component.async_add_entities([ent2])
    assert len(hass.states.async_entity_ids()) == 1
    ent2.update = lambda *_: component.add_entities([ent1])

    async_fire_time_changed(hass, dt_util.utcnow() + DEFAULT_SCAN_INTERVAL)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert len(hass.states.async_entity_ids()) == 2


async def test_update_state_adds_entities_with_update_before_add_true(
    hass: HomeAssistant,
) -> None:
    """Test if call update before add to state machine."""
    component = EntityComponent(_LOGGER, DOMAIN, hass)
    await component.async_setup({})

    ent = MockEntity()
    ent.update = Mock(spec_set=True)

    await component.async_add_entities([ent], True)
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids()) == 1
    assert ent.update.called


async def test_update_state_adds_entities_with_update_before_add_false(
    hass: HomeAssistant,
) -> None:
    """Test if not call update before add to state machine."""
    component = EntityComponent(_LOGGER, DOMAIN, hass)
    await component.async_setup({})

    ent = MockEntity()
    ent.update = Mock(spec_set=True)

    await component.async_add_entities([ent], False)
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids()) == 1
    assert not ent.update.called


@pytest.mark.usefixtures("disable_translations_once")
async def test_set_scan_interval_via_platform(hass: HomeAssistant) -> None:
    """Test the setting of the scan interval via platform."""

    def platform_setup(
        hass: HomeAssistant,
        config: ConfigType,
        add_entities: AddEntitiesCallback,
        discovery_info: DiscoveryInfoType | None = None,
    ) -> None:
        """Test the platform setup."""
        add_entities([MockEntity(should_poll=True)])

    platform = MockPlatform(setup_platform=platform_setup)
    platform.SCAN_INTERVAL = timedelta(seconds=30)

    mock_platform(hass, "platform.test_domain", platform)

    component = EntityComponent(_LOGGER, DOMAIN, hass)

    with patch.object(hass.loop, "call_later") as mock_track:
        await component.async_setup({DOMAIN: {"platform": "platform"}})

        await hass.async_block_till_done()
    poll_calls = [
        call
        for call in mock_track.call_args_list
        if getattr(call.args[1], "__name__", None) == "_async_handle_interval_callback"
    ]
    assert len(poll_calls) == 1
    assert poll_calls[0].args[0] == 30.0


async def test_adding_entities_with_generator_and_thread_callback(
    hass: HomeAssistant,
) -> None:
    """Test generator in add_entities that calls thread method.

    We should make sure we resolve the generator to a list before passing
    it into an async context.
    """
    component = EntityComponent(_LOGGER, DOMAIN, hass)
    await component.async_setup({})

    def create_entity(number: int) -> MockEntity:
        """Create entity helper."""
        entity = MockEntity(unique_id=f"unique{number}")
        entity.entity_id = async_generate_entity_id(DOMAIN + ".{}", "Number", hass=hass)
        return entity

    await component.async_add_entities(create_entity(i) for i in range(2))


@pytest.mark.usefixtures("disable_translations_once")
async def test_platform_slow_setup_cancel_warning(hass: HomeAssistant) -> None:
    """Test slow setup warning timer is scheduled and cancelled on success."""
    platform = MockPlatform()

    mock_platform(hass, "platform.test_domain", platform)

    component = EntityComponent(_LOGGER, DOMAIN, hass)

    call_at_handles: list[tuple[tuple, MagicMock]] = []

    def mock_call_at(*args: Any, **kwargs: Any) -> MagicMock:
        handle = MagicMock()
        call_at_handles.append((args, handle))
        return handle

    with patch.object(hass.loop, "call_at", side_effect=mock_call_at):
        await component.async_setup({DOMAIN: {"platform": "platform"}})
        await hass.async_block_till_done()
        assert call_at_handles

        # Find the platform setup warning by matching the exact format string
        warn_args, warn_handle = next(
            (args, handle)
            for args, handle in call_at_handles
            if len(args) >= 3
            and args[1] == _LOGGER.warning
            and args[2] == "Setup of %s platform %s is taking over %s seconds."
        )

        assert warn_args[0] - hass.loop.time() == pytest.approx(
            entity_platform.SLOW_SETUP_WARNING, 0.5
        )
        assert warn_handle.cancel.call_count == 1


async def test_platform_slow_setup_timeout(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that platform setup is aborted after SLOW_SETUP_MAX_WAIT."""
    with patch.object(entity_platform, "SLOW_SETUP_MAX_WAIT", 0):
        called = []

        async def setup_platform(*args):
            called.append(1)
            await asyncio.sleep(0.1)

        platform = MockPlatform(async_setup_platform=setup_platform)
        component = EntityComponent(_LOGGER, DOMAIN, hass)
        mock_platform(hass, "test_platform.test_domain", platform)
        await component.async_setup({DOMAIN: {"platform": "test_platform"}})
        await hass.async_block_till_done()
        assert len(called) == 1
        assert "test_platform.test_domain" not in hass.config.components
        assert "test_platform is taking longer than 0 seconds" in caplog.text

    # Cleanup lingering (setup_platform) task after test is done
    await asyncio.sleep(0.1)


async def test_updated_state_used_for_entity_id(hass: HomeAssistant) -> None:
    """Test that first update results used for entity ID generation."""
    component = EntityComponent(_LOGGER, DOMAIN, hass)
    await component.async_setup({})

    class MockEntityNameFetcher(MockEntity):
        """Mock entity that fetches a friendly name."""

        async def async_update(self):
            """Mock update that assigns a name."""
            self._values["name"] = "Living Room"

    await component.async_add_entities([MockEntityNameFetcher()], True)

    entity_ids = hass.states.async_entity_ids()
    assert len(entity_ids) == 1
    assert entity_ids[0] == "test_domain.living_room"


async def test_parallel_updates_async_platform(hass: HomeAssistant) -> None:
    """Test async platform does not have parallel_updates limit by default."""
    platform = MockPlatform()

    mock_platform(hass, "platform.test_domain", platform)

    component = EntityComponent(_LOGGER, DOMAIN, hass)
    component._platforms = {}

    await component.async_setup({DOMAIN: {"platform": "platform"}})
    await hass.async_block_till_done()

    handle = list(component._platforms.values())[-1]
    assert handle.parallel_updates is None

    class AsyncEntity(MockEntity):
        """Mock entity that has async_update."""

        async def async_update(self):
            pass

    entity = AsyncEntity()
    await handle.async_add_entities([entity])
    assert entity.parallel_updates is None
    assert handle._update_in_sequence is False


async def test_parallel_updates_async_platform_with_constant(
    hass: HomeAssistant,
) -> None:
    """Test async platform can set parallel_updates limit."""
    platform = MockPlatform()
    platform.PARALLEL_UPDATES = 2

    mock_platform(hass, "platform.test_domain", platform)

    component = EntityComponent(_LOGGER, DOMAIN, hass)
    component._platforms = {}

    await component.async_setup({DOMAIN: {"platform": "platform"}})
    await hass.async_block_till_done()

    handle = list(component._platforms.values())[-1]

    class AsyncEntity(MockEntity):
        """Mock entity that has async_update."""

        async def async_update(self):
            pass

    entity = AsyncEntity()
    await handle.async_add_entities([entity])
    assert entity.parallel_updates is not None
    assert entity.parallel_updates._value == 2
    assert handle._update_in_sequence is False


async def test_parallel_updates_sync_platform(hass: HomeAssistant) -> None:
    """Test sync platform parallel_updates default set to 1."""
    platform = MockPlatform()

    mock_platform(hass, "platform.test_domain", platform)

    component = EntityComponent(_LOGGER, DOMAIN, hass)
    component._platforms = {}

    await component.async_setup({DOMAIN: {"platform": "platform"}})
    await hass.async_block_till_done()

    handle = list(component._platforms.values())[-1]

    class SyncEntity(MockEntity):
        """Mock entity that has update."""

        async def update(self):
            pass

    entity = SyncEntity()
    await handle.async_add_entities([entity])
    assert entity.parallel_updates is not None
    assert entity.parallel_updates._value == 1


async def test_parallel_updates_no_update_method(hass: HomeAssistant) -> None:
    """Test platform parallel_updates default set to 0."""
    platform = MockPlatform()

    mock_platform(hass, "platform.test_domain", platform)

    component = EntityComponent(_LOGGER, DOMAIN, hass)
    component._platforms = {}

    await component.async_setup({DOMAIN: {"platform": "platform"}})
    await hass.async_block_till_done()

    handle = list(component._platforms.values())[-1]

    entity = MockEntity()
    await handle.async_add_entities([entity])
    assert entity.parallel_updates is None


async def test_parallel_updates_sync_platform_with_constant(
    hass: HomeAssistant,
) -> None:
    """Test sync platform can set parallel_updates limit."""
    platform = MockPlatform()
    platform.PARALLEL_UPDATES = 2

    mock_platform(hass, "platform.test_domain", platform)

    component = EntityComponent(_LOGGER, DOMAIN, hass)
    component._platforms = {}

    await component.async_setup({DOMAIN: {"platform": "platform"}})
    await hass.async_block_till_done()

    handle = list(component._platforms.values())[-1]

    class SyncEntity(MockEntity):
        """Mock entity that has update."""

        async def update(self):
            pass

    entity = SyncEntity()
    await handle.async_add_entities([entity])
    assert entity.parallel_updates is not None
    assert entity.parallel_updates._value == 2


async def test_parallel_updates_async_platform_updates_in_parallel(
    hass: HomeAssistant,
) -> None:
    """Test an async platform is updated in parallel."""
    platform = MockPlatform()

    mock_platform(hass, "async_platform.test_domain", platform)

    component = EntityComponent(_LOGGER, DOMAIN, hass)
    component._platforms = {}

    await component.async_setup({DOMAIN: {"platform": "async_platform"}})
    await hass.async_block_till_done()

    handle = list(component._platforms.values())[-1]
    updating = []
    peak_update_count = 0

    class AsyncEntity(MockEntity):
        """Mock entity that has async_update."""

        async def async_update(self):
            pass

        async def async_update_ha_state(self, *args: Any, **kwargs: Any) -> None:
            nonlocal peak_update_count
            updating.append(self.entity_id)
            await asyncio.sleep(0)
            peak_update_count = max(len(updating), peak_update_count)
            await asyncio.sleep(0)
            updating.remove(self.entity_id)

    entity1 = AsyncEntity()
    entity2 = AsyncEntity()
    entity3 = AsyncEntity()

    await handle.async_add_entities([entity1, entity2, entity3])

    assert entity1.parallel_updates is None
    assert entity2.parallel_updates is None
    assert entity3.parallel_updates is None

    assert handle._update_in_sequence is False

    await handle._async_update_entity_states()
    assert peak_update_count > 1


async def test_parallel_updates_sync_platform_updates_in_sequence(
    hass: HomeAssistant,
) -> None:
    """Test a sync platform is updated in sequence."""
    platform = MockPlatform()

    mock_platform(hass, "platform.test_domain", platform)

    component = EntityComponent(_LOGGER, DOMAIN, hass)
    component._platforms = {}

    await component.async_setup({DOMAIN: {"platform": "platform"}})
    await hass.async_block_till_done()

    handle = list(component._platforms.values())[-1]
    updating = []
    peak_update_count = 0

    class SyncEntity(MockEntity):
        """Mock entity that has update."""

        def update(self):
            pass

        async def async_update_ha_state(self, *args: Any, **kwargs: Any) -> None:
            nonlocal peak_update_count
            updating.append(self.entity_id)
            await asyncio.sleep(0)
            peak_update_count = max(len(updating), peak_update_count)
            await asyncio.sleep(0)
            updating.remove(self.entity_id)

    entity1 = SyncEntity()
    entity2 = SyncEntity()
    entity3 = SyncEntity()

    await handle.async_add_entities([entity1, entity2, entity3])
    assert entity1.parallel_updates is not None
    assert entity1.parallel_updates._value == 1
    assert entity2.parallel_updates is not None
    assert entity2.parallel_updates._value == 1
    assert entity3.parallel_updates is not None
    assert entity3.parallel_updates._value == 1

    assert handle._update_in_sequence is True

    await handle._async_update_entity_states()
    assert peak_update_count == 1


async def test_updates_in_sequence_skip_removed_entity(hass: HomeAssistant) -> None:
    """Test an entity removed during a sequential update is not updated."""
    platform = MockPlatform()

    mock_platform(hass, "platform.test_domain", platform)

    component = EntityComponent(_LOGGER, DOMAIN, hass)
    component._platforms = {}

    await component.async_setup({DOMAIN: {"platform": "platform"}})
    await hass.async_block_till_done()

    handle = list(component._platforms.values())[-1]
    updated: list[str] = []

    class SyncEntity(MockEntity):
        """Mock entity that has update."""

        def update(self) -> None:
            pass

        async def async_update_ha_state(self, *args: Any, **kwargs: Any) -> None:
            updated.append(self.entity_id)
            if self is entity1:
                await entity2.async_remove()

    entity1 = SyncEntity(name="first")
    entity2 = SyncEntity(name="second")
    entity3 = SyncEntity(name="third")

    await handle.async_add_entities([entity1, entity2, entity3])
    assert handle._update_in_sequence is True

    await handle._async_update_entity_states()
    assert updated == [entity1.entity_id, entity3.entity_id]


async def test_raise_error_on_update(hass: HomeAssistant) -> None:
    """Test the add entity if they raise an error on update."""
    updates = []
    component = EntityComponent(_LOGGER, DOMAIN, hass)
    await component.async_setup({})
    entity1 = MockEntity(name="test_1")
    entity2 = MockEntity(name="test_2")

    def _raise() -> None:
        """Raise an exception."""
        raise AssertionError

    entity1.update = _raise
    entity2.update = lambda: updates.append(1)

    await component.async_add_entities([entity1, entity2], True)

    assert len(updates) == 1
    assert 1 in updates

    assert entity1.hass is None
    assert entity1.platform is None
    assert entity2.hass is not None
    assert entity2.platform is not None


async def test_async_remove_with_platform(hass: HomeAssistant) -> None:
    """Remove an entity from a platform."""
    component = EntityComponent(_LOGGER, DOMAIN, hass)
    await component.async_setup({})
    entity1 = MockEntity(name="test_1")
    await component.async_add_entities([entity1])
    assert len(hass.states.async_entity_ids()) == 1
    await entity1.async_remove()
    assert len(hass.states.async_entity_ids()) == 0


async def test_async_remove_with_platform_update_finishes(hass: HomeAssistant) -> None:
    """Remove an entity when an update finishes after its been removed."""
    component = EntityComponent(_LOGGER, DOMAIN, hass)
    await component.async_setup({})
    entity1 = MockEntity(name="test_1")
    entity2 = MockEntity(name="test_1")

    async def _delayed_update(*args, **kwargs):
        update_called.set()
        await update_done.wait()

    entity1.async_update = _delayed_update
    entity2.async_update = _delayed_update

    # Add, remove, and make sure no updates
    # cause the entity to reappear after removal and
    # that we can add another entity with the same entity_id
    for entity in (entity1, entity2):
        update_called = asyncio.Event()
        update_done = asyncio.Event()
        await component.async_add_entities([entity])
        assert hass.states.async_entity_ids() == ["test_domain.test_1"]
        entity.async_write_ha_state()
        assert hass.states.get(entity.entity_id) is not None
        task = asyncio.create_task(entity.async_update_ha_state(True))
        await update_called.wait()
        await entity.async_remove()
        assert hass.states.async_entity_ids() == []
        update_done.set()
        await task
        assert hass.states.async_entity_ids() == []


async def test_not_adding_duplicate_entities_with_unique_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test for not adding duplicate entities.

    Also test that the entity registry is not updated for duplicates.
    """
    caplog.set_level(logging.ERROR)
    component = EntityComponent(_LOGGER, DOMAIN, hass)
    await component.async_setup({})

    ent1 = MockEntity(name="test1", unique_id="not_very_unique")
    await component.async_add_entities([ent1])

    assert len(hass.states.async_entity_ids()) == 1
    assert not caplog.text

    ent2 = MockEntity(name="test2", unique_id="not_very_unique")
    await component.async_add_entities([ent2])
    assert "test1" in caplog.text
    assert DOMAIN in caplog.text

    ent3 = MockEntity(
        name="test2", entity_id="test_domain.test3", unique_id="not_very_unique"
    )
    await component.async_add_entities([ent3])
    assert "test1" in caplog.text
    assert "test3" in caplog.text
    assert DOMAIN in caplog.text

    assert ent2.hass is None
    assert ent2.platform is None
    assert len(hass.states.async_entity_ids()) == 1

    # test the entity name was not updated
    entry = entity_registry.async_get_or_create(DOMAIN, DOMAIN, "not_very_unique")
    assert entry.original_name == "test1"


async def test_using_prescribed_entity_id(hass: HomeAssistant) -> None:
    """Test for using predefined entity ID."""
    component = EntityComponent(_LOGGER, DOMAIN, hass)
    await component.async_setup({})
    await component.async_add_entities(
        [MockEntity(name="bla", entity_id="test_domain.world")]
    )
    assert "test_domain.world" in hass.states.async_entity_ids()


async def test_using_prescribed_entity_id_with_unique_id(hass: HomeAssistant) -> None:
    """Test for amending predefined entity ID because currently exists."""
    component = EntityComponent(_LOGGER, DOMAIN, hass)
    await component.async_setup({})

    await component.async_add_entities([MockEntity(entity_id="test_domain.world")])
    await component.async_add_entities(
        [MockEntity(entity_id="test_domain.world", unique_id="bla")]
    )

    assert "test_domain.world_2" in hass.states.async_entity_ids()


async def test_using_prescribed_entity_id_which_is_registered(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test not allowing predefined entity ID that already registered."""
    component = EntityComponent(_LOGGER, DOMAIN, hass)
    await component.async_setup({})
    # Register test_domain.world
    entity_registry.async_get_or_create(
        DOMAIN, "test", "1234", suggested_object_id="world"
    )

    # This entity_id will be rewritten
    await component.async_add_entities([MockEntity(entity_id="test_domain.world")])

    assert "test_domain.world_2" in hass.states.async_entity_ids()


async def test_name_which_conflict_with_registered(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test not generating conflicting entity ID based on name."""
    component = EntityComponent(_LOGGER, DOMAIN, hass)
    await component.async_setup({})

    # Register test_domain.world
    entity_registry.async_get_or_create(
        DOMAIN, "test", "1234", suggested_object_id="world"
    )

    await component.async_add_entities([MockEntity(name="world")])

    assert "test_domain.world_2" in hass.states.async_entity_ids()


async def test_entity_with_name_and_entity_id_getting_registered(
    hass: HomeAssistant,
) -> None:
    """Ensure that entity ID is used for registration."""
    component = EntityComponent(_LOGGER, DOMAIN, hass)
    await component.async_setup({})
    await component.async_add_entities(
        [MockEntity(unique_id="1234", name="bla", entity_id="test_domain.world")]
    )
    assert "test_domain.world" in hass.states.async_entity_ids()


async def test_overriding_name_from_registry(hass: HomeAssistant) -> None:
    """Test that we can override a name via the Entity Registry."""
    component = EntityComponent(_LOGGER, DOMAIN, hass)
    await component.async_setup({})
    mock_registry(
        hass,
        {
            "test_domain.world": RegistryEntryWithDefaults(
                entity_id="test_domain.world",
                unique_id="1234",
                # Using component.async_add_entities is equal to platform "domain"
                platform="test_domain",
                name="Overridden",
            )
        },
    )
    await component.async_add_entities(
        [MockEntity(unique_id="1234", name="Device Name")]
    )

    state = hass.states.get("test_domain.world")
    assert state is not None
    assert state.name == "Overridden"


async def test_registry_respect_entity_namespace(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test that the registry respects entity namespace."""
    platform = MockEntityPlatform(hass, entity_namespace="ns")
    entity = MockEntity(unique_id="1234", name="Device Name")
    await platform.async_add_entities([entity])
    assert entity.entity_id == "test_domain.ns_device_name"


async def test_registry_respect_entity_disabled(hass: HomeAssistant) -> None:
    """Test that the registry respects entity disabled."""
    mock_registry(
        hass,
        {
            "test_domain.world": RegistryEntryWithDefaults(
                entity_id="test_domain.world",
                unique_id="1234",
                # Using component.async_add_entities is equal to platform "domain"
                platform="test_platform",
                disabled_by=er.RegistryEntryDisabler.USER,
            )
        },
    )
    platform = MockEntityPlatform(hass)
    entity = MockEntity(unique_id="1234")
    await platform.async_add_entities([entity])
    assert entity.entity_id == "test_domain.world"
    assert hass.states.async_entity_ids() == []


async def test_entity_limit_per_config_entry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the number of enabled entities per config entry is limited."""
    config_entry = MockConfigEntry()
    config_entry.add_to_hass(hass)
    platform = MockEntityPlatform(hass)
    platform.config_entry = config_entry

    with patch.object(entity_platform, "MAX_ENABLED_ENTITIES_PER_CONFIG_ENTRY", 2):
        await platform.async_add_entities(
            [
                MockEntity(unique_id="1", name="ent1"),
                MockEntity(unique_id="2", name="ent2"),
            ]
        )
        assert len(hass.states.async_entity_ids()) == 2
        assert "Reached the maximum" not in caplog.text

        # Adding another enabled entity is rejected once the limit is reached
        await platform.async_add_entities([MockEntity(unique_id="3", name="ent3")])

    assert len(hass.states.async_entity_ids()) == 2
    assert hass.states.get("test_domain.ent3") is None
    assert (
        entity_registry.async_get_entity_id("test_domain", "test_platform", "3") is None
    )
    assert "Reached the maximum of 2 enabled entities" in caplog.text
    assert "please create a bug report at" in caplog.text


async def test_entity_limit_per_config_entry_warns_once(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the over-limit warning is only logged once per episode."""
    config_entry = MockConfigEntry()
    config_entry.add_to_hass(hass)
    platform = MockEntityPlatform(hass)
    platform.config_entry = config_entry

    with patch.object(entity_platform, "MAX_ENABLED_ENTITIES_PER_CONFIG_ENTRY", 1):
        await platform.async_add_entities([MockEntity(unique_id="1", name="ent1")])
        await platform.async_add_entities(
            [
                MockEntity(unique_id="2", name="ent2"),
                MockEntity(unique_id="3", name="ent3"),
            ]
        )

    assert caplog.text.count("Reached the maximum of 1 enabled entities") == 1

    # Resetting the platform starts a new warning episode
    caplog.clear()
    await platform.async_reset()
    with patch.object(entity_platform, "MAX_ENABLED_ENTITIES_PER_CONFIG_ENTRY", 1):
        await platform.async_add_entities([MockEntity(unique_id="4", name="ent4")])
    assert "Reached the maximum of 1 enabled entities" in caplog.text


async def test_entity_limit_per_config_entry_ignores_disabled_entities(
    hass: HomeAssistant,
) -> None:
    """Test entities disabled by default don't count towards the limit."""
    config_entry = MockConfigEntry()
    config_entry.add_to_hass(hass)
    platform = MockEntityPlatform(hass)
    platform.config_entry = config_entry

    with patch.object(entity_platform, "MAX_ENABLED_ENTITIES_PER_CONFIG_ENTRY", 1):
        await platform.async_add_entities(
            [
                MockEntity(
                    unique_id="1",
                    name="ent1",
                    entity_registry_enabled_default=False,
                ),
                MockEntity(
                    unique_id="2",
                    name="ent2",
                    entity_registry_enabled_default=False,
                ),
                MockEntity(unique_id="3", name="ent3"),
            ]
        )

    # The two disabled entities don't count, so the enabled one is still added
    assert hass.states.get("test_domain.ent3") is not None


async def test_entity_limit_per_config_entry_frees_slot_when_disabled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a new entity can be added after the count drops below the limit."""
    config_entry = MockConfigEntry()
    config_entry.add_to_hass(hass)
    platform = MockEntityPlatform(hass)
    platform.config_entry = config_entry

    with patch.object(entity_platform, "MAX_ENABLED_ENTITIES_PER_CONFIG_ENTRY", 1):
        await platform.async_add_entities([MockEntity(unique_id="1", name="ent1")])
        await platform.async_add_entities([MockEntity(unique_id="2", name="ent2")])
        assert hass.states.get("test_domain.ent2") is None

        # Disabling the first entity frees up a slot
        entity_registry.async_update_entity(
            "test_domain.ent1", disabled_by=er.RegistryEntryDisabler.USER
        )
        await platform.async_add_entities([MockEntity(unique_id="3", name="ent3")])

    assert hass.states.get("test_domain.ent3") is not None


@pytest.mark.parametrize(
    "filler_ids",
    [
        pytest.param([], id="below_limit"),
        pytest.param(["2"], id="at_limit"),
    ],
)
async def test_entity_limit_per_config_entry_allows_enabling_disabled_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    filler_ids: list[str],
) -> None:
    """Test a user can enable a disabled entity regardless of the limit."""
    config_entry = MockConfigEntry()
    config_entry.add_to_hass(hass)
    platform = MockEntityPlatform(hass)
    platform.config_entry = config_entry

    with patch.object(entity_platform, "MAX_ENABLED_ENTITIES_PER_CONFIG_ENTRY", 1):
        # Register a disabled-by-default entity; fillers optionally reach the limit
        await platform.async_add_entities(
            [
                MockEntity(
                    unique_id="1",
                    name="ent1",
                    entity_registry_enabled_default=False,
                ),
                *(MockEntity(unique_id=uid, name=f"ent{uid}") for uid in filler_ids),
            ]
        )

    entity_id = entity_registry.async_get_entity_id("test_domain", "test_platform", "1")
    assert entity_id is not None
    assert hass.states.get("test_domain.ent1") is None

    # The user enables the disabled entity
    entity_registry.async_update_entity(entity_id, disabled_by=None)

    # Re-adding the now-enabled entity, e.g. after a reload, adds it because it is
    # already registered, even when this pushes the count over the limit
    with patch.object(entity_platform, "MAX_ENABLED_ENTITIES_PER_CONFIG_ENTRY", 1):
        await platform.async_add_entities([MockEntity(unique_id="1", name="ent1")])

    assert hass.states.get("test_domain.ent1") is not None
    assert "Reached the maximum" not in caplog.text


async def test_entity_limit_per_config_entry_allows_existing_entities(
    hass: HomeAssistant,
) -> None:
    """Test already registered entities can still be added when at the limit."""
    config_entry = MockConfigEntry()
    config_entry.add_to_hass(hass)
    platform = MockEntityPlatform(hass)
    platform.config_entry = config_entry

    with patch.object(entity_platform, "MAX_ENABLED_ENTITIES_PER_CONFIG_ENTRY", 1):
        await platform.async_add_entities([MockEntity(unique_id="1", name="ent1")])
        await platform.async_reset()

        # Re-adding the same entity while at the limit must still work
        await platform.async_add_entities([MockEntity(unique_id="1", name="ent1")])

    assert hass.states.get("test_domain.ent1") is not None


async def test_entity_limit_per_config_entry_is_shared_across_platforms(
    hass: HomeAssistant,
) -> None:
    """Test the limit is shared by all platforms of a config entry."""
    config_entry = MockConfigEntry()
    config_entry.add_to_hass(hass)
    platform1 = MockEntityPlatform(
        hass, domain="domain1", platform_name="test_platform"
    )
    platform1.config_entry = config_entry
    platform2 = MockEntityPlatform(
        hass, domain="domain2", platform_name="test_platform"
    )
    platform2.config_entry = config_entry

    with patch.object(entity_platform, "MAX_ENABLED_ENTITIES_PER_CONFIG_ENTRY", 1):
        await platform1.async_add_entities([MockEntity(unique_id="1", name="ent1")])
        await platform2.async_add_entities([MockEntity(unique_id="2", name="ent2")])

    assert hass.states.get("domain1.ent1") is not None
    assert hass.states.get("domain2.ent2") is None


async def test_entity_limit_not_applied_without_config_entry(
    hass: HomeAssistant,
) -> None:
    """Test the limit does not apply to platforms without a config entry."""
    platform = MockEntityPlatform(hass)

    with patch.object(entity_platform, "MAX_ENABLED_ENTITIES_PER_CONFIG_ENTRY", 1):
        await platform.async_add_entities(
            [
                MockEntity(unique_id="1", name="ent1"),
                MockEntity(unique_id="2", name="ent2"),
            ]
        )

    assert hass.states.get("test_domain.ent1") is not None
    assert hass.states.get("test_domain.ent2") is not None


@pytest.mark.parametrize("domain", sorted(entity_platform.ENTITY_LIMIT_EXEMPT_DOMAINS))
async def test_entity_limit_not_applied_to_exempt_domains(
    hass: HomeAssistant,
    domain: str,
) -> None:
    """Test protocol integrations are exempt from the entity limit."""
    config_entry = MockConfigEntry(domain=domain)
    config_entry.add_to_hass(hass)
    platform = MockEntityPlatform(hass)
    platform.config_entry = config_entry

    with patch.object(entity_platform, "MAX_ENABLED_ENTITIES_PER_CONFIG_ENTRY", 1):
        await platform.async_add_entities(
            [
                MockEntity(unique_id="1", name="ent1"),
                MockEntity(unique_id="2", name="ent2"),
            ]
        )

    assert hass.states.get("test_domain.ent1") is not None
    assert hass.states.get("test_domain.ent2") is not None


async def test_unique_id_conflict_has_priority_over_disabled_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that an entity that is not unique has priority over a disabled entity."""
    component = EntityComponent(_LOGGER, DOMAIN, hass)
    await component.async_setup({})
    entity1 = MockEntity(
        name="test1", unique_id="not_very_unique", enabled_by_default=False
    )
    entity2 = MockEntity(
        name="test2", unique_id="not_very_unique", enabled_by_default=False
    )
    await component.async_add_entities([entity1])
    await component.async_add_entities([entity2])

    assert len(hass.states.async_entity_ids()) == 1
    assert "Platform test_domain does not generate unique IDs." in caplog.text
    assert entity1.registry_entry is not None
    assert entity2.registry_entry is None
    # test the entity name was not updated
    entry = entity_registry.async_get_or_create(DOMAIN, DOMAIN, "not_very_unique")
    assert entry.original_name == "test1"


async def test_entity_registry_updates_name(hass: HomeAssistant) -> None:
    """Test that updates on the entity registry update platform entities."""
    registry = mock_registry(
        hass,
        {
            "test_domain.world": RegistryEntryWithDefaults(
                entity_id="test_domain.world",
                unique_id="1234",
                # Using component.async_add_entities is equal to platform "domain"
                platform="test_platform",
                name="before update",
            )
        },
    )
    platform = MockEntityPlatform(hass)
    entity = MockEntity(unique_id="1234")
    await platform.async_add_entities([entity])

    state = hass.states.get("test_domain.world")
    assert state is not None
    assert state.name == "before update"

    registry.async_update_entity("test_domain.world", name="after update")
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    state = hass.states.get("test_domain.world")
    assert state.name == "after update"


async def test_setup_entry(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test we can setup an entry."""

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities([MockEntity(name="test1", unique_id="unique1")])
        async_add_entities(
            [MockEntity(name="test2", unique_id="unique2")],
            config_subentry_id="mock-subentry-id-1",
        )

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    config_entry = MockConfigEntry(
        entry_id="super-mock-id",
        subentries_data=(
            ConfigSubentryData(
                data={},
                subentry_id="mock-subentry-id-1",
                subentry_type="test",
                title="Mock title",
                unique_id="test",
            ),
        ),
    )
    config_entry.add_to_hass(hass)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    assert await entity_platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()
    full_name = f"{config_entry.domain}.{entity_platform.domain}"
    assert full_name in hass.config.components
    assert len(hass.states.async_entity_ids()) == 2
    assert len(entity_registry.entities) == 2

    entity_registry_entry = entity_registry.entities["test_domain.test1"]
    assert entity_registry_entry.config_entry_id == "super-mock-id"
    assert entity_registry_entry.config_subentry_id is None

    entity_registry_entry = entity_registry.entities["test_domain.test2"]
    assert entity_registry_entry.config_entry_id == "super-mock-id"
    assert entity_registry_entry.config_subentry_id == "mock-subentry-id-1"


async def test_setup_entry_platform_not_ready(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test when an entry is not ready yet."""
    async_setup_entry = Mock(side_effect=PlatformNotReady)
    platform = MockPlatform(async_setup_entry=async_setup_entry)
    config_entry = MockConfigEntry()
    ent_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    with patch.object(entity_platform, "async_call_later") as mock_call_later:
        assert await ent_platform.async_setup_entry(config_entry)

    full_name = f"{config_entry.domain}.{ent_platform.domain}"
    assert full_name not in hass.config.components
    assert len(async_setup_entry.mock_calls) == 1
    assert "Platform test not ready yet" in caplog.text
    assert len(mock_call_later.mock_calls) == 1


async def test_setup_entry_platform_not_ready_with_message(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test when an entry is not ready yet that includes a message."""
    async_setup_entry = Mock(side_effect=PlatformNotReady("lp0 on fire"))
    platform = MockPlatform(async_setup_entry=async_setup_entry)
    config_entry = MockConfigEntry()
    ent_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    with patch.object(entity_platform, "async_call_later") as mock_call_later:
        assert await ent_platform.async_setup_entry(config_entry)

    full_name = f"{config_entry.domain}.{ent_platform.domain}"
    assert full_name not in hass.config.components
    assert len(async_setup_entry.mock_calls) == 1

    assert "Platform test not ready yet" in caplog.text
    assert "lp0 on fire" in caplog.text
    assert len(mock_call_later.mock_calls) == 1


async def test_setup_entry_platform_not_ready_from_exception(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test entry not ready yet includes the causing exception string."""
    original_exception = HomeAssistantError("The device dropped the connection")
    platform_exception = PlatformNotReady()
    platform_exception.__cause__ = original_exception

    async_setup_entry = Mock(side_effect=platform_exception)
    platform = MockPlatform(async_setup_entry=async_setup_entry)
    config_entry = MockConfigEntry()
    ent_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    with patch.object(entity_platform, "async_call_later") as mock_call_later:
        assert await ent_platform.async_setup_entry(config_entry)

    full_name = f"{config_entry.domain}.{ent_platform.domain}"
    assert full_name not in hass.config.components
    assert len(async_setup_entry.mock_calls) == 1

    assert "Platform test not ready yet" in caplog.text
    assert "The device dropped the connection" in caplog.text
    assert len(mock_call_later.mock_calls) == 1


async def test_reset_cancels_retry_setup(hass: HomeAssistant) -> None:
    """Test that resetting a platform will cancel scheduled a setup retry."""
    async_setup_entry = Mock(side_effect=PlatformNotReady)
    platform = MockPlatform(async_setup_entry=async_setup_entry)
    config_entry = MockConfigEntry()
    ent_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    with patch.object(entity_platform, "async_call_later") as mock_call_later:
        assert await ent_platform.async_setup_entry(config_entry)

    assert len(mock_call_later.mock_calls) == 1
    assert len(mock_call_later.return_value.mock_calls) == 0
    assert ent_platform._async_cancel_retry_setup is not None

    await ent_platform.async_reset()

    assert len(mock_call_later.return_value.mock_calls) == 1
    assert ent_platform._async_cancel_retry_setup is None


async def test_reset_cancels_retry_setup_when_not_started(hass: HomeAssistant) -> None:
    """Test resetting a platform cancels setup retry when not yet started."""
    hass.set_state(CoreState.starting)
    async_setup_entry = Mock(side_effect=PlatformNotReady)
    initial_listeners = hass.bus.async_listeners()[EVENT_HOMEASSISTANT_STARTED]

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    config_entry = MockConfigEntry()
    ent_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    assert await ent_platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()
    assert (
        hass.bus.async_listeners()[EVENT_HOMEASSISTANT_STARTED] == initial_listeners + 1
    )
    assert ent_platform._async_cancel_retry_setup is not None

    await ent_platform.async_reset()
    await hass.async_block_till_done()
    assert hass.bus.async_listeners()[EVENT_HOMEASSISTANT_STARTED] == initial_listeners
    assert ent_platform._async_cancel_retry_setup is None


async def test_stop_shutdown_cancels_retry_setup_and_interval_listener(
    hass: HomeAssistant,
) -> None:
    """Test that shutdown will cancel scheduled a setup retry and interval listener."""
    async_setup_entry = Mock(side_effect=PlatformNotReady)
    platform = MockPlatform(async_setup_entry=async_setup_entry)
    config_entry = MockConfigEntry()
    ent_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    with patch.object(entity_platform, "async_call_later") as mock_call_later:
        assert await ent_platform.async_setup_entry(config_entry)

    assert len(mock_call_later.mock_calls) == 1
    assert len(mock_call_later.return_value.mock_calls) == 0
    assert ent_platform._async_cancel_retry_setup is not None

    ent_platform.async_shutdown()

    assert len(mock_call_later.return_value.mock_calls) == 1
    assert ent_platform._async_polling_timer is None
    assert ent_platform._async_cancel_retry_setup is None


async def test_not_fails_with_adding_empty_entities_(hass: HomeAssistant) -> None:
    """Test for not fails on empty entities list."""
    component = EntityComponent(_LOGGER, DOMAIN, hass)

    await component.async_add_entities([])

    assert len(hass.states.async_entity_ids()) == 0


async def test_entity_registry_updates_entity_id(hass: HomeAssistant) -> None:
    """Test that updates on the entity registry update platform entities."""
    registry = mock_registry(
        hass,
        {
            "test_domain.world": RegistryEntryWithDefaults(
                entity_id="test_domain.world",
                unique_id="1234",
                # Using component.async_add_entities is equal to platform "domain"
                platform="test_platform",
                name="Some name",
            )
        },
    )
    platform = MockEntityPlatform(hass)
    entity = MockEntity(unique_id="1234")
    await platform.async_add_entities([entity])

    state = hass.states.get("test_domain.world")
    assert state is not None
    assert state.name == "Some name"

    registry.async_update_entity(
        "test_domain.world", new_entity_id="test_domain.planet"
    )
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    assert hass.states.get("test_domain.world") is None
    assert hass.states.get("test_domain.planet") is not None


async def test_entity_registry_updates_invalid_entity_id(hass: HomeAssistant) -> None:
    """Test that we can't update to an invalid entity id."""
    registry = mock_registry(
        hass,
        {
            "test_domain.world": RegistryEntryWithDefaults(
                entity_id="test_domain.world",
                unique_id="1234",
                # Using component.async_add_entities is equal to platform "domain"
                platform="test_platform",
                name="Some name",
            ),
            "test_domain.existing": RegistryEntryWithDefaults(
                entity_id="test_domain.existing",
                unique_id="5678",
                platform="test_platform",
            ),
        },
    )
    platform = MockEntityPlatform(hass)
    entity = MockEntity(unique_id="1234")
    await platform.async_add_entities([entity])

    state = hass.states.get("test_domain.world")
    assert state is not None
    assert state.name == "Some name"

    with pytest.raises(ValueError):
        registry.async_update_entity(
            "test_domain.world", new_entity_id="test_domain.existing"
        )

    with pytest.raises(ValueError):
        registry.async_update_entity(
            "test_domain.world", new_entity_id="invalid_entity_id"
        )

    with pytest.raises(ValueError):
        registry.async_update_entity(
            "test_domain.world", new_entity_id="diff_domain.world"
        )

    await hass.async_block_till_done()
    await hass.async_block_till_done()

    assert hass.states.get("test_domain.world") is not None
    assert hass.states.get("invalid_entity_id") is None
    assert hass.states.get("diff_domain.world") is None


def _run_in_event_dispatch(hass: HomeAssistant, func: Callable[[], None]) -> None:
    """Run func from an event listener, registry events it fires are queued."""

    @callback
    def _listener(event: Event) -> None:
        func()

    unsub = hass.bus.async_listen("test_event", _listener)
    hass.bus.async_fire("test_event")
    unsub()


def _rename_twice(registry: er.EntityRegistry) -> None:
    registry.async_update_entity(
        "test_domain.world", new_entity_id="test_domain.planet"
    )
    registry.async_update_entity(
        "test_domain.planet", new_entity_id="test_domain.globe", name="Globe"
    )


def _rename_then_remove(registry: er.EntityRegistry) -> None:
    registry.async_update_entity(
        "test_domain.world", new_entity_id="test_domain.planet"
    )
    registry.async_remove("test_domain.planet")


def _update_then_remove(registry: er.EntityRegistry) -> None:
    registry.async_update_entity("test_domain.world", name="Planet")
    registry.async_remove("test_domain.world")


@pytest.mark.parametrize(
    ("registry_changes", "expected_entity_ids"),
    [
        pytest.param(_rename_twice, ["test_domain.globe"], id="rename_twice"),
        pytest.param(_rename_then_remove, [], id="rename_then_remove"),
        pytest.param(_update_then_remove, [], id="update_then_remove"),
    ],
)
async def test_entity_registry_updates_queued_events(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    registry_changes: Callable[[er.EntityRegistry], None],
    expected_entity_ids: list[str],
) -> None:
    """Test registry events delivered after the entry was changed again."""
    entity_registry.async_get_or_create(
        DOMAIN, "test_platform", "1234", suggested_object_id="world"
    )
    platform = MockEntityPlatform(hass)
    await platform.async_add_entities([MockEntity(unique_id="1234")])
    assert hass.states.get("test_domain.world") is not None

    _run_in_event_dispatch(hass, lambda: registry_changes(entity_registry))
    await hass.async_block_till_done()

    assert hass.states.async_entity_ids(DOMAIN) == expected_entity_ids


async def test_entity_registry_updates_queued_rename_chain(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test an entity follows a rename chain applied while events are queued."""
    entity_registry.async_get_or_create(
        DOMAIN, "test_platform", "1234", suggested_object_id="world"
    )
    platform = MockEntityPlatform(hass)
    await platform.async_add_entities([MockEntity(unique_id="1234")])

    _run_in_event_dispatch(hass, lambda: _rename_twice(entity_registry))
    await hass.async_block_till_done()

    # The name was changed by an event the entity did not receive
    assert hass.states.get("test_domain.globe").name == "Globe"

    # The entity listens to registry updates for its new entity_id
    entity_registry.async_update_entity("test_domain.globe", name="Earth")
    await hass.async_block_till_done()
    assert hass.states.get("test_domain.globe").name == "Earth"


async def test_entity_registry_queued_update_and_remove_removes_once(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test a queued update and remove only remove the entity once."""
    removed_from_registry = 0

    class RemoveTrackingEntity(MockEntity):
        async def async_removed_from_registry(self) -> None:
            nonlocal removed_from_registry
            removed_from_registry += 1
            await asyncio.sleep(0)

    entity_registry.async_get_or_create(
        DOMAIN, "test_platform", "1234", suggested_object_id="world"
    )
    platform = MockEntityPlatform(hass)
    await platform.async_add_entities([RemoveTrackingEntity(unique_id="1234")])

    _run_in_event_dispatch(hass, lambda: _update_then_remove(entity_registry))
    await hass.async_block_till_done()

    assert hass.states.get("test_domain.world") is None
    assert removed_from_registry == 1


@pytest.mark.parametrize(
    (
        "name",
        "device_identifier",
        "renamed_device_identifier",
        "expected_friendly_name",
        "expected_friendly_name_after_device_rename",
    ),
    [
        pytest.param(
            "Renamed",
            "old",
            "old",
            "Old Device Renamed",
            "Old renamed Renamed",
            id="name",
        ),
        pytest.param(
            None,
            "new",
            "new",
            "New Device Entity",
            "New renamed Entity",
            id="device_id",
        ),
    ],
)
async def test_entity_registry_queued_update_after_capabilities_written(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    name: str | None,
    device_identifier: str,
    renamed_device_identifier: str,
    expected_friendly_name: str,
    expected_friendly_name_after_device_rename: str,
) -> None:
    """Test a queued update applied after the entity wrote new capabilities.

    Writing the capabilities replaces the entity's registry entry with the
    current one before the queued update is handled.
    """
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)
    devices = {
        identifier: device_registry.async_get_or_create(
            config_entry_id=config_entry.entry_id,
            identifiers={("test", identifier)},
            name=f"{identifier.capitalize()} Device",
        )
        for identifier in ("old", "new")
    }
    entity = MockEntity(
        unique_id="1234",
        has_entity_name=True,
        name="Entity",
        device_info={"identifiers": {("test", "old")}},
    )

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities([entity])

    platform = MockEntityPlatform(
        hass,
        platform_name=config_entry.domain,
        platform=MockPlatform(async_setup_entry=async_setup_entry),
    )
    assert await platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()

    def _update_then_write_capabilities() -> None:
        entity_registry.async_update_entity(
            entity.entity_id, device_id=devices[device_identifier].id, name=name
        )
        entity._values["supported_features"] = 1
        entity.async_write_ha_state()

    _run_in_event_dispatch(hass, _update_then_write_capabilities)
    await hass.async_block_till_done()

    state = hass.states.get(entity.entity_id)
    assert state.attributes[ATTR_FRIENDLY_NAME] == expected_friendly_name

    # The entity listens to updates of its current device
    device_registry.async_update_device(
        devices[renamed_device_identifier].id,
        name_by_user=f"{renamed_device_identifier.capitalize()} renamed",
    )
    await hass.async_block_till_done()
    state = hass.states.get(entity.entity_id)
    assert state.attributes[ATTR_FRIENDLY_NAME] == (
        expected_friendly_name_after_device_rename
    )


async def test_add_entity_with_invalid_id(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test trying to add an entity with an invalid entity_id."""
    platform = MockEntityPlatform(hass)
    entity = MockEntity(entity_id="i.n.v.a.l.i.d")
    await platform.async_add_entities([entity])
    assert (
        "Error adding entity i.n.v.a.l.i.d for domain "
        "test_domain with platform test_platform" in caplog.text
    )


async def test_device_info_called(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test device info is forwarded correctly."""
    config_entry = MockConfigEntry(
        entry_id="super-mock-id",
        subentries_data=(
            ConfigSubentryData(
                data={},
                subentry_id="mock-subentry-id-1",
                subentry_type="test",
                title="Mock title",
                unique_id="test",
            ),
        ),
    )
    config_entry.add_to_hass(hass)
    via = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections=set(),
        identifiers={("hue", "via-id")},
        manufacturer="manufacturer",
        model="via",
    )

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities(
            [
                # Invalid device info
                MockEntity(unique_id="abcd", device_info={}),
                # Valid device info
                MockEntity(
                    unique_id="qwer",
                    device_info={
                        "identifiers": {("hue", "1234")},
                        "configuration_url": "http://192.168.0.100/config",
                        "connections": {(dr.CONNECTION_NETWORK_MAC, "abcd")},
                        "manufacturer": "test-manuf",
                        "model": "test-model",
                        "name": "test-name",
                        "sw_version": "test-sw",
                        "hw_version": "test-hw",
                        "suggested_area": "Heliport",
                        "entry_type": dr.DeviceEntryType.SERVICE,
                        "via_device_id": via.id,
                    },
                ),
            ]
        )
        async_add_entities(
            [
                # Valid device info
                MockEntity(
                    unique_id="efgh",
                    device_info={
                        "identifiers": {("hue", "efgh")},
                        "configuration_url": "http://192.168.0.100/config",
                        "connections": {(dr.CONNECTION_NETWORK_MAC, "efgh")},
                        "manufacturer": "test-manuf",
                        "model": "test-model",
                        "name": "test-name",
                        "sw_version": "test-sw",
                        "hw_version": "test-hw",
                        "suggested_area": "Heliport",
                        "entry_type": dr.DeviceEntryType.SERVICE,
                        "via_device_id": via.id,
                    },
                ),
            ],
            config_subentry_id="mock-subentry-id-1",
        )

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    assert await entity_platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids()) == 3

    device = device_registry.async_get_device_by_identifier(
        ("hue", "1234"), config_entry.entry_id
    )
    assert device == snapshot
    assert device.config_entry_id == config_entry.entry_id
    assert device.config_subentry_id is None
    assert device.via_device_id == via.id
    device = device_registry.async_get_device_by_identifier(
        ("hue", "efgh"), config_entry.entry_id
    )
    assert device == snapshot
    assert device.config_entry_id == config_entry.entry_id
    assert device.config_subentry_id == "mock-subentry-id-1"
    assert device.via_device_id == via.id


async def test_device_info_clears_via_device(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test a device info with via_device_id None removes the via device link."""
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)
    via = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={("hue", "via-id")}
    )
    device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("hue", "1234")},
        via_device_id=via.id,
    )

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities(
            [
                MockEntity(
                    unique_id="qwer",
                    device_info=dr.DeviceInfo(
                        identifiers={("hue", "1234")}, via_device_id=None
                    ),
                )
            ]
        )

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    assert await entity_platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        ("hue", "1234"), config_entry.entry_id
    )
    assert device is not None
    assert device.via_device_id is None


@pytest.mark.parametrize(
    "device_info",
    [
        pytest.param({}, id="dict"),
        pytest.param(dr.DeviceInfo(), id="device_info"),
    ],
)
async def test_device_info_empty(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    device_info: dict[str, Any] | dr.DeviceInfo,
) -> None:
    """Test an entity with an empty device info is added without a device."""
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities([MockEntity(unique_id="abcd", device_info=device_info)])

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    assert await entity_platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids()) == 1
    assert not dr.async_entries_for_config_entry(device_registry, config_entry.entry_id)


async def test_device_info_not_overrides(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test re-registering a device does not override existing values."""
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "abcd")},
        manufacturer="test-manufacturer",
        model="test-model",
    )

    assert device.manufacturer == "test-manufacturer"
    assert device.model == "test-model"

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities(
            [
                MockEntity(
                    unique_id="qwer",
                    device_info={
                        "connections": {(dr.CONNECTION_NETWORK_MAC, "abcd")},
                    },
                )
            ]
        )

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    assert await entity_platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()

    device2 = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, "abcd"), config_entry.entry_id
    )
    assert device2 is not None
    assert device.id == device2.id
    assert device2.manufacturer == "test-manufacturer"
    assert device2.model == "test-model"


async def test_device_info_homeassistant_url(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test device info with homeassistant URL."""
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections=set(),
        identifiers={("mqtt", "via-id")},
        manufacturer="manufacturer",
        model="via",
    )

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities(
            [
                # Valid device info, with homeassistant url
                MockEntity(
                    unique_id="qwer",
                    device_info={
                        "identifiers": {("mqtt", "1234")},
                        "configuration_url": "homeassistant://config/mqtt",
                    },
                ),
            ]
        )

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    assert await entity_platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids()) == 1

    device = device_registry.async_get_device_by_identifier(
        ("mqtt", "1234"), config_entry.entry_id
    )
    assert device is not None
    assert device.identifiers == {("mqtt", "1234")}
    assert device.configuration_url == "homeassistant://config/mqtt"


async def test_device_info_change_to_no_url(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test device info changes to no URL."""
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections=set(),
        identifiers={("mqtt", "via-id")},
        manufacturer="manufacturer",
        model="via",
        configuration_url="homeassistant://config/mqtt",
    )

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities(
            [
                # Valid device info, with homeassistant url
                MockEntity(
                    unique_id="qwer",
                    device_info={
                        "identifiers": {("mqtt", "1234")},
                        "configuration_url": None,
                    },
                ),
            ]
        )

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    assert await entity_platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids()) == 1

    device = device_registry.async_get_device_by_identifier(
        ("mqtt", "1234"), config_entry.entry_id
    )
    assert device is not None
    assert device.identifiers == {("mqtt", "1234")}
    assert device.configuration_url is None


async def test_entity_disabled_by_integration(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test entity disabled by integration."""
    component = EntityComponent(_LOGGER, DOMAIN, hass, timedelta(seconds=20))
    await component.async_setup({})

    entity_default = MockEntity(unique_id="default")
    entity_disabled = MockEntity(
        unique_id="disabled", entity_registry_enabled_default=False
    )

    await component.async_add_entities([entity_default, entity_disabled])

    assert entity_default.hass is not None
    assert entity_default.platform is not None
    assert entity_disabled.hass is None
    assert entity_disabled.platform is None

    entry_default = entity_registry.async_get_or_create(DOMAIN, DOMAIN, "default")
    assert entry_default.disabled_by is None
    entry_disabled = entity_registry.async_get_or_create(DOMAIN, DOMAIN, "disabled")
    assert entry_disabled.disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def test_entity_disabled_by_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entity disabled by device."""

    connections = {(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")}
    entity_disabled = MockEntity(
        unique_id="disabled", device_info=DeviceInfo(connections=connections)
    )

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities([entity_disabled])

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    config_entry = MockConfigEntry(entry_id="super-mock-id", domain=DOMAIN)
    config_entry.add_to_hass(hass)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections=connections,
        disabled_by=dr.DeviceEntryDisabler.USER,
    )

    assert await entity_platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()

    assert entity_disabled.hass is None
    assert entity_disabled.platform is None

    entry_disabled = entity_registry.async_get_or_create(DOMAIN, DOMAIN, "disabled")
    assert entry_disabled.disabled_by is er.RegistryEntryDisabler.DEVICE


async def test_entity_hidden_by_integration(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test entity hidden by integration."""
    component = EntityComponent(_LOGGER, DOMAIN, hass, timedelta(seconds=20))
    await component.async_setup({})

    entity_default = MockEntity(unique_id="default")
    entity_hidden = MockEntity(
        unique_id="hidden", entity_registry_visible_default=False
    )

    await component.async_add_entities([entity_default, entity_hidden])

    entry_default = entity_registry.async_get_or_create(DOMAIN, DOMAIN, "default")
    assert entry_default.hidden_by is None
    entry_hidden = entity_registry.async_get_or_create(DOMAIN, DOMAIN, "hidden")
    assert entry_hidden.hidden_by is er.RegistryEntryHider.INTEGRATION


@pytest.mark.usefixtures("freezer")
async def test_entity_info_added_to_entity_registry(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test entity info is written to entity registry."""
    component = EntityComponent(_LOGGER, DOMAIN, hass, timedelta(seconds=20))
    await component.async_setup({})

    entity_default = MockEntity(
        capability_attributes={"max": 100},
        device_class="mock-device-class",
        entity_category=EntityCategory.CONFIG,
        has_entity_name=True,
        icon="nice:icon",
        name="best name",
        object_id_base="best name",
        supported_features=5,
        translation_key="my_translation_key",
        unique_id="default",
        unit_of_measurement=PERCENTAGE,
    )

    await component.async_add_entities([entity_default])

    entry_default = entity_registry.async_get_or_create(DOMAIN, DOMAIN, "default")
    assert entry_default == er.RegistryEntry(
        entity_id="test_domain.best_name",
        unique_id="default",
        platform="test_domain",
        aliases=[er.COMPUTED_NAME],
        capabilities={"max": 100},
        config_entry_id=None,
        config_subentry_id=None,
        created_at=dt_util.utcnow(),
        device_class=None,
        device_id=None,
        disabled_by=None,
        entity_category=EntityCategory.CONFIG,
        has_entity_name=True,
        hidden_by=None,
        icon=None,
        id=ANY,
        modified_at=dt_util.utcnow(),
        name=None,
        object_id_base="best name",
        original_device_class="mock-device-class",
        original_icon="nice:icon",
        original_name="best name",
        original_unit_of_measurement=PERCENTAGE,
        options=None,
        suggested_object_id=None,
        supported_features=5,
        translation_key="my_translation_key",
        unit_of_measurement=PERCENTAGE,
    )


async def test_override_restored_entities(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test that we allow overriding restored entities."""
    entity_registry.async_get_or_create(
        "test_domain", "test_domain", "1234", suggested_object_id="world"
    )

    hass.states.async_set("test_domain.world", "unavailable", {"restored": True})

    component = EntityComponent(_LOGGER, DOMAIN, hass)
    await component.async_setup({})

    ent = MockEntity(unique_id="1234", entity_id="test_domain.world")
    ent._attr_state = "on"
    await component.async_add_entities([ent], True)

    state = hass.states.get("test_domain.world")
    assert state.state == "on"


async def test_platform_with_no_setup(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test setting up a platform that does not support setup."""
    entity_platform = MockEntityPlatform(
        hass, domain="mock-integration", platform_name="mock-platform", platform=None
    )

    await entity_platform.async_setup(None)

    assert (
        "The mock-platform platform for the mock-integration"
        " integration does not support platform setup, please remove it from your config"
        in caplog.text
    )
    issue = issue_registry.async_get_issue(
        domain="homeassistant",
        issue_id="platform_integration_no_support_mock-integration_mock-platform",
    )
    assert issue
    assert issue.issue_domain == "mock-platform"
    assert issue.learn_more_url is None
    assert issue.translation_key == "platform_setup_not_supported"
    assert issue.translation_placeholders == {
        "platform_domain": "mock-integration",
        "integration_domain": "mock-platform",
        "platform_key": "platform: mock-platform",
        "yaml_example": "```yaml\nmock-integration:\n  - platform: mock-platform\n```",
    }


async def test_platform_with_no_setup_custom_component_hint(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test custom integration platform without setup logs extra warning."""
    platform_mod = types.ModuleType("custom_components.mock_integration.mock_platform")
    platform_mod.__file__ = (
        "/config/custom_components/mock_integration/mock_platform.py"
    )

    entity_platform = MockEntityPlatform(
        hass,
        domain="mock-integration",
        platform_name="mock-platform",
        platform=platform_mod,
    )

    await entity_platform.async_setup(None)

    assert (
        "The mock-platform platform module for the mock-integration custom integration "
        "does not implement async_setup_platform or setup_platform." in caplog.text
    )


async def test_platforms_sharing_services(hass: HomeAssistant) -> None:
    """Test platforms share services."""
    entity_platform1 = MockEntityPlatform(
        hass, domain="mock_integration", platform_name="mock_platform", platform=None
    )
    entity1 = MockEntity(entity_id="mock_integration.entity_1")
    await entity_platform1.async_add_entities([entity1])

    entity_platform2 = MockEntityPlatform(
        hass, domain="mock_integration", platform_name="mock_platform", platform=None
    )
    entity2 = MockEntity(entity_id="mock_integration.entity_2")
    await entity_platform2.async_add_entities([entity2])

    entity_platform3 = MockEntityPlatform(
        hass,
        domain="different_integration",
        platform_name="mock_platform",
        platform=None,
    )
    entity3 = MockEntity(entity_id="different_integration.entity_3")
    await entity_platform3.async_add_entities([entity3])

    entities = []

    @callback
    def handle_service(entity, data):
        entities.append(entity)

    entity_platform1.async_register_entity_service(
        "hello", {}, handle_service, description_placeholders={"drink": "beer"}
    )
    entity_platform2.async_register_entity_service(
        "hello",
        {},
        Mock(side_effect=AssertionError("Should not be called")),
        description_placeholders={"drink": "milk"},
    )

    descriptions = await async_get_all_descriptions(hass)
    assert descriptions["mock_platform"]["hello"]["description_placeholders"] == {
        "drink": "beer"
    }

    await hass.services.async_call(
        "mock_platform", "hello", {"entity_id": "all"}, blocking=True
    )

    assert len(entities) == 2
    assert entity1 in entities
    assert entity2 in entities


async def test_register_entity_service_response_data(hass: HomeAssistant) -> None:
    """Test an entity service that does supports response data."""

    async def generate_response(
        target: MockEntity, call: ServiceCall
    ) -> ServiceResponse:
        assert call.return_response
        return {"response-key": "response-value"}

    entity_platform = MockEntityPlatform(
        hass, domain="mock_integration", platform_name="mock_platform", platform=None
    )
    entity = MockEntity(entity_id="mock_integration.entity")
    await entity_platform.async_add_entities([entity])

    entity_platform.async_register_entity_service(
        "hello",
        {"some": str},
        generate_response,
        supports_response=SupportsResponse.ONLY,
    )

    response_data = await hass.services.async_call(
        "mock_platform",
        "hello",
        service_data={"some": "data"},
        target={"entity_id": [entity.entity_id]},
        blocking=True,
        return_response=True,
    )
    assert response_data == {
        "mock_integration.entity": {"response-key": "response-value"}
    }


async def test_register_entity_service_response_data_multiple_matches(
    hass: HomeAssistant,
) -> None:
    """Test entity service with response data matching many entities."""

    async def generate_response(
        target: MockEntity, call: ServiceCall
    ) -> ServiceResponse:
        assert call.return_response
        return {"response-key": f"response-value-{target.entity_id}"}

    entity_platform = MockEntityPlatform(
        hass, domain="mock_integration", platform_name="mock_platform", platform=None
    )
    entity1 = MockEntity(entity_id="mock_integration.entity1")
    entity2 = MockEntity(entity_id="mock_integration.entity2")
    await entity_platform.async_add_entities([entity1, entity2])

    entity_platform.async_register_entity_service(
        "hello",
        {"some": str},
        generate_response,
        supports_response=SupportsResponse.ONLY,
    )

    response_data = await hass.services.async_call(
        "mock_platform",
        "hello",
        service_data={"some": "data"},
        target={"entity_id": [entity1.entity_id, entity2.entity_id]},
        blocking=True,
        return_response=True,
    )
    assert response_data == {
        "mock_integration.entity1": {
            "response-key": "response-value-mock_integration.entity1"
        },
        "mock_integration.entity2": {
            "response-key": "response-value-mock_integration.entity2"
        },
    }


async def test_register_entity_service_response_data_multiple_matches_raises(
    hass: HomeAssistant,
) -> None:
    """Test entity service response matching many entities raises."""

    async def generate_response(
        target: MockEntity, call: ServiceCall
    ) -> ServiceResponse:
        assert call.return_response
        if target.entity_id == "mock_integration.entity1":
            raise RuntimeError("Something went wrong")
        return {"response-key": f"response-value-{target.entity_id}"}

    entity_platform = MockEntityPlatform(
        hass, domain="mock_integration", platform_name="mock_platform", platform=None
    )
    entity1 = MockEntity(entity_id="mock_integration.entity1")
    entity2 = MockEntity(entity_id="mock_integration.entity2")
    await entity_platform.async_add_entities([entity1, entity2])

    entity_platform.async_register_entity_service(
        "hello",
        {"some": str},
        generate_response,
        supports_response=SupportsResponse.ONLY,
    )
    with pytest.raises(RuntimeError, match="Something went wrong"):
        await hass.services.async_call(
            "mock_platform",
            "hello",
            service_data={"some": "data"},
            target={"entity_id": [entity1.entity_id, entity2.entity_id]},
            blocking=True,
            return_response=True,
        )


async def test_register_entity_service_limited_to_matching_platforms(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
) -> None:
    """Test an entity services only targets entities for the platform and domain."""

    mock_area = area_registry.async_get_or_create("mock_area")

    entity1_entry = entity_registry.async_get_or_create(
        "base_platform", "mock_platform", "1234", suggested_object_id="entity1"
    )
    entity_registry.async_update_entity(entity1_entry.entity_id, area_id=mock_area.id)
    entity2_entry = entity_registry.async_get_or_create(
        "base_platform", "mock_platform", "5678", suggested_object_id="entity2"
    )
    entity_registry.async_update_entity(entity2_entry.entity_id, area_id=mock_area.id)
    entity3_entry = entity_registry.async_get_or_create(
        "base_platform", "other_mock_platform", "7891", suggested_object_id="entity3"
    )
    entity_registry.async_update_entity(entity3_entry.entity_id, area_id=mock_area.id)
    entity4_entry = entity_registry.async_get_or_create(
        "base_platform", "other_mock_platform", "1433", suggested_object_id="entity4"
    )
    entity_registry.async_update_entity(entity4_entry.entity_id, area_id=mock_area.id)

    async def generate_response(
        target: MockEntity, call: ServiceCall
    ) -> ServiceResponse:
        assert call.return_response
        return {"response-key": f"response-value-{target.entity_id}"}

    entity_platform = MockEntityPlatform(
        hass, domain="base_platform", platform_name="mock_platform", platform=None
    )
    entity1 = MockEntity(
        entity_id=entity1_entry.entity_id, unique_id=entity1_entry.unique_id
    )
    entity2 = MockEntity(
        entity_id=entity2_entry.entity_id, unique_id=entity2_entry.unique_id
    )
    await entity_platform.async_add_entities([entity1, entity2])

    other_entity_platform = MockEntityPlatform(
        hass, domain="base_platform", platform_name="other_mock_platform", platform=None
    )
    entity3 = MockEntity(
        entity_id=entity3_entry.entity_id, unique_id=entity3_entry.unique_id
    )
    entity4 = MockEntity(
        entity_id=entity4_entry.entity_id, unique_id=entity4_entry.unique_id
    )
    await other_entity_platform.async_add_entities([entity3, entity4])

    entity_platform.async_register_entity_service(
        "hello",
        {"some": str},
        generate_response,
        supports_response=SupportsResponse.ONLY,
    )

    response_data = await hass.services.async_call(
        "mock_platform",
        "hello",
        service_data={"some": "data"},
        target={"area_id": [mock_area.id]},
        blocking=True,
        return_response=True,
    )
    # We should not target entity3 and entity4 even though they are in the area
    # because they are only part of the domain and not the platform
    assert response_data == {
        "base_platform.entity1": {
            "response-key": "response-value-base_platform.entity1"
        },
        "base_platform.entity2": {
            "response-key": "response-value-base_platform.entity2"
        },
    }


async def test_register_entity_service_none_schema(
    hass: HomeAssistant,
) -> None:
    """Test registering a service with schema set to None."""
    entity_platform = MockEntityPlatform(
        hass, domain="mock_integration", platform_name="mock_platform", platform=None
    )
    entity1 = SlowEntity(name="entity_1")
    entity2 = SlowEntity(name="entity_1")
    await entity_platform.async_add_entities([entity1, entity2])

    entities = []

    @callback
    def handle_service(entity, *_):
        entities.append(entity)

    entity_platform.async_register_entity_service("hello", None, handle_service)

    await hass.services.async_call(
        "mock_platform", "hello", {"entity_id": "all"}, blocking=True
    )

    assert len(entities) == 2
    assert entity1 in entities
    assert entity2 in entities


async def test_register_entity_service_non_entity_service_schema(
    hass: HomeAssistant,
) -> None:
    """Test attempting to register a service with a non entity service schema."""
    entity_platform = MockEntityPlatform(
        hass, domain="mock_integration", platform_name="mock_platform", platform=None
    )

    for idx, schema in enumerate(
        (
            probatio.Schema({"some": str}),
            probatio.All(probatio.Schema({"some": str})),
            probatio.Any(probatio.Schema({"some": str})),
        )
    ):
        expected_message = (
            f"The mock_platform.hello_{idx} service registers "
            "an entity service with a non entity service schema"
        )
        with pytest.raises(HomeAssistantError, match=expected_message):
            entity_platform.async_register_entity_service(
                f"hello_{idx}", schema, Mock()
            )

    for idx, schema in enumerate(
        (
            cv.make_entity_service_schema({"some": str}),
            probatio.Schema(cv.make_entity_service_schema({"some": str})),
            probatio.All(cv.make_entity_service_schema({"some": str})),
        )
    ):
        entity_platform.async_register_entity_service(
            f"test_service_{idx}", schema, Mock()
        )


@pytest.mark.parametrize("update_before_add", [True, False])
async def test_invalid_entity_id(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, update_before_add: bool
) -> None:
    """Test specifying an invalid entity id."""
    platform = MockEntityPlatform(hass)
    entity = MockEntity(entity_id="invalid_entity_id")
    entity2 = MockEntity(entity_id="test_domain.valid_entity_id")
    await platform.async_add_entities(
        [entity, entity2], update_before_add=update_before_add
    )
    assert entity.hass is None
    assert entity.platform is None
    assert "Invalid entity ID: invalid_entity_id" in caplog.text

    # Ensure the valid entity was still added
    assert entity2.hass is not None
    assert entity2.platform is not None


async def test_invalid_entity_id_report_usage(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that setting an invalid entity_id reports usage."""
    platform = MockEntityPlatform(hass)
    entity = MockEntity(entity_id="test_domain.INVALID-ENTITY-ID", unique_id="unique")

    mock_integration = Mock(is_built_in=True, domain="test_platform")
    with (
        caplog.at_level(logging.WARNING),
        patch(
            "homeassistant.helpers.frame.async_get_issue_integration",
            return_value=mock_integration,
        ),
    ):
        await platform.async_add_entities([entity])

    assert (
        "Detected that integration 'test_platform' "
        "sets an invalid entity ID: 'test_domain.INVALID-ENTITY-ID'"
    ) in caplog.text

    # Ensure the entity was still added
    assert entity.hass is not None
    assert entity.platform is not None


@pytest.mark.parametrize("update_before_add", [False, True])
async def test_add_entity_unexpected_error_is_cleaned_up(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    update_before_add: bool,
) -> None:
    """Test an entity is aborted if an unexpected error occurs while adding it.

    An unexpected exception must not leave the entity stuck mid-add; the
    platform aborts it so its references to hass and the platform are released.
    """
    platform = MockEntityPlatform(hass)
    entity = MockEntity(unique_id="unique", entity_id="test_domain.mock")

    with patch.object(
        er.EntityRegistry, "async_get_or_create", side_effect=RuntimeError("boom")
    ):
        await platform.async_add_entities([entity], update_before_add=update_before_add)

    assert entity.hass is None
    assert entity.platform is None
    assert hass.states.async_entity_ids() == []
    assert (
        "Error adding entity test_domain.mock for domain test_domain "
        "with platform test_platform" in caplog.text
    )


async def test_add_entity_device_info_bad_key_is_cleaned_up(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an entity is aborted if its device info has an unexpected key.

    The unexpected key raises a TypeError when the device info is passed as
    keyword arguments to the device registry.
    """
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)
    platform = MockEntityPlatform(hass, platform_name=config_entry.domain)
    platform.config_entry = config_entry
    entity = MockEntity(
        unique_id="unique",
        device_info={"identifiers": {("test", "dev1")}, "bogus_key": "boom"},
    )

    await platform.async_add_entities([entity])

    assert entity.hass is None
    assert entity.platform is None
    assert hass.states.async_entity_ids() == []
    assert not device_registry.devices
    assert "Not adding entity, error adding device" in caplog.text
    assert "bogus_key" in caplog.text


async def test_add_entity_registry_error_is_cleaned_up(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an entity is aborted if registering it in the entity registry raises."""
    platform = MockEntityPlatform(hass)
    entity = MockEntity(unique_id="unique", entity_id="test_domain.mock")

    with patch.object(
        er.EntityRegistry,
        "async_get_or_create",
        side_effect=HomeAssistantError("boom"),
    ):
        await platform.async_add_entities([entity])

    assert entity.hass is None
    assert entity.platform is None
    assert hass.states.async_entity_ids() == []
    assert (
        "Not adding entity test_domain.mock, entity registry error: boom" in caplog.text
    )


async def test_wrong_domain_entity_id_report_usage(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that setting an entity_id with wrong domain reports usage."""
    platform = MockEntityPlatform(hass)
    entity = MockEntity(entity_id="wrong_domain.some_entity", unique_id="unique")

    mock_integration = Mock(is_built_in=True, domain="test_platform")
    with (
        caplog.at_level(logging.WARNING),
        patch(
            "homeassistant.helpers.frame.async_get_issue_integration",
            return_value=mock_integration,
        ),
    ):
        await platform.async_add_entities([entity])

    assert (
        "Detected that integration 'test_platform' "
        "sets an entity ID with wrong domain: 'wrong_domain.some_entity'. "
        "Expected domain is 'test_domain'"
    ) in caplog.text

    # Ensure the entity was still added
    assert entity.hass is not None
    assert entity.platform is not None


class MockBlockingEntity(MockEntity):
    """Class to mock an entity that will block adding entities."""

    async def async_added_to_hass(self):
        """Block for a long time."""
        await asyncio.sleep(1000)


@pytest.mark.parametrize("update_before_add", [True, False])
async def test_setup_entry_with_entities_that_block_forever(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    entity_registry: er.EntityRegistry,
    update_before_add: bool,
) -> None:
    """Test we cancel adding entities when we reach the timeout."""

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities(
            [MockBlockingEntity(name="test1", unique_id="unique")],
            update_before_add=update_before_add,
        )

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)
    platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    with (
        patch.object(entity_platform, "SLOW_ADD_ENTITY_MAX_WAIT", 0.01),
        patch.object(entity_platform, "SLOW_ADD_MIN_TIMEOUT", 0.01),
    ):
        assert await platform.async_setup_entry(config_entry)
        await hass.async_block_till_done()
    full_name = f"{config_entry.domain}.{platform.domain}"
    assert full_name in hass.config.components
    assert len(hass.states.async_entity_ids()) == 0
    assert len(entity_registry.entities) == 1
    assert "Timed out adding entities" in caplog.text
    assert "test_domain.test1" in caplog.text
    assert "test_domain" in caplog.text
    assert "test" in caplog.text


class MockCancellingEntity(MockEntity):
    """Class to mock an entity get cancelled while adding."""

    async def async_added_to_hass(self):
        """Mock cancellation."""
        raise asyncio.CancelledError


@pytest.mark.parametrize("update_before_add", [True, False])
async def test_cancellation_is_not_blocked(
    hass: HomeAssistant,
    update_before_add: bool,
) -> None:
    """Test cancellation is not blocked while adding entities."""

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities(
            [MockCancellingEntity(name="test1", unique_id="unique")],
            update_before_add=update_before_add,
        )

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)
    platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    with pytest.raises(asyncio.CancelledError):
        assert await platform.async_setup_entry(config_entry)

    full_name = f"{config_entry.domain}.{platform.domain}"
    assert full_name not in hass.config.components


@pytest.mark.parametrize("update_before_add", [True, False])
async def test_two_platforms_add_same_entity(
    hass: HomeAssistant, update_before_add: bool
) -> None:
    """Test two platforms in the same domain adding an entity with the same name."""
    entity_platform1 = MockEntityPlatform(
        hass, domain="mock_integration", platform_name="mock_platform", platform=None
    )
    entity1 = SlowEntity(name="entity_1")

    entity_platform2 = MockEntityPlatform(
        hass, domain="mock_integration", platform_name="mock_platform", platform=None
    )
    entity2 = SlowEntity(name="entity_1")

    await asyncio.gather(
        entity_platform1.async_add_entities(
            [entity1], update_before_add=update_before_add
        ),
        entity_platform2.async_add_entities(
            [entity2], update_before_add=update_before_add
        ),
    )

    entities = []

    @callback
    def handle_service(entity, *_):
        entities.append(entity)

    entity_platform1.async_register_entity_service("hello", {}, handle_service)
    await hass.services.async_call(
        "mock_platform", "hello", {"entity_id": "all"}, blocking=True
    )

    assert len(entities) == 2
    assert {entity1.entity_id, entity2.entity_id} == {
        "mock_integration.entity_1",
        "mock_integration.entity_1_2",
    }
    assert entity1 in entities
    assert entity2 in entities


class SlowEntity(MockEntity):
    """An entity that will sleep during add."""

    async def async_added_to_hass(self):
        """Make sure control is returned to the event loop on add."""
        await asyncio.sleep(0.1)
        await super().async_added_to_hass()


@pytest.mark.parametrize(
    ("has_entity_name", "entity_name", "expected_entity_id"),
    [
        (False, "Entity Blu", "test_domain.device_bla_entity_blu"),
        (False, None, "test_domain.device_bla"),
        (True, "Entity Blu", "test_domain.device_bla_entity_blu"),
        (True, None, "test_domain.device_bla"),
    ],
)
@pytest.mark.parametrize("update_before_add", [True, False])
async def test_entity_name_influences_entity_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    has_entity_name: bool,
    entity_name: str | None,
    expected_entity_id: str,
    update_before_add: bool,
) -> None:
    """Test entity_id is influenced by entity name."""

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities(
            [
                MockEntity(
                    unique_id="qwer",
                    device_info={
                        "identifiers": {("hue", "1234")},
                        "connections": {(dr.CONNECTION_NETWORK_MAC, "abcd")},
                        "name": "Device Bla",
                    },
                    has_entity_name=has_entity_name,
                    name=entity_name,
                ),
            ],
            update_before_add=update_before_add,
        )

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    assert await entity_platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids()) == 1
    assert entity_registry.async_get(expected_entity_id) is not None


async def test_area_influences_entity_id(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entity_id is influenced by the device's area."""
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)

    area = area_registry.async_create("Living Room")
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "abcd")},
        identifiers={("hue", "1234")},
        name="Device Bla",
    )
    device_registry.async_update_device(device.id, area_id=area.id)

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities(
            [
                MockEntity(
                    unique_id="qwer",
                    device_info={
                        "identifiers": {("hue", "1234")},
                        "connections": {(dr.CONNECTION_NETWORK_MAC, "abcd")},
                        "name": "Device Bla",
                    },
                    has_entity_name=True,
                    name="Entity Blu",
                ),
            ],
        )

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    assert await entity_platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids()) == 1
    assert (
        entity_registry.async_get("test_domain.living_room_device_bla_entity_blu")
        is not None
    )


async def test_legacy_entity_added_to_user_renamed_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a legacy entity added to a user-renamed device gets one device name."""
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)

    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "abcd")},
        identifiers={("hue", "1234")},
        name="Kitchen Plug",
    )
    device_registry.async_update_device(device.id, name_by_user="Espresso")

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities(
            [
                MockEntity(
                    unique_id="frequency",
                    device_info={
                        "identifiers": {("hue", "1234")},
                        "connections": {(dr.CONNECTION_NETWORK_MAC, "abcd")},
                        "name": "Kitchen Plug",
                    },
                    has_entity_name=False,
                    name="Kitchen Plug Frequency",
                ),
            ],
        )

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    assert await entity_platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()

    states = hass.states.async_all()
    assert [(state.entity_id, state.name) for state in states] == [
        ("test_domain.espresso_frequency", "Espresso Frequency")
    ]


@pytest.mark.parametrize(
    ("language", "has_entity_name", "expected_entity_id"),
    [
        ("en", False, "test_domain.device_bla"),
        ("en", True, "test_domain.device_bla_english_name"),
        ("sv", True, "test_domain.device_bla_swedish_name"),
        # Chinese uses english for entity_id
        ("cn", True, "test_domain.device_bla_english_name"),
    ],
)
@pytest.mark.parametrize("update_before_add", [True, False])
async def test_translated_entity_name_influences_entity_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    language: str,
    has_entity_name: bool,
    expected_entity_id: str,
    update_before_add: bool,
) -> None:
    """Test entity_id is influenced by translated entity name."""

    class TranslatedEntity(Entity):
        _attr_unique_id = "qwer"
        _attr_device_info = {
            "identifiers": {("hue", "1234")},
            "connections": {(dr.CONNECTION_NETWORK_MAC, "abcd")},
            "name": "Device Bla",
        }

        _attr_translation_key = "test"

        def __init__(self, has_entity_name: bool) -> None:
            """Initialize."""
            self._attr_has_entity_name = has_entity_name

    translations = {
        "en": {"component.test.entity.test_domain.test.name": "English name"},
        "sv": {"component.test.entity.test_domain.test.name": "Swedish name"},
        "cn": {"component.test.entity.test_domain.test.name": "Chinese name"},
    }
    hass.config.language = language

    async def async_get_translations(
        hass: HomeAssistant,
        language: str,
        category: str,
        integrations: Iterable[str] | None = None,
        config_flow: bool | None = None,
    ) -> dict[str, Any]:
        """Return all backend translations."""
        return translations[language]

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities(
            [TranslatedEntity(has_entity_name)], update_before_add=update_before_add
        )

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    with patch(
        "homeassistant.helpers.entity_platform.translation.async_get_translations",
        side_effect=async_get_translations,
    ):
        assert await entity_platform.async_setup_entry(config_entry)
        await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids()) == 1
    assert entity_registry.async_get(expected_entity_id) is not None


@pytest.mark.parametrize(
    ("language", "has_entity_name", "device_class", "expected_entity_id"),
    [
        ("en", False, None, "test_domain.device_bla"),
        ("en", False, "test_class", "test_domain.device_bla"),
        ("en", True, "test_class", "test_domain.device_bla_english_cls"),
        ("sv", True, "test_class", "test_domain.device_bla_swedish_cls"),
        # Chinese uses english for entity_id
        ("cn", True, "test_class", "test_domain.device_bla_english_cls"),
    ],
)
async def test_translated_device_class_name_influences_entity_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    language: str,
    has_entity_name: bool,
    device_class: str | None,
    expected_entity_id: str,
) -> None:
    """Test entity_id is influenced by translated entity name."""

    class TranslatedDeviceClassEntity(Entity):
        _attr_unique_id = "qwer"
        _attr_device_info = {
            "identifiers": {("hue", "1234")},
            "connections": {(dr.CONNECTION_NETWORK_MAC, "abcd")},
            "name": "Device Bla",
        }

        def __init__(self, device_class: str | None, has_entity_name: bool) -> None:
            """Initialize."""
            self._attr_device_class = device_class
            self._attr_has_entity_name = has_entity_name

        def _default_to_device_class_name(self) -> bool:
            """Return True if an unnamed entity should be named by its device class."""
            return self.device_class is not None

    translations = {
        "en": {"component.test_domain.entity_component.test_class.name": "English cls"},
        "sv": {"component.test_domain.entity_component.test_class.name": "Swedish cls"},
        "cn": {"component.test_domain.entity_component.test_class.name": "Chinese cls"},
    }
    hass.config.language = language

    async def async_get_translations(
        hass: HomeAssistant,
        language: str,
        category: str,
        integrations: Iterable[str] | None = None,
        config_flow: bool | None = None,
    ) -> dict[str, Any]:
        """Return all backend translations."""
        return translations[language]

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities([TranslatedDeviceClassEntity(device_class, has_entity_name)])

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    with patch(
        "homeassistant.helpers.entity_platform.translation.async_get_translations",
        side_effect=async_get_translations,
    ):
        assert await entity_platform.async_setup_entry(config_entry)
        await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids()) == 1
    assert entity_registry.async_get(expected_entity_id) is not None


@pytest.mark.parametrize(
    (
        "config_entry_title",
        "entity_device_name",
        "entity_device_default_name",
        "expected_device_name",
    ),
    [
        ("Mock Config Entry Title", None, None, "Mock Config Entry Title"),
        ("Mock Config Entry Title", "", None, "Mock Config Entry Title"),
        ("Mock Config Entry Title", None, "Hello", "Hello"),
        ("Mock Config Entry Title", "Mock Device Name", None, "Mock Device Name"),
    ],
)
async def test_device_name_defaulting_config_entry(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    config_entry_title: str,
    entity_device_name: str | None,
    entity_device_default_name: str | None,
    expected_device_name: str,
) -> None:
    """Test setting the device name based on input info."""
    device_info = {
        "connections": {(dr.CONNECTION_NETWORK_MAC, "1234")},
    }

    if entity_device_default_name:
        device_info["default_name"] = entity_device_default_name
    else:
        device_info["name"] = entity_device_name

    class DeviceNameEntity(Entity):
        _attr_unique_id = "qwer"
        _attr_device_info = device_info

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities([DeviceNameEntity()])

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    config_entry = MockConfigEntry(title=config_entry_title, entry_id="super-mock-id")
    config_entry.add_to_hass(hass)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    # `default_name` is deprecated in the device registry; suppress the deprecation
    # report so it does not raise when the entity is added.
    with patch.object(dr, "report_usage"):
        assert await entity_platform.async_setup_entry(config_entry)
        await hass.async_block_till_done()

    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, "1234"), config_entry.entry_id
    )
    assert device is not None
    assert device.name == expected_device_name


@pytest.mark.parametrize(
    ("device_info", "number_of_entities"),
    [
        # No identifiers
        ({}, 1),  # Empty device info does not prevent the entity from being created
        ({"name": "bla"}, 0),
    ],
)
async def test_device_type_error_checking(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    device_info: dict,
    number_of_entities: int,
) -> None:
    """Test catching invalid device info."""

    class DeviceNameEntity(Entity):
        _attr_unique_id = "qwer"
        _attr_device_info = device_info

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities([DeviceNameEntity()])

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    config_entry = MockConfigEntry(
        title="Mock Config Entry Title", entry_id="super-mock-id"
    )
    config_entry.add_to_hass(hass)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    assert await entity_platform.async_setup_entry(config_entry)

    assert len(device_registry.devices) == 0
    assert len(entity_registry.entities) == number_of_entities
    assert len(hass.states.async_all()) == number_of_entities


def _mock_entity_implementing_device_info(
    device: dr.DeviceEntry, unique_id: str | None
) -> MockEntity:
    """Return an entity attaching a device by implementing device_info."""
    return MockEntity(
        unique_id=unique_id, device_info=DeviceInfo(identifiers={("test", "dev1")})
    )


def _mock_entity_setting_attr_device_info(
    device: dr.DeviceEntry, unique_id: str | None
) -> MockEntity:
    """Return an entity attaching a device by setting _attr_device_info."""
    ent = MockEntity(unique_id=unique_id)
    ent._attr_device_info = DeviceInfo(identifiers={("test", "dev1")})
    return ent


def _mock_entity_setting_device_entry(
    device: dr.DeviceEntry, unique_id: str | None
) -> MockEntity:
    """Return an entity attaching a device by setting device_entry."""
    ent = MockEntity(unique_id=unique_id)
    ent.device_entry = device
    return ent


@pytest.mark.parametrize(
    "make_entity",
    [
        pytest.param(_mock_entity_implementing_device_info, id="device_info"),
        pytest.param(_mock_entity_setting_attr_device_info, id="attr_device_info"),
        pytest.param(_mock_entity_setting_device_entry, id="device_entry"),
    ],
)
@pytest.mark.parametrize(
    ("unique_id", "reason"),
    [
        ("qwer", "without a config entry"),
        (None, "without a unique ID"),
    ],
)
async def test_reject_device_attach_reports_usage(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
    make_entity: Callable[[dr.DeviceEntry, str | None], MockEntity],
    unique_id: str | None,
    reason: str,
) -> None:
    """Test attaching a device is rejected and reports usage.

    A device can only be attached to an entity which has a unique ID and belongs
    to a config entry. The platform here has no config entry, so an entity that
    attaches a device is rejected: the attempt is reported and device_entry is
    cleared.
    """
    config_entry = MockConfigEntry()
    config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={("test", "dev1")}
    )

    ent = make_entity(device, unique_id)
    platform = MockEntityPlatform(hass)

    mock_integration = Mock(is_built_in=True, domain="test_platform")
    with (
        caplog.at_level(logging.WARNING),
        patch(
            "homeassistant.helpers.frame.async_get_issue_integration",
            return_value=mock_integration,
        ),
    ):
        await platform.async_add_entities([ent])

    assert (
        f"Detected that integration 'test_platform' "
        f"attempts to attach a device to an entity {reason}. "
        f"This will stop working in Home Assistant 2027.8.0"
    ) in caplog.text
    assert ent.device_entry is None


async def test_add_entity_unknown_subentry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test adding an entity to an unknown subentry."""

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities(
            [MockEntity(name="test", unique_id="unique")],
            config_subentry_id="unknown-subentry",
        )

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    assert not await entity_platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()
    full_name = f"{config_entry.domain}.{entity_platform.domain}"
    assert full_name not in hass.config.components
    assert len(hass.states.async_entity_ids()) == 0
    assert len(entity_registry.entities) == 0

    assert (
        "Can't add entities to unknown subentry unknown-subentry "
        "of config entry super-mock-id"
    ) in caplog.text


@pytest.mark.parametrize(
    "device_info_type",
    [
        pytest.param(dict, id="dict"),
        pytest.param(dr.ChildDeviceInfo, id="child_device_info"),
    ],
)
async def test_device_info_child_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    device_info_type: Callable[..., dr.ChildDeviceInfo | dict[str, Any]],
) -> None:
    """Test a child device info creates a child device and binds the entity."""
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)
    parent = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(config_entry.domain, "strip")},
        name="Power strip",
    )

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities(
            [
                MockEntity(
                    unique_id="power",
                    has_entity_name=True,
                    name="Power",
                    device_info=device_info_type(
                        identifiers={(config_entry.domain, "strip_outlet_1")},
                        name="Outlet 1",
                        parent_device_id=parent.id,
                    ),
                ),
            ]
        )

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    assert await entity_platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()

    child_device = device_registry.async_get_child_device_by_identifier(
        (config_entry.domain, "strip_outlet_1"), config_entry.entry_id
    )
    assert child_device is not None
    assert child_device.parent_device_id == parent.id
    assert child_device.name == "Outlet 1"

    entity_id = entity_registry.async_get_entity_id(
        "test_domain", config_entry.domain, "power"
    )
    # The generated entity id includes the parent and child device names
    assert entity_id == "test_domain.power_strip_outlet_1_power"
    entry = entity_registry.async_get(entity_id)
    assert entry is not None
    assert entry.device_id == child_device.id

    # The child device's name is the device part of the entity name
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.name == "Outlet 1 Power"


@pytest.mark.parametrize(
    "device_info_type",
    [
        pytest.param(dict, id="dict"),
        pytest.param(dr.ChildDeviceInfo, id="child_device_info"),
    ],
)
async def test_device_info_child_device_invalid(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
    device_info_type: Callable[..., dr.ChildDeviceInfo | dict[str, Any]],
) -> None:
    """Test an entity with an invalid child device info is not added."""
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities(
            [
                MockEntity(
                    unique_id="power",
                    device_info=device_info_type(
                        identifiers={(config_entry.domain, "strip_outlet_1")},
                        name="Outlet 1",
                        parent_device_id="nonexistent-device-id",
                    ),
                ),
            ]
        )

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    assert await entity_platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()

    assert not hass.states.async_entity_ids()
    assert not device_registry.child_devices
    assert "Not adding entity, error adding device" in caplog.text


async def test_device_info_parent_device_id_routing(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test parent_device_id in device info routes to a child or a main device.

    A device info carrying a parent_device_id creates a child device, while one
    without a parent_device_id creates a main device.
    """
    config_entry = MockConfigEntry(entry_id="super-mock-id")
    config_entry.add_to_hass(hass)
    parent = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(config_entry.domain, "strip")},
        name="Power strip",
    )

    async def async_setup_entry(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Mock setup entry method."""
        async_add_entities(
            [
                MockEntity(
                    unique_id="child",
                    device_info={
                        "identifiers": {(config_entry.domain, "child")},
                        "name": "Child",
                        "parent_device_id": parent.id,
                    },
                ),
                MockEntity(
                    unique_id="main",
                    device_info={
                        "identifiers": {(config_entry.domain, "main")},
                        "name": "Main",
                    },
                ),
                MockEntity(
                    unique_id="main_explicit_none",
                    device_info={
                        "identifiers": {(config_entry.domain, "main_none")},
                        "name": "Main explicit none",
                        "parent_device_id": None,
                    },
                ),
            ]
        )

    platform = MockPlatform(async_setup_entry=async_setup_entry)
    entity_platform = MockEntityPlatform(
        hass, platform_name=config_entry.domain, platform=platform
    )

    assert await entity_platform.async_setup_entry(config_entry)
    await hass.async_block_till_done()

    # A parent_device_id routes to a child device, not a main device
    child_device = device_registry.async_get_child_device_by_identifier(
        (config_entry.domain, "child"), config_entry.entry_id
    )
    assert isinstance(child_device, dr.ChildDeviceEntry)
    assert child_device.parent_device_id == parent.id
    assert (
        device_registry.async_get_device_by_identifier(
            (config_entry.domain, "child"), config_entry.entry_id
        )
        is None
    )

    # A device info without a parent_device_id routes to a main device, not a child
    main_device = device_registry.async_get_device_by_identifier(
        (config_entry.domain, "main"), config_entry.entry_id
    )
    assert isinstance(main_device, dr.DeviceEntry)
    assert (
        device_registry.async_get_child_device_by_identifier(
            (config_entry.domain, "main"), config_entry.entry_id
        )
        is None
    )

    # An explicit parent_device_id=None routes to a main device, not a child
    main_none_device = device_registry.async_get_device_by_identifier(
        (config_entry.domain, "main_none"), config_entry.entry_id
    )
    assert isinstance(main_none_device, dr.DeviceEntry)
    assert (
        device_registry.async_get_child_device_by_identifier(
            (config_entry.domain, "main_none"), config_entry.entry_id
        )
        is None
    )


async def test_reset_cancels_polling_timer_without_entities(
    hass: HomeAssistant,
) -> None:
    """Test reset stops polling when every entity was removed beforehand."""
    platform = MockEntityPlatform(hass)
    entity = MockEntity(name="test", should_poll=True)
    await platform.async_add_entities([entity])
    assert platform._async_polling_timer is not None

    await entity.async_remove()
    assert not platform.entities
    assert platform._async_polling_timer is not None

    await platform.async_reset()

    assert platform._async_polling_timer is None
