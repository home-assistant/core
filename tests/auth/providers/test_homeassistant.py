"""Test the Home Assistant local auth provider."""

import asyncio
from collections.abc import Awaitable, Callable
import threading
from typing import Any
from unittest.mock import Mock, patch

import probatio
import pytest
from pytest_homeassistant.common import MockUser

from homeassistant import data_entry_flow
from homeassistant.auth import (
    DuplicateCredentialsError,
    StaleCredentialsError,
    auth_manager_from_config,
    auth_store,
)
from homeassistant.auth.const import GROUP_ID_USER
from homeassistant.auth.models import Credentials, User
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


async def _async_replace_login(
    hass: HomeAssistant, provider: hass_auth.HassAuthProvider, user: User
) -> None:
    """Remove a user and give its username to a new one."""
    await hass.auth.async_remove_user(user)
    await provider.async_add_auth("test-user", "other-pass")
    credentials = await provider.async_get_or_create_credentials(
        {"username": "test-user"}
    )
    replacement = await hass.auth.async_create_user(
        "replacement", group_ids=[GROUP_ID_USER]
    )
    await hass.auth.async_link_user(replacement, credentials)


@pytest.mark.parametrize(
    "change_login",
    [
        pytest.param(
            lambda hass, provider, user: hass.auth.async_remove_user(user),
            id="user_removed",
        ),
        pytest.param(
            lambda hass, provider, user: hass.auth.async_remove_credentials(
                user.credentials[0]
            ),
            id="password_removed",
        ),
        pytest.param(
            lambda hass, provider, user: provider.async_change_username(
                user.credentials[0], "renamed"
            ),
            id="renamed",
        ),
        pytest.param(
            lambda hass, provider, user: provider.async_change_password(
                "test-user", "other-pass"
            ),
            id="password_changed",
        ),
        pytest.param(_async_replace_login, id="replaced"),
    ],
)
@pytest.mark.usefixtures("hass_owner_user")
async def test_login_changed_while_checked(
    hass: HomeAssistant,
    local_auth: hass_auth.HassAuthProvider,
    change_login: Callable[
        [HomeAssistant, hass_auth.HassAuthProvider, User], Awaitable[None]
    ],
) -> None:
    """Test a login changed while its password is checked is refused."""
    await local_auth.async_add_auth("test-user", "test-pass")
    credentials = await local_auth.async_get_or_create_credentials(
        {"username": "test-user"}
    )
    user = await hass.auth.async_create_user("test-user", group_ids=[GROUP_ID_USER])
    await hass.auth.async_link_user(user, credentials)
    checking = threading.Event()
    changed = threading.Event()
    checkpw = hass_auth.bcrypt.checkpw

    def checkpw_until_changed(password: bytes, hashed_password: bytes) -> bool:
        result = checkpw(password, hashed_password)
        checking.set()
        assert changed.wait(5)
        return result

    flow = await hass.auth.login_flow.async_init((local_auth.type, local_auth.id))
    with patch.object(hass_auth.bcrypt, "checkpw", checkpw_until_changed):
        configure = hass.async_create_task(
            hass.auth.login_flow.async_configure(
                flow["flow_id"], {"username": "test-user", "password": "test-pass"}
            )
        )
        assert await hass.async_add_executor_job(checking.wait, 5)
        await change_login(hass, local_auth, user)
        changed.set()
        result = await configure

    assert result["type"] is data_entry_flow.FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


def _swap_usernames(data: hass_auth.Data) -> None:
    """Give test-user the login of other-user, and the other way around."""
    data.change_username("test-user", "swapped-user")
    data.change_username("other-user", "test-user")
    data.change_username("swapped-user", "other-user")


@pytest.mark.parametrize(
    ("username", "password", "change_login", "restore_login"),
    [
        pytest.param(
            "new-user",
            "new-pass",
            lambda data: data.add_auth("new-user", "new-pass"),
            lambda data: data.async_remove_auth("new-user"),
            id="added_and_removed",
        ),
        pytest.param(
            "test-user",
            "other-pass",
            _swap_usernames,
            _swap_usernames,
            id="swapped_and_restored",
        ),
    ],
)
async def test_login_changed_and_restored_while_checked(
    hass: HomeAssistant,
    local_auth: hass_auth.HassAuthProvider,
    username: str,
    password: str,
    change_login: Callable[[hass_auth.Data], None],
    restore_login: Callable[[hass_auth.Data], None],
) -> None:
    """Test a login changed only while its password is checked is refused."""
    await local_auth.async_add_auth("test-user", "test-pass")
    await local_auth.async_add_auth("other-user", "other-pass")
    started = threading.Event()
    changed = threading.Event()
    checked = threading.Event()
    restored = threading.Event()
    add_executor_job = hass.async_add_executor_job

    def add_paused_executor_job(target: Callable[..., Any], *args: Any) -> Any:
        def run() -> Any:
            started.set()
            assert changed.wait(5)
            try:
                return target(*args)
            finally:
                checked.set()
                assert restored.wait(5)

        return add_executor_job(run)

    flow = await hass.auth.login_flow.async_init((local_auth.type, local_auth.id))
    with patch.object(hass, "async_add_executor_job", add_paused_executor_job):
        configure = hass.async_create_task(
            hass.auth.login_flow.async_configure(
                flow["flow_id"], {"username": username, "password": password}
            )
        )
        assert await hass.loop.run_in_executor(None, started.wait, 5)
        change_login(local_auth.data)
        changed.set()
        assert await hass.loop.run_in_executor(None, checked.wait, 5)
        restore_login(local_auth.data)
        restored.set()
        result = await configure

    assert result["type"] is data_entry_flow.FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def _async_redeem_and_remove(
    hass: HomeAssistant, credentials: Credentials, owner: MockUser
) -> None:
    """Create a user for new credentials and remove it again."""
    await hass.auth.async_remove_user(
        await hass.auth.async_get_or_create_user(credentials)
    )


@pytest.mark.parametrize(
    ("use_first", "error"),
    [
        pytest.param(
            lambda hass, credentials, owner: hass.auth.async_get_or_create_user(
                credentials
            ),
            DuplicateCredentialsError,
            id="redeemed",
        ),
        pytest.param(
            lambda hass, credentials, owner: hass.auth.async_link_user(
                owner, credentials
            ),
            DuplicateCredentialsError,
            id="linked",
        ),
        pytest.param(_async_redeem_and_remove, StaleCredentialsError, id="removed"),
    ],
)
async def test_other_sign_in_after_first_used(
    hass: HomeAssistant,
    local_auth: hass_auth.HassAuthProvider,
    hass_owner_user: MockUser,
    use_first: Callable[[HomeAssistant, Credentials, MockUser], Awaitable[object]],
    error: type[Exception],
) -> None:
    """Test a sign in gets no user once another one's new credentials were used."""
    await local_auth.async_add_auth("test-user", "test-pass")
    first = await local_auth.async_get_or_create_credentials({"username": "test-user"})
    second = await local_auth.async_get_or_create_credentials({"username": "test-user"})
    assert second is not first
    await use_first(hass, first, hass_owner_user)
    other = await hass.auth.async_create_user("other", group_ids=[GROUP_ID_USER])

    users = await hass.auth.async_get_users()
    with pytest.raises(error):
        await hass.auth.async_get_or_create_user(second)
    assert await hass.auth.async_get_users() == users
    with pytest.raises(error):
        await hass.auth.async_link_user(other, second)
    assert other.credentials == []


async def _async_replace_unlinked_login(
    provider: hass_auth.HassAuthProvider,
) -> None:
    """Remove a login without credentials and add its username again."""
    await provider.async_remove_auth("test-user")
    await provider.async_add_auth("test-user", "other-pass")


@pytest.mark.parametrize(
    "change_login",
    [
        pytest.param(
            lambda provider: provider.async_remove_auth("test-user"), id="removed"
        ),
        pytest.param(_async_replace_unlinked_login, id="replaced"),
        pytest.param(
            lambda provider: provider.async_change_password("test-user", "other-pass"),
            id="password_changed",
        ),
    ],
)
async def test_no_user_for_login_changed_after_sign_in(
    hass: HomeAssistant,
    local_auth: hass_auth.HassAuthProvider,
    hass_owner_user: MockUser,
    change_login: Callable[[hass_auth.HassAuthProvider], Awaitable[None]],
) -> None:
    """Test new credentials of a login changed after its sign in get no user."""
    await local_auth.async_add_auth("test-user", "test-pass")
    credentials = await local_auth.async_get_or_create_credentials(
        {"username": "test-user"}
    )
    await change_login(local_auth)

    users = await hass.auth.async_get_users()
    with pytest.raises(StaleCredentialsError):
        await hass.auth.async_get_or_create_user(credentials)
    assert await hass.auth.async_get_users() == users
    with pytest.raises(StaleCredentialsError):
        await hass.auth.async_link_user(hass_owner_user, credentials)
    assert hass_owner_user.credentials == []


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

    with (
        patch.object(data, "hash_password") as hash_password,
        pytest.raises(
            hass_auth.InvalidUsername, match='Username "test-user" already exists'
        ),
    ):
        data.add_auth("test-user", "other-pass")

    hash_password.assert_not_called()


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

    results = await asyncio.gather(
        provider.async_add_auth("test-user", "first-pass"),
        provider.async_add_auth("test-user", "second-pass"),
        return_exceptions=True,
    )

    assert results[0] is None
    assert isinstance(results[1], hass_auth.InvalidUsername)
    assert [user["username"] for user in data.users] == ["test-user"]
    data.validate_login("test-user", "first-pass")


async def test_change_password_username_reused_while_waiting(
    hass: HomeAssistant, data: hass_auth.Data
) -> None:
    """Test a waiting password change doesn't change the next user of the username."""
    provider = hass_auth.HassAuthProvider(
        hass, auth_store.AuthStore(hass), {"type": "homeassistant"}
    )
    provider.data = data
    data.add_auth("test-user", "test-pass")

    async with provider.change_lock:
        change = hass.async_create_task(
            provider.async_change_password("test-user", "new-pass")
        )
        data.change_username("test-user", "renamed-user")
        data.add_auth("test-user", "other-pass")

    with pytest.raises(hass_auth.InvalidUser):
        await change
    data.validate_login("test-user", "other-pass")
    data.validate_login("renamed-user", "test-pass")


async def test_add_auth_taken_username_is_not_hashed(
    hass: HomeAssistant, data: hass_auth.Data
) -> None:
    """Test adding a taken username fails before the password is hashed."""
    provider = hass_auth.HassAuthProvider(
        hass, auth_store.AuthStore(hass), {"type": "homeassistant"}
    )
    provider.data = data
    data.add_auth("test-user", "test-pass")

    with (
        patch.object(hass_auth.Data, "hash_password") as hash_password,
        pytest.raises(hass_auth.InvalidUsername),
    ):
        await provider.async_add_auth("test-user", "other-pass")

    hash_password.assert_not_called()


async def test_add_hashed_auth_failed_save_removes_it_from_storage(
    hass: HomeAssistant, hass_storage: dict[str, Any], data: hass_auth.Data
) -> None:
    """Test a password stored by an earlier save is removed when its own save fails."""
    provider = hass_auth.HassAuthProvider(
        hass, auth_store.AuthStore(hass), {"type": "homeassistant"}
    )
    provider.data = data
    hashed_password = await provider.async_hash_password("test-pass")
    save = hass_auth.Data.async_save
    failed: list[bool] = []

    async def store_then_fail_once(data: hass_auth.Data) -> None:
        await save(data)
        if not failed:
            failed.append(True)
            raise OSError("Disk full")

    with (
        patch.object(hass_auth.Data, "async_save", store_then_fail_once),
        pytest.raises(OSError, match="Disk full"),
    ):
        await provider.async_add_hashed_auth("test-user", hashed_password)

    assert hass_storage[hass_auth.STORAGE_KEY]["data"]["users"] == []


async def test_add_hashed_auth_failed_save_revokes_sign_in(
    hass: HomeAssistant, local_auth: hass_auth.HassAuthProvider
) -> None:
    """Test a sign in with a password whose save fails later gets no user."""
    hashed_password = await local_auth.async_hash_password("test-pass")
    signed_in: list[Credentials] = []

    async def sign_in_then_fail(data: hass_auth.Data) -> None:
        if not signed_in:
            await local_auth.async_validate_login("test-user", "test-pass")
            signed_in.append(
                await local_auth.async_get_or_create_credentials(
                    {"username": "test-user"}
                )
            )
            raise OSError("Disk full")

    with (
        patch.object(hass_auth.Data, "async_save", sign_in_then_fail),
        pytest.raises(OSError, match="Disk full"),
    ):
        await local_auth.async_add_hashed_auth("test-user", hashed_password)

    with pytest.raises(StaleCredentialsError):
        await hass.auth.async_get_or_create_user(signed_in[0])


async def test_add_hashed_auth_cancelled_while_saving(
    hass: HomeAssistant, data: hass_auth.Data
) -> None:
    """Test a password whose save is cancelled isn't kept in memory either."""
    provider = hass_auth.HassAuthProvider(
        hass, auth_store.AuthStore(hass), {"type": "homeassistant"}
    )
    provider.data = data
    hashed_password = await provider.async_hash_password("test-pass")
    cancelled: list[bool] = []

    async def cancel_first_save(data: hass_auth.Data) -> None:
        if not cancelled:
            cancelled.append(True)
            raise asyncio.CancelledError

    with (
        patch.object(hass_auth.Data, "async_save", cancel_first_save),
        pytest.raises(asyncio.CancelledError),
    ):
        await provider.async_add_hashed_auth("test-user", hashed_password)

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
