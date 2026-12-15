"""Test the Home Assistant local auth provider."""

import asyncio
import threading
from typing import Any
from unittest.mock import Mock, patch

import probatio
import pytest

from homeassistant import data_entry_flow
from homeassistant.auth import auth_manager_from_config, auth_store
from homeassistant.auth.models import User
from homeassistant.auth.providers import (
    InvalidStepUpError,
    auth_provider_from_config,
    homeassistant as hass_auth,
)
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component


@pytest.fixture
async def data(hass: HomeAssistant) -> hass_auth.Data:
    """Create a loaded data class."""
    data = hass_auth.Data(hass)
    await data.async_load()
    return data


@pytest.fixture
async def load_auth_component(hass: HomeAssistant) -> None:
    """Load the auth component for translations."""
    await async_setup_component(hass, "auth", {})


async def test_validating_password_invalid_user(data: hass_auth.Data) -> None:
    """Test validating an invalid user."""
    with pytest.raises(hass_auth.InvalidAuth):
        data.validate_login("non-existing", "pw")


async def test_not_allow_set_id() -> None:
    """Test we are not allowed to set an ID in config."""
    hass = Mock()
    hass.data = {}
    with pytest.raises(probatio.Invalid):
        await auth_provider_from_config(
            hass, None, {"type": "homeassistant", "id": "invalid"}
        )


async def test_new_users_populate_values(
    hass: HomeAssistant, data: hass_auth.Data
) -> None:
    """Test that we populate data for new users."""
    data.add_auth("hello", "test-pass")
    await data.async_save()

    manager = await auth_manager_from_config(hass, [{"type": "homeassistant"}], [])
    provider = manager.auth_providers[0]
    credentials = await provider.async_get_or_create_credentials({"username": "hello"})
    user = await manager.async_get_or_create_user(credentials)
    assert user.name == "hello"
    assert user.is_active


async def test_changing_password_raises_invalid_user(data: hass_auth.Data) -> None:
    """Test that changing password raises invalid user."""
    with pytest.raises(hass_auth.InvalidUser):
        data.change_password("non-existing", "pw")


# Modern mode


async def test_adding_user(data: hass_auth.Data) -> None:
    """Test adding a user."""
    data.add_auth("test-user", "test-pass")
    data.validate_login(" test-user ", "test-pass")


@pytest.mark.parametrize("username", ["test-user ", "TEST-USER"])
@pytest.mark.usefixtures("load_auth_component")
def test_adding_user_not_normalized(data: hass_auth.Data, username: str) -> None:
    """Test adding a user."""
    with pytest.raises(
        hass_auth.InvalidUsername, match=f'Username "{username}" is not normalized'
    ):
        data.add_auth(username, "test-pass")


@pytest.mark.usefixtures("load_auth_component")
def test_adding_user_duplicate_username(data: hass_auth.Data) -> None:
    """Test adding a user with duplicate username."""
    data.add_auth("test-user", "test-pass")

    with pytest.raises(
        hass_auth.InvalidUsername, match='Username "test-user" already exists'
    ):
        data.add_auth("test-user", "other-pass")


async def test_validating_password_invalid_password(data: hass_auth.Data) -> None:
    """Test validating an invalid password."""
    data.add_auth("test-user", "test-pass")

    with pytest.raises(hass_auth.InvalidAuth):
        data.validate_login(" test-user ", "invalid-pass")

    with pytest.raises(hass_auth.InvalidAuth):
        data.validate_login("test-user", "test-pass ")

    with pytest.raises(hass_auth.InvalidAuth):
        data.validate_login("test-user", "Test-pass")


async def test_changing_password(data: hass_auth.Data) -> None:
    """Test adding a user."""
    data.add_auth("test-user", "test-pass")
    data.change_password("TEST-USER ", "new-pass")

    with pytest.raises(hass_auth.InvalidAuth):
        data.validate_login("test-user", "test-pass")

    data.validate_login("test-UsEr", "new-pass")


async def test_password_truncated(data: hass_auth.Data) -> None:
    """Test long passwords are truncated before they are send to bcrypt for hashing.

    With bcrypt 5.0 passing a password longer than 72 bytes raises a ValueError.
    Previously the password was silently truncated.
    https://github.com/pyca/bcrypt/pull/1000
    """
    pwd_truncated = "hWwjDpFiYtDTaaMbXdjzeuKAPI3G4Di2mC92" * 4  # 72 chars
    long_pwd = pwd_truncated * 2  # 144 chars
    data.add_auth("test-user", long_pwd)
    data.validate_login("test-user", long_pwd)

    # As pwd are truncated, login will technically work with only the first 72 bytes.
    data.validate_login("test-user", pwd_truncated)
    with pytest.raises(hass_auth.InvalidAuth):
        data.validate_login("test-user", pwd_truncated[:71])


async def test_login_flow_validates(data: hass_auth.Data, hass: HomeAssistant) -> None:
    """Test login flow."""
    data.add_auth("test-user", "test-pass")
    await data.async_save()

    store = auth_store.AuthStore(hass)
    await store.async_load()
    provider = hass_auth.HassAuthProvider(hass, store, {"type": "homeassistant"})
    flow = await provider.async_login_flow({})
    result = await flow.async_step_init()
    assert result["type"] is data_entry_flow.FlowResultType.FORM

    result = await flow.async_step_init(
        {"username": "incorrect-user", "password": "test-pass"}
    )
    assert result["type"] is data_entry_flow.FlowResultType.FORM
    assert result["errors"]["base"] == "invalid_auth"

    result = await flow.async_step_init(
        {"username": "TEST-user ", "password": "incorrect-pass"}
    )
    assert result["type"] is data_entry_flow.FlowResultType.FORM
    assert result["errors"]["base"] == "invalid_auth"

    result = await flow.async_step_init(
        {"username": "test-USER", "password": "test-pass"}
    )
    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert result["data"].data["username"] == "test-user"


async def test_saving_loading(data: hass_auth.Data, hass: HomeAssistant) -> None:
    """Test saving and loading JSON."""
    data.add_auth("test-user", "test-pass")
    data.add_auth("second-user", "second-pass")
    await data.async_save()

    data = hass_auth.Data(hass)
    await data.async_load()
    data.validate_login("test-user ", "test-pass")
    data.validate_login("second-user ", "second-pass")


async def test_get_or_create_credentials(
    hass: HomeAssistant, data: hass_auth.Data
) -> None:
    """Test that we can get or create credentials."""
    manager = await auth_manager_from_config(hass, [{"type": "homeassistant"}], [])
    provider = manager.auth_providers[0]
    provider.data = data
    credentials1 = await provider.async_get_or_create_credentials({"username": "hello"})
    with patch.object(provider, "async_credentials", return_value=[credentials1]):
        credentials2 = await provider.async_get_or_create_credentials(
            {"username": "hello "}
        )
    assert credentials1 is credentials2


async def test_race_condition_in_data_loading(hass: HomeAssistant) -> None:
    """Test race condition in the hass_auth.Data loading.

    Ref issue: https://github.com/home-assistant/core/issues/21569
    """
    counter = 0

    async def mock_load(_):
        """Mock of homeassistant.helpers.storage.Store.async_load."""
        nonlocal counter
        counter += 1
        await asyncio.sleep(0)

    provider = hass_auth.HassAuthProvider(
        hass, auth_store.AuthStore(hass), {"type": "homeassistant"}
    )
    with patch("homeassistant.helpers.storage.Store.async_load", new=mock_load):
        task1 = provider.async_validate_login("user", "pass")
        task2 = provider.async_validate_login("user", "pass")
        results = await asyncio.gather(task1, task2, return_exceptions=True)
        assert counter == 1
        assert isinstance(results[0], hass_auth.InvalidAuth)
        # results[1] will be a TypeError if race condition occurred
        assert isinstance(results[1], hass_auth.InvalidAuth)


async def test_add_auth_concurrent_same_username(
    hass: HomeAssistant, data: hass_auth.Data
) -> None:
    """Test adding the same username twice at once stores one password."""
    provider = hass_auth.HassAuthProvider(
        hass, auth_store.AuthStore(hass), {"type": "homeassistant"}
    )
    provider.data = data
    # Both passwords are hashed at the same time, as in the race.
    both_hashing = threading.Barrier(2, timeout=5)
    hash_password = hass_auth.Data.hash_password

    def hash_together(
        data: hass_auth.Data, password: str, for_storage: bool = False
    ) -> bytes:
        both_hashing.wait()
        return hash_password(data, password, for_storage)

    with patch.object(hass_auth.Data, "hash_password", hash_together):
        results = await asyncio.gather(
            provider.async_add_auth("test-user", "first-pass"),
            provider.async_add_auth("test-user", "second-pass"),
            return_exceptions=True,
        )

    assert sum(isinstance(result, hass_auth.InvalidUser) for result in results) == 1
    assert [user["username"] for user in data.users] == ["test-user"]


async def test_add_hashed_auth_cancelled_while_writing(
    hass: HomeAssistant, data: hass_auth.Data, hass_storage: dict[str, Any]
) -> None:
    """Test a password whose adding is cancelled during the write isn't stored."""
    provider = hass_auth.HassAuthProvider(
        hass, auth_store.AuthStore(hass), {"type": "homeassistant"}
    )
    provider.data = data
    hashed_password = await provider.async_hash_password("test-pass")
    writing = asyncio.Event()
    finish_write = asyncio.Event()
    write = data._store._io.async_write

    async def finish_then_write(mode: str, json_data: str | bytes) -> None:
        await finish_write.wait()
        await write(mode, json_data)

    async def executor_write(mode: str, json_data: str | bytes) -> None:
        writing.set()
        # Cancelling the caller doesn't stop a write running in the executor.
        await asyncio.shield(hass.async_create_task(finish_then_write(mode, json_data)))

    with patch.object(data._store._io, "async_write", executor_write):
        task = hass.async_create_task(
            provider.async_add_hashed_auth("test-user", hashed_password)
        )
        await writing.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        finish_write.set()
        await hass.async_block_till_done()

    assert hass_storage[hass_auth.STORAGE_KEY]["data"]["users"] == []
    with pytest.raises(hass_auth.InvalidAuth):
        data.validate_login("test-user", "test-pass")


async def test_add_hashed_auth_cancelled_after_writing(
    hass: HomeAssistant, data: hass_auth.Data, hass_storage: dict[str, Any]
) -> None:
    """Test a password written just before its adding is cancelled isn't kept."""
    provider = hass_auth.HassAuthProvider(
        hass, auth_store.AuthStore(hass), {"type": "homeassistant"}
    )
    provider.data = data
    hashed_password = await provider.async_hash_password("test-pass")
    finish_write = asyncio.Event()
    write = data._store._io.async_write
    task: asyncio.Task[None] | None = None

    async def write_then_cancel(mode: str, json_data: str | bytes) -> None:
        await finish_write.wait()
        await write(mode, json_data)
        # The cancellation arrives before the adding resumes after the write.
        assert task is not None
        if not task.done():
            task.cancel()

    with patch.object(data._store._io, "async_write", write_then_cancel):
        task = hass.async_create_task(
            provider.async_add_hashed_auth("test-user", hashed_password)
        )
        finish_write.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        await hass.async_block_till_done()

    assert hass_storage[hass_auth.STORAGE_KEY]["data"]["users"] == []
    with pytest.raises(hass_auth.InvalidAuth):
        data.validate_login("test-user", "test-pass")


async def test_add_hashed_auth_removed_while_saving(
    hass: HomeAssistant, data: hass_auth.Data
) -> None:
    """Test a failed save of a password removed meanwhile raises the save error."""
    provider = hass_auth.HassAuthProvider(
        hass, auth_store.AuthStore(hass), {"type": "homeassistant"}
    )
    provider.data = data
    hashed_password = await provider.async_hash_password("test-pass")
    writing = asyncio.Event()
    finish_write = asyncio.Event()
    write = data._store._io.async_write

    async def first_write_fails(mode: str, json_data: str | bytes) -> None:
        if not writing.is_set():
            writing.set()
            await finish_write.wait()
            raise OSError("Disk full")
        await write(mode, json_data)

    with patch.object(data._store._io, "async_write", first_write_fails):
        task = hass.async_create_task(
            provider.async_add_hashed_auth("test-user", hashed_password)
        )
        await writing.wait()
        # Like removing its user while the password is saved.
        data.async_remove_auth("test-user")
        finish_write.set()

        with pytest.raises(OSError, match="Disk full"):
            await task
        await hass.async_block_till_done()

    with pytest.raises(hass_auth.InvalidAuth):
        data.validate_login("test-user", "test-pass")


async def test_add_hashed_auth_no_login_until_saved(
    hass: HomeAssistant, data: hass_auth.Data
) -> None:
    """Test a password can't log in before it is saved, as it may be removed again."""
    provider = hass_auth.HassAuthProvider(
        hass, auth_store.AuthStore(hass), {"type": "homeassistant"}
    )
    provider.data = data
    hashed_password = await provider.async_hash_password("test-pass")
    writing = asyncio.Event()
    finish_write = asyncio.Event()
    write = data._store._io.async_write

    async def slow_write(mode: str, json_data: str | bytes) -> None:
        writing.set()
        await finish_write.wait()
        await write(mode, json_data)

    with patch.object(data._store._io, "async_write", slow_write):
        task = hass.async_create_task(
            provider.async_add_hashed_auth("test-user", hashed_password)
        )
        await writing.wait()

        with pytest.raises(hass_auth.InvalidAuth):
            await provider.async_validate_login("test-user", "test-pass")

        finish_write.set()
        await task

    await provider.async_validate_login("test-user", "test-pass")


def test_change_username(data: hass_auth.Data) -> None:
    """Test changing username."""
    data.add_auth("test-user", "test-pass")
    users = data.users
    assert len(users) == 1
    assert users[0]["username"] == "test-user"

    data.change_username("test-user", "new-user")

    users = data.users
    assert len(users) == 1
    assert users[0]["username"] == "new-user"


def test_change_username_invalid_user(data: hass_auth.Data) -> None:
    """Test changing username raises on invalid user."""
    data.add_auth("test-user", "test-pass")
    users = data.users
    assert len(users) == 1
    assert users[0]["username"] == "test-user"

    with pytest.raises(hass_auth.InvalidUser):
        data.change_username("non-existing", "new-user")

    users = data.users
    assert len(users) == 1
    assert users[0]["username"] == "test-user"


@pytest.mark.usefixtures("load_auth_component")
async def test_change_username_not_normalized(
    data: hass_auth.Data, hass: HomeAssistant
) -> None:
    """Test changing username raises on not normalized username."""
    data.add_auth("test-user", "test-pass")

    with pytest.raises(
        hass_auth.InvalidUsername, match='Username "TEST-user " is not normalized'
    ):
        data.change_username("test-user", "TEST-user ")


async def test_change_username_not_until_saved(
    hass: HomeAssistant, data: hass_auth.Data
) -> None:
    """Test a username can't be changed before its password is saved."""
    provider = hass_auth.HassAuthProvider(
        hass, auth_store.AuthStore(hass), {"type": "homeassistant"}
    )
    provider.data = data
    hashed_password = await provider.async_hash_password("test-pass")
    writing = asyncio.Event()
    finish_write = asyncio.Event()
    write = data._store._io.async_write

    async def slow_write(mode: str, json_data: str | bytes) -> None:
        writing.set()
        await finish_write.wait()
        await write(mode, json_data)

    with patch.object(data._store._io, "async_write", slow_write):
        task = hass.async_create_task(
            provider.async_add_hashed_auth("test-user", hashed_password)
        )
        await writing.wait()

        with pytest.raises(hass_auth.InvalidUser):
            data.change_username("test-user", "new-user")

        finish_write.set()
        await task

    data.change_username("test-user", "new-user")
    data.validate_login("new-user", "test-pass")


async def _signed_in_user(
    hass: HomeAssistant, data: hass_auth.Data, password: str = "test-pass"
) -> tuple[hass_auth.HassAuthProvider, User]:
    """Return a provider and a user who signed in with a password."""
    data.add_auth("hello", password)
    await data.async_save()

    manager = await auth_manager_from_config(hass, [{"type": "homeassistant"}], [])
    provider = manager.auth_providers[0]
    assert isinstance(provider, hass_auth.HassAuthProvider)
    credentials = await provider.async_get_or_create_credentials({"username": "hello"})
    return provider, await manager.async_get_or_create_user(credentials)


@pytest.mark.parametrize(
    "password",
    [pytest.param("test-pass", id="password"), pytest.param("", id="empty-password")],
)
async def test_verify_step_up_accepts_the_current_password(
    hass: HomeAssistant, data: hass_auth.Data, password: str
) -> None:
    """Test a signed in user can prove who they are with their password."""
    provider, user = await _signed_in_user(hass, data, password)

    assert provider.async_get_username(user) == "hello"
    await provider.async_verify_step_up(user, {"password": password}, None)


@pytest.mark.parametrize(
    "step_up_data",
    [
        pytest.param({"password": "wrong-pass"}, id="wrong"),
        pytest.param({"password": ""}, id="empty"),
        pytest.param({}, id="missing"),
        pytest.param({"password": 1234}, id="not-a-string"),
    ],
)
async def test_verify_step_up_rejects_a_wrong_password(
    hass: HomeAssistant, data: hass_auth.Data, step_up_data: dict[str, Any]
) -> None:
    """Test only the current password verifies the user again."""
    provider, user = await _signed_in_user(hass, data)

    with pytest.raises(InvalidStepUpError):
        await provider.async_verify_step_up(user, step_up_data, None)


async def test_verify_step_up_needs_a_credential_of_this_provider(
    hass: HomeAssistant,
) -> None:
    """Test an account without a password login cannot be verified with one."""
    manager = await auth_manager_from_config(hass, [{"type": "homeassistant"}], [])
    provider = manager.auth_providers[0]
    assert isinstance(provider, hass_auth.HassAuthProvider)
    user = await manager.async_create_user("Alice")

    assert provider.async_get_username(user) is None
    with pytest.raises(InvalidStepUpError):
        await provider.async_verify_step_up(user, {"password": "test-pass"}, None)
