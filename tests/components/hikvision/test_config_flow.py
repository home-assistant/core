"""Test the Hikvision config flow."""

import asyncio
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
import threading
from typing import Any
from unittest.mock import MagicMock, patch
import uuid

import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry
import requests

from homeassistant.components.camera import (
    DATA_COMPONENT as CAMERA_DATA_COMPONENT,
    DynamicStreamSettings,
)
from homeassistant.components.hikvision.const import (
    CONF_CONFIRMED_ID,
    CONF_OWN_IDS,
    CONF_RANDOM_ID,
    CONF_RECORDER,
    CONF_RECORDER_ID,
    CONF_STABLE_ID,
    DOMAIN,
)
from homeassistant.components.hikvision.coordinator import (
    async_mark_login_rejected,
    async_note_rejected,
)
from homeassistant.components.stream import Stream
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    ConfigEntryState,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    Platform,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.selector import TextSelector, TextSelectorType
from homeassistant.helpers.translation import async_get_translations

from . import setup_integration
from .conftest import (
    TEST_DEVICE_ID,
    TEST_DEVICE_NAME,
    TEST_HOST,
    TEST_PASSWORD,
    TEST_PORT,
    TEST_USERNAME,
)

# A derived ID, as pyHik 0.5.1 gives for a device without an ID of its own.
DERIVED = uuid.uuid5(uuid.NAMESPACE_URL, "serialNumber:sn1")


@pytest.mark.usefixtures("mock_setup_entry")
async def test_form(hass: HomeAssistant, mock_hikcamera: MagicMock) -> None:
    """Test we get the form and can create entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TEST_DEVICE_NAME
    assert result["result"].unique_id == TEST_DEVICE_ID
    assert result["data"] == {
        CONF_HOST: TEST_HOST,
        CONF_PORT: TEST_PORT,
        CONF_USERNAME: TEST_USERNAME,
        CONF_PASSWORD: TEST_PASSWORD,
        CONF_SSL: False,
        CONF_VERIFY_SSL: True,
        CONF_RANDOM_ID: False,
    }

    # Certificate verification defaults to on; it is unused over plain HTTP
    mock_hikcamera.assert_called_once_with(
        f"http://{TEST_HOST}", TEST_PORT, TEST_USERNAME, TEST_PASSWORD, True
    )


@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_cannot_connect(
    hass: HomeAssistant, mock_hikcamera: MagicMock
) -> None:
    """Test we handle cannot connect error and can recover."""
    mock_hikcamera.return_value.get_id = None

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    # Recover from error
    mock_hikcamera.return_value.get_id = TEST_DEVICE_ID

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == TEST_DEVICE_ID


@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_exception(hass: HomeAssistant, mock_hikcamera: MagicMock) -> None:
    """Test we handle exception during connection and can recover."""
    mock_hikcamera.side_effect = requests.exceptions.RequestException(
        "Connection failed"
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    # Recover from error
    mock_hikcamera.side_effect = None
    mock_hikcamera.return_value.get_id = TEST_DEVICE_ID
    mock_hikcamera.return_value.get_name = TEST_DEVICE_NAME

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == TEST_DEVICE_ID


@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_unknown_exception(
    hass: HomeAssistant, mock_hikcamera: MagicMock
) -> None:
    """Test we handle unknown exception during connection and can recover."""
    mock_hikcamera.side_effect = Exception("Unexpected error")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "unknown"}

    # Recover from error
    mock_hikcamera.side_effect = None
    mock_hikcamera.return_value.get_id = TEST_DEVICE_ID
    mock_hikcamera.return_value.get_name = TEST_DEVICE_NAME

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == TEST_DEVICE_ID


@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_already_configured(
    hass: HomeAssistant, mock_hikcamera: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test we handle already configured devices."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("form", "verify_ssl"),
    [
        pytest.param({}, True, id="verified_by_default"),
        pytest.param({CONF_VERIFY_SSL: True}, True, id="verified"),
        pytest.param({CONF_VERIFY_SSL: False}, False, id="unverified"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_with_ssl(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    form: dict[str, bool],
    verify_ssl: bool,
) -> None:
    """Test the user flow passes HTTPS and the certificate choice to HikCamera."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: True,
            **form,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_SSL] is True
    assert result["data"][CONF_VERIFY_SSL] is verify_ssl
    assert result["result"].unique_id == TEST_DEVICE_ID
    mock_hikcamera.assert_called_once_with(
        f"https://{TEST_HOST}", TEST_PORT, TEST_USERNAME, TEST_PASSWORD, verify_ssl
    )


@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_invalid_auth(
    hass: HomeAssistant, mock_hikcamera: MagicMock
) -> None:
    """Test a rejected password is reported as such, and the user can recover."""
    mock_hikcamera.return_value.get_id = None
    mock_hikcamera.return_value.auth_failed = True

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    user_input = {
        CONF_HOST: TEST_HOST,
        CONF_PORT: TEST_PORT,
        CONF_USERNAME: TEST_USERNAME,
        CONF_PASSWORD: TEST_PASSWORD,
        CONF_SSL: False,
    }
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}

    mock_hikcamera.return_value.get_id = TEST_DEVICE_ID
    mock_hikcamera.return_value.auth_failed = False

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == TEST_DEVICE_ID


@pytest.mark.parametrize(
    ("stored", "returned"),
    [
        pytest.param(TEST_DEVICE_ID, TEST_DEVICE_ID, id="before_the_save"),
        # Its ID looks made up and nothing shows where it came from: the device
        # would otherwise be confirmed for an entry that is gone.
        pytest.param(
            str(uuid.uuid4()), uuid.uuid4(), id="before_the_device_is_confirmed"
        ),
    ],
)
async def test_a_reauthentication_of_an_entry_removed_meanwhile_ends(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    stored: str,
    returned: str | uuid.UUID,
) -> None:
    """Test credentials checked for an entry removed meanwhile are not saved."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=stored)
    mock_hikcamera.return_value.get_id = returned
    result = await mock_config_entry.start_reauth_flow(hass)

    def _connect(*args: object) -> MagicMock:
        # As the user removes the device while it is checked. A mocked job runs
        # in the event loop.
        hass.async_create_task(
            hass.config_entries.async_remove(mock_config_entry.entry_id)
        )
        return mock_hikcamera.return_value

    mock_hikcamera.side_effect = _connect
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
    )

    assert hass.config_entries.async_get_entry(mock_config_entry.entry_id) is None
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_removed"


async def test_reauth_of_an_older_entry_with_earlier_copies_needs_no_confirmation(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test copies under earlier made-up IDs settle the reauthentication too.

    A setup would have recorded that the entry's ID was made up, but the first one
    after the upgrade can have stopped at the rejected credentials.
    """
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, unique_id=str(uuid.uuid4())
    )
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, str(uuid.uuid4()))},
    )
    mock_hikcamera.return_value.get_id = uuid.uuid4()
    result = await mock_config_entry.start_reauth_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_RANDOM_ID] is True
    assert mock_config_entry.data[CONF_PASSWORD] == "new-password"


async def test_reauth_flow(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the stored credentials can be replaced."""
    await setup_integration(hass, mock_config_entry)

    result = await mock_config_entry.start_reauth_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"] == {"name": mock_config_entry.title}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: "new-user", CONF_PASSWORD: "new-password"},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_USERNAME] == "new-user"
    assert mock_config_entry.data[CONF_PASSWORD] == "new-password"
    # The rest of the entry is unchanged.
    assert mock_config_entry.data[CONF_HOST] == TEST_HOST
    assert mock_config_entry.data[CONF_PORT] == TEST_PORT
    # The new credentials are what the device was asked to accept.
    assert mock_hikcamera.call_args.args[2:4] == ("new-user", "new-password")


@pytest.mark.usefixtures("mock_hikcamera")
async def test_reauth_form_does_not_show_the_stored_password(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the form offers the stored username, but never the stored password."""
    await setup_integration(hass, mock_config_entry)

    result = await mock_config_entry.start_reauth_flow(hass)

    fields = {str(key): key for key in result["data_schema"].schema}
    assert fields[CONF_USERNAME].default() == TEST_USERNAME
    password = fields[CONF_PASSWORD]
    assert password.default is probatio.UNDEFINED
    assert not (password.description or {}).get("suggested_value")


@pytest.mark.usefixtures("mock_hikcamera")
async def test_reauth_success_message_comes_from_home_assistant(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the reason the reauthentication ends with has a text to show.

    Home Assistant translates it, so the integration does not repeat it in its
    strings.json (core's translation check refuses the duplicate).
    """
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reauth_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
    )
    await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert result["translation_domain"] == "homeassistant"
    translations = await async_get_translations(hass, "en", "config", ["homeassistant"])
    assert translations["component.homeassistant.config.abort.reauth_successful"]


@pytest.mark.parametrize(
    ("connection", "expected_url", "expected_verify_ssl"),
    [
        ({CONF_SSL: True, CONF_VERIFY_SSL: False}, f"https://{TEST_HOST}", False),
        # Entries created before the option existed verified only when using SSL.
        ({CONF_SSL: True}, f"https://{TEST_HOST}", True),
        ({CONF_SSL: False}, f"http://{TEST_HOST}", False),
    ],
    ids=["unverified", "legacy_https_entry", "legacy_http_entry"],
)
async def test_reauth_flow_keeps_the_certificate_setting(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    connection: dict[str, bool],
    expected_url: str,
    expected_verify_ssl: bool,
) -> None:
    """Test reauthentication connects the way the entry was set up."""
    data = {
        **{
            key: value
            for key, value in mock_config_entry.data.items()
            if key not in (CONF_SSL, CONF_VERIFY_SSL)
        },
        **connection,
    }
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, data=data)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    result = await mock_config_entry.start_reauth_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: "new-user", CONF_PASSWORD: "new-password"},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    # The check of the new credentials, then the reload.
    connections = [
        call.args
        for call in mock_hikcamera.call_args_list
        if call.args[2:4] == ("new-user", "new-password")
    ]
    assert (
        connections
        == [(expected_url, TEST_PORT, "new-user", "new-password", expected_verify_ssl)]
        * 2
    )


@pytest.mark.parametrize(
    ("get_id", "auth_failed", "side_effect", "error"),
    [
        (None, True, None, "invalid_auth"),
        (None, False, None, "cannot_connect"),
        (TEST_DEVICE_ID, False, requests.exceptions.ConnectionError, "cannot_connect"),
        (TEST_DEVICE_ID, False, RuntimeError, "unknown"),
    ],
)
async def test_reauth_flow_errors(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    get_id: str | None,
    auth_failed: bool,
    side_effect: type[Exception] | None,
    error: str,
) -> None:
    """Test reauthentication reports why the credentials were not accepted."""
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reauth_flow(hass)
    user_input = {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "wrong"}

    mock_hikcamera.return_value.get_id = get_id
    mock_hikcamera.return_value.auth_failed = auth_failed
    mock_hikcamera.side_effect = side_effect
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": error}

    # Recover from the error
    mock_hikcamera.return_value.get_id = TEST_DEVICE_ID
    mock_hikcamera.return_value.auth_failed = False
    mock_hikcamera.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "right"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_PASSWORD] == "right"


async def test_a_device_a_setup_loaded_with_its_own_id_is_reauthenticated(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the camera a setup loaded under its own ID is not refused afterwards.

    It replaced the entry's camera at its address: the setup took it, so its
    credentials can be given again.
    """
    mock_hikcamera.return_value.get_id = "DS-REPLACEMENT"
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    result = await mock_config_entry.start_reauth_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "right"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"


_DERIVED_ID = uuid.uuid5(uuid.NAMESPACE_URL, "serialNumber:sn1")
# What a reauthentication is given.
REAUTH_INPUT = {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"}


@pytest.mark.parametrize(
    ("stored_id", "reported_id", "random_id", "recorder_id", "kept"),
    [
        pytest.param(str(uuid.uuid4()), uuid.uuid4(), True, {}, False, id="made_up"),
        pytest.param(None, TEST_DEVICE_ID, False, {}, False, id="no_id"),
        pytest.param(TEST_DEVICE_ID, TEST_DEVICE_ID, False, {}, True, id="own"),
        # The stable ID the recorder was recorded with: the same recorder.
        pytest.param(
            str(uuid.uuid4()),
            _DERIVED_ID,
            True,
            {CONF_RECORDER_ID: str(_DERIVED_ID)},
            True,
            id="recorded_stable_id",
        ),
        pytest.param(
            str(uuid.uuid4()),
            uuid.uuid5(uuid.NAMESPACE_URL, "serialNumber:another"),
            True,
            {CONF_RECORDER_ID: str(_DERIVED_ID)},
            False,
            id="another_stable_id",
        ),
    ],
)
async def test_a_reauthentication_that_cannot_check_the_device_finds_its_kind_again(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    stored_id: str | None,
    reported_id: uuid.UUID | str,
    random_id: bool,
    recorder_id: dict[str, str],
    kept: bool,
) -> None:
    """Test a device set up as a recorder is found out to be one again.

    Nothing shows the device a made-up ID answers with is the one set up before, nor
    any device for an entry without an ID: a camera at the recorder's address would
    be set up as an NVR.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Front Camera",
        unique_id=stored_id,
        data={
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_RANDOM_ID: random_id,
            CONF_RECORDER: True,
            **recorder_id,
        },
    )
    entry.add_to_hass(hass)
    mock_hikcamera.return_value.get_id = reported_id
    result = await entry.start_reauth_flow(hass)

    with patch(
        "homeassistant.components.hikvision.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
        )
        await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert (CONF_RECORDER in entry.data) is kept


@pytest.mark.parametrize(
    ("stored_unique_id", "returned_id", "reason"),
    [
        # An entry whose ID looks made up, with nothing to show it was, is
        # checked against a device's own ID.
        (str(uuid.uuid4()), "DS-OWN000000000000000", "wrong_device"),
        # A derived ID is stable: the same one is the same device...
        (str(_DERIVED_ID), _DERIVED_ID, "reauth_successful"),
        # ...another derived one, or a random one, is not.
        (
            str(_DERIVED_ID),
            uuid.uuid5(uuid.NAMESPACE_URL, "serialNumber:sn2"),
            "wrong_device",
        ),
        (str(_DERIVED_ID), uuid.uuid4(), "wrong_device"),
        # A real device ID, and a real one that is a UUID: still checked.
        (TEST_DEVICE_ID, uuid.uuid4(), "wrong_device"),
        ("88cbe8b2-6b7b-11b2-8094-c056e3e9a4c2", uuid.uuid4(), "wrong_device"),
    ],
    ids=[
        "unknown_origin_own_id",
        "same_derived",
        "other_derived",
        "derived_then_random",
        "real_id",
        "real_uuid_id",
    ],
)
async def test_reauth_flow_device_with_a_made_up_id(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    stored_unique_id: str,
    returned_id: uuid.UUID | str,
    reason: str,
) -> None:
    """Test only an entry with a random ID made up by pyHik skips the device check.

    pyHik before 0.5.1 makes up a random UUID for a device whose own ID is too
    short, a new one at every connection: an entry made with one cannot be checked.
    The stable ID later versions derive is checked like a real one.
    """
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, unique_id=stored_unique_id
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    result = await mock_config_entry.start_reauth_flow(hass)

    mock_hikcamera.return_value.get_id = returned_id
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    saved = reason == "reauth_successful"
    assert (mock_config_entry.data[CONF_PASSWORD] == "new-password") is saved
    assert mock_config_entry.unique_id == stored_unique_id


@pytest.mark.parametrize(
    ("created_id", "random_id", "reason"),
    [
        # pyHik makes up an ID as a UUID object: another one is the same device.
        pytest.param(uuid.uuid4(), True, "reauth_successful", id="made_up"),
        # A device's own ID is a string, also a random UUID: it is checked.
        pytest.param(str(uuid.uuid4()), False, "wrong_device", id="own_random_uuid"),
        # The stable ID pyHik derives from the serial is checked like a real one.
        pytest.param(
            uuid.uuid5(uuid.NAMESPACE_URL, "serialNumber:sn1"),
            False,
            "wrong_device",
            id="derived",
        ),
    ],
)
async def test_where_a_new_entrys_id_came_from_decides_its_reauth(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    created_id: uuid.UUID | str,
    random_id: bool,
    reason: str,
) -> None:
    """Test the user flow records where the ID came from, which the reauth checks.

    The entry stores the ID as a string. The device then answers with a made-up
    ID, as another device at the same address could.
    """
    mock_hikcamera.return_value.get_id = created_id
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
        },
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.unique_id == str(created_id)
    assert entry.data[CONF_RANDOM_ID] is random_id

    entry.async_start_reauth(hass)
    await hass.async_block_till_done()
    [flow] = hass.config_entries.flow.async_progress()
    mock_hikcamera.return_value.get_id = uuid.uuid4()
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    saved = reason == "reauth_successful"
    assert (entry.data[CONF_PASSWORD] == "new-password") is saved


@pytest.mark.usefixtures("mock_setup_entry")
async def test_an_earlier_reauth_submission_does_not_overwrite_newer_settings(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test each submission checks against the settings it found itself.

    Another submission made after newer settings were saved would otherwise make
    the first one's credentials, checked meanwhile, overwrite them.
    """
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reauth_flow(hass)
    flow_id = result["flow_id"]
    releases: list[asyncio.Event] = []

    async def _slow_connect(*args: object, **kwargs: object) -> MagicMock:
        release = asyncio.Event()
        releases.append(release)
        await release.wait()
        return mock_hikcamera.return_value

    with patch(
        "homeassistant.components.hikvision.config_flow._async_connect",
        _slow_connect,
    ):
        first = hass.async_create_task(
            hass.config_entries.flow.async_configure(
                flow_id, {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "first"}
            )
        )
        await asyncio.sleep(0)
        hass.config_entries.async_update_entry(
            mock_config_entry,
            data={**mock_config_entry.data, CONF_PASSWORD: "newer-password"},
        )
        second = hass.async_create_task(
            hass.config_entries.flow.async_configure(
                flow_id, {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "second"}
            )
        )
        await asyncio.sleep(0)
        releases[0].set()
        result = await first
        releases[1].set()
        await second
    await hass.async_block_till_done()

    assert result["reason"] == "settings_changed"
    assert mock_config_entry.data[CONF_PASSWORD] != "first"


def _end_the_flow(hass: HomeAssistant, entry: MockConfigEntry, flow_id: str) -> None:
    """End the flow, as a setup that worked does."""
    hass.config_entries.flow.async_abort(flow_id)


def _save_newer_settings(
    hass: HomeAssistant, entry: MockConfigEntry, flow_id: str
) -> None:
    """Save newer settings, as another flow does."""
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_PASSWORD: "newer-password"}
    )


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("meanwhile", "password"),
    [
        pytest.param(_save_newer_settings, "newer-password", id="saved_elsewhere"),
        pytest.param(_end_the_flow, TEST_PASSWORD, id="ended"),
    ],
)
@pytest.mark.parametrize(
    ("source", "user_input"),
    [
        (
            "reauth",
            {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
        ),
        (
            "reconfigure",
            {
                CONF_HOST: "192.168.1.200",
                CONF_PORT: TEST_PORT,
                CONF_SSL: False,
                CONF_VERIFY_SSL: True,
                CONF_USERNAME: TEST_USERNAME,
            },
        ),
    ],
    ids=["reauth", "reconfigure"],
)
async def test_reauth_credentials_overtaken_while_checked_are_not_saved(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    meanwhile: Callable[[HomeAssistant, MockConfigEntry, str], None],
    password: str,
    source: str,
    user_input: dict[str, Any],
) -> None:
    """Test credentials checked while the flow ended, or others were saved, wait.

    Saved, they would overwrite newer ones and reload the entry again. Nor is what
    the device showed recorded: it may be another than the newer settings reach.
    """
    mock_config_entry.add_to_hass(hass)
    result = await getattr(mock_config_entry, f"start_{source}_flow")(hass)
    flow_id = result["flow_id"]
    camera = mock_hikcamera.return_value

    def _connect(*args: object, **kwargs: object) -> MagicMock:
        # On the loop: the mocked class is made there.
        meanwhile(hass, mock_config_entry, flow_id)
        return camera

    mock_hikcamera.side_effect = _connect

    result = await hass.config_entries.flow.async_configure(flow_id, user_input)
    await hass.async_block_till_done()

    assert result["reason"] == "settings_changed"
    assert mock_config_entry.data[CONF_PASSWORD] == password
    assert CONF_RANDOM_ID not in mock_config_entry.data


_SAME_DERIVED_ID = uuid.uuid5(uuid.NAMESPACE_URL, "macAddress:cc")


@pytest.mark.parametrize(
    ("stored_unique_id", "returned_id", "reason"),
    [
        # A derived one: the device answers with a made-up one...
        pytest.param(
            uuid.uuid5(uuid.NAMESPACE_URL, "macAddress:aa"),
            uuid.uuid4(),
            "wrong_device",
            id="derived_then_made_up",
        ),
        # ...with the derived one it had, compared as text...
        pytest.param(
            _SAME_DERIVED_ID, _SAME_DERIVED_ID, "reauth_successful", id="same_derived"
        ),
        # ...or with another one.
        pytest.param(
            _SAME_DERIVED_ID,
            uuid.uuid5(uuid.NAMESPACE_URL, "macAddress:dd"),
            "wrong_device",
            id="other_derived",
        ),
        # A random one, with nothing to show it was made up: a device's own ID is
        # checked against it.
        pytest.param(
            uuid.uuid4(), "DS-OWN000000000000000", "wrong_device", id="random_then_own"
        ),
    ],
)
async def test_reauth_of_an_entry_that_kept_a_uuid_object(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    stored_unique_id: uuid.UUID,
    returned_id: uuid.UUID | str,
    reason: str,
) -> None:
    """Test an entry that kept pyHik's UUID object as its ID is reauthenticated.

    Entries created before the user flow stored a string kept it, without a record
    of where it came from. A derived one is checked like any other, as text: the
    device that gives the same one again is accepted.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=TEST_DEVICE_NAME,
        data={
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
        },
        unique_id=stored_unique_id,
    )
    entry.add_to_hass(hass)
    mock_hikcamera.return_value.get_id = returned_id
    result = await entry.start_reauth_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    saved = reason == "reauth_successful"
    assert (entry.data[CONF_PASSWORD] == "new-password") is saved


_RANDOM = uuid.uuid4()
_DERIVED_SN3 = uuid.uuid5(uuid.NAMESPACE_URL, "serialNumber:sn3")


@pytest.mark.parametrize(
    "stored_unique_id",
    [str(uuid.uuid4()), uuid.uuid4()],
    ids=["text", "uuid_object"],
)
@pytest.mark.parametrize(
    ("returned_id", "confirmed"),
    [
        (_RANDOM, True),
        (_DERIVED_SN3, str(_DERIVED_SN3)),
    ],
    ids=["made_up", "derived"],
)
async def test_reauth_asks_whether_a_device_without_an_id_is_the_entrys(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    stored_unique_id: uuid.UUID | str,
    returned_id: uuid.UUID,
    confirmed: str | bool,
) -> None:
    """Test the reauthentication of an entry whose ID may not be made up asks first.

    Its ID looks made up, but nothing shows it was, and the device answers with a
    made-up ID: another device at its address could too. Confirmed, the
    credentials are saved, and the entry records that its ID was made up.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=TEST_DEVICE_NAME,
        data={
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
        },
        unique_id=stored_unique_id,
    )
    entry.add_to_hass(hass)
    mock_hikcamera.return_value.get_id = returned_id
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm_device"
    assert entry.data[CONF_PASSWORD] == TEST_PASSWORD

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new-password"
    assert entry.data[CONF_RANDOM_ID] is True
    # A derived ID is kept, to be checked again: a random one cannot be.
    assert entry.data[CONF_CONFIRMED_ID] == confirmed


_CONFIRMED = uuid.uuid5(uuid.NAMESPACE_URL, "serialNumber:sn3")
_MADE_UP = uuid.uuid4()


def _confirmed_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Add an entry whose device the user confirmed, with a derived ID."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=TEST_DEVICE_NAME,
        data={
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
            CONF_RANDOM_ID: True,
            CONF_CONFIRMED_ID: str(_CONFIRMED),
        },
        unique_id=str(uuid.uuid4()),
    )
    entry.add_to_hass(hass)
    return entry


async def test_reauth_of_a_confirmed_device_with_its_derived_id_asks_nothing(
    hass: HomeAssistant, mock_hikcamera: MagicMock
) -> None:
    """Test a device confirmed with a derived ID that gives it again is not asked."""
    entry = _confirmed_entry(hass)
    mock_hikcamera.return_value.get_id = _CONFIRMED
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
    )
    await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new-password"
    assert entry.data[CONF_CONFIRMED_ID] == str(_CONFIRMED)


@pytest.mark.parametrize(
    "other",
    [
        pytest.param(uuid.uuid5(uuid.NAMESPACE_URL, "serialNumber:sn4"), id="derived"),
        # pyHik derives one from any serial number or MAC address: a device that
        # reports neither is another one.
        pytest.param(uuid.uuid4(), id="random"),
    ],
)
async def test_reauth_of_a_confirmed_device_with_another_derived_id_is_refused(
    hass: HomeAssistant, mock_hikcamera: MagicMock, other: uuid.UUID
) -> None:
    """Test a device confirmed with a derived ID that gives another one is refused.

    Another device at its address would: checked as the stable ID of the entry,
    until a setup records it.
    """
    entry = _confirmed_entry(hass)
    mock_hikcamera.return_value.get_id = other
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
    )

    assert result["reason"] == "wrong_device"
    assert entry.data[CONF_PASSWORD] == TEST_PASSWORD
    assert entry.data[CONF_CONFIRMED_ID] == str(_CONFIRMED)


@pytest.mark.parametrize(
    ("confirmation", "reason", "password"),
    [
        ({}, "reauth_successful", "new-password"),
        ({CONF_CONFIRMED_ID: True}, "wrong_device", TEST_PASSWORD),
    ],
    ids=["shown", "confirmed"],
)
async def test_reauth_of_a_made_up_id_takes_a_device_with_its_own_id(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    confirmation: dict[str, bool],
    reason: str,
    password: str,
) -> None:
    """Test an entry whose ID pyHik made up is not checked against a device's own ID.

    The made-up ID tells nothing of the device, and the setup takes the device
    that answers: so does the reauthentication. Not if only the user confirmed it
    was made up: the entry's ID may be the device's own, unavailable then.
    """
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=str(uuid.uuid4()),
        data={
            **mock_config_entry.data,
            CONF_RANDOM_ID: True,
            **confirmation,
        },
    )
    result = await mock_config_entry.start_reauth_flow(hass)

    mock_hikcamera.return_value.get_id = "a-device-with-its-own-id"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert mock_config_entry.data[CONF_PASSWORD] == password


async def test_reauth_flow_wrong_device(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the credentials cannot be used to switch to another device."""
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reauth_flow(hass)

    mock_hikcamera.return_value.get_id = "another-device"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_device"
    assert mock_config_entry.data[CONF_PASSWORD] == TEST_PASSWORD


async def test_reauth_of_a_made_up_id_checks_the_own_id_it_recorded(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a device's own ID that a setup recorded for a made-up entry is checked.

    The setup took the device that answered with it: another one is refused.
    """
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=str(uuid.uuid4()),
        data={**mock_config_entry.data, CONF_RANDOM_ID: True},
    )
    mock_hikcamera.return_value.get_id = "a-device-with-its-own-id"
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.data[CONF_STABLE_ID] == "a-device-with-its-own-id"
    result = await mock_config_entry.start_reauth_flow(hass)

    mock_hikcamera.return_value.get_id = "another-device"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_device"
    assert mock_config_entry.data[CONF_PASSWORD] == TEST_PASSWORD


@pytest.mark.usefixtures("mock_hikcamera")
async def test_reauth_of_an_entry_without_an_id(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an entry from before entries stored an ID can be reauthenticated.

    It has nothing to check the device against: it is not taken for another one.
    """
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=None)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    result = await mock_config_entry.start_reauth_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_PASSWORD] == "new-password"
    assert mock_config_entry.unique_id is None


async def _async_until(event: threading.Event) -> None:
    """Wait for an event of a worker thread, without taking a worker."""
    for _ in range(1000):
        if event.is_set():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("Not set")


@contextmanager
def _hold_the_check_of(
    mock_hikcamera: MagicMock, password: str
) -> Generator[tuple[threading.Event, threading.Event]]:
    """Hold the check of the device with a password until it is released.

    Yield the event set once it is held, and the one that releases it. Not a mock:
    the test executor runs a mock in the event loop, which would block it.
    """
    held = threading.Event()
    release = threading.Event()

    def connect(*args: Any) -> MagicMock:
        if args[3] == password:
            held.set()
            release.wait(10)
        return mock_hikcamera(*args)

    with patch("homeassistant.components.hikvision.config_flow.HikCamera", connect):
        yield held, release


async def test_a_reauth_whose_settings_were_reconfigured_meanwhile_saves_nothing(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a reauthentication does not undo what a reconfiguration saved meanwhile.

    It checked its credentials at the address the entry had before, and the reload
    after the reconfiguration ends it, but its step still runs to its end.
    """
    await setup_integration(hass, mock_config_entry)
    with _hold_the_check_of(mock_hikcamera, "reauth-password") as (held, release):
        reauth = await mock_config_entry.start_reauth_flow(hass)
        pending = hass.async_create_task(
            hass.config_entries.flow.async_configure(
                reauth["flow_id"],
                {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "reauth-password"},
            )
        )
        await _async_until(held)

        reconfigure = await mock_config_entry.start_reconfigure_flow(hass)
        reconfigure = await hass.config_entries.flow.async_configure(
            reconfigure["flow_id"],
            {
                CONF_HOST: "192.168.1.200",
                CONF_PORT: TEST_PORT,
                CONF_SSL: False,
                CONF_VERIFY_SSL: True,
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: "reconfigured-password",
            },
        )
        assert reconfigure["reason"] == "reconfigure_successful"
        release.set()
        result = await pending
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "settings_changed"
    assert mock_config_entry.data[CONF_HOST] == "192.168.1.200"
    assert mock_config_entry.data[CONF_PASSWORD] == "reconfigured-password"
    assert mock_config_entry.state is ConfigEntryState.LOADED


async def test_a_reauth_whose_settings_changed_before_the_reload_saves_nothing(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a reauthentication still open once other settings are saved saves nothing.

    The reload that would end it has not run yet.
    """
    await setup_integration(hass, mock_config_entry)
    with _hold_the_check_of(mock_hikcamera, "reauth-password") as (held, release):
        reauth = await mock_config_entry.start_reauth_flow(hass)
        pending = hass.async_create_task(
            hass.config_entries.flow.async_configure(
                reauth["flow_id"],
                {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "reauth-password"},
            )
        )
        await _async_until(held)

        with patch.object(hass.config_entries, "async_schedule_reload"):
            reconfigure = await mock_config_entry.start_reconfigure_flow(hass)
            reconfigure = await hass.config_entries.flow.async_configure(
                reconfigure["flow_id"],
                {
                    CONF_HOST: "192.168.1.200",
                    CONF_PORT: TEST_PORT,
                    CONF_SSL: False,
                    CONF_VERIFY_SSL: True,
                    CONF_USERNAME: TEST_USERNAME,
                    CONF_PASSWORD: "reconfigured-password",
                },
            )
            release.set()
            result = await pending
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "settings_changed"
    assert mock_config_entry.data[CONF_PASSWORD] == "reconfigured-password"


async def test_a_reauth_ended_while_it_checks_saves_nothing(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a reauthentication ended while its credentials are checked saves nothing."""
    await setup_integration(hass, mock_config_entry)
    with _hold_the_check_of(mock_hikcamera, "reauth-password") as (held, release):
        reauth = await mock_config_entry.start_reauth_flow(hass)
        pending = hass.async_create_task(
            hass.config_entries.flow.async_configure(
                reauth["flow_id"],
                {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "reauth-password"},
            )
        )
        await _async_until(held)

        hass.config_entries.flow.async_abort(reauth["flow_id"])
        release.set()
        result = await pending
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "settings_changed"
    assert mock_config_entry.data[CONF_PASSWORD] == TEST_PASSWORD


async def _async_reject_while_loaded(
    hass: HomeAssistant, entry: MockConfigEntry, camera: MagicMock
) -> None:
    """Have the device reject the credentials of the loaded entry."""
    async_mark_login_rejected(hass, entry)


async def _async_reject_a_setup(
    hass: HomeAssistant, entry: MockConfigEntry, camera: MagicMock
) -> None:
    """Have the device reject the credentials of the entry's next setup."""
    camera.get_id = None
    camera.auth_failed = True
    await hass.config_entries.async_reload(entry.entry_id)


async def _async_close(hass: HomeAssistant, flow_id: str) -> None:
    """Close the form without saving."""
    hass.config_entries.flow.async_abort(flow_id)


async def _async_save(hass: HomeAssistant, flow_id: str) -> None:
    """Save new credentials with the form."""
    result = await hass.config_entries.flow.async_configure(
        flow_id,
        {
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: "new-password",
        },
    )
    assert result["reason"] == "reconfigure_successful"


@pytest.mark.parametrize(
    "reject",
    [
        pytest.param(_async_reject_while_loaded, id="loaded"),
        pytest.param(_async_reject_a_setup, id="setup_failed"),
    ],
)
@pytest.mark.parametrize(
    ("end", "asked"),
    [
        pytest.param(_async_close, [SOURCE_REAUTH], id="closed"),
        # The reload applies them.
        pytest.param(_async_save, [], id="saved"),
    ],
)
async def test_a_rejection_during_a_reconfiguration_asks_for_credentials_after(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    reject: Callable[[HomeAssistant, MockConfigEntry, MagicMock], Awaitable[None]],
    end: Callable[[HomeAssistant, str], Awaitable[None]],
    asked: list[str],
) -> None:
    """Test the credentials rejected while the form was open are asked for after.

    Home Assistant starts no reauthentication while the form is open, also for a
    setup that fails with them. Not once it saved new settings.
    """
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    await reject(hass, mock_config_entry, mock_hikcamera.return_value)
    await hass.async_block_till_done()
    assert not list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))
    camera = mock_hikcamera.return_value
    camera.get_id = TEST_DEVICE_ID
    camera.auth_failed = False

    await end(hass, result["flow_id"])
    await hass.async_block_till_done()

    flows = mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH})
    assert [flow["context"]["source"] for flow in flows] == asked


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_rejection_is_asked_about_once_the_last_form_closes(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the credentials rejected while two forms were open are asked for later.

    Home Assistant holds the prompt back while either is open.
    """
    await setup_integration(hass, mock_config_entry)
    first = await mock_config_entry.start_reconfigure_flow(hass)
    second = await mock_config_entry.start_reconfigure_flow(hass)
    async_mark_login_rejected(hass, mock_config_entry)
    await hass.async_block_till_done()

    hass.config_entries.flow.async_abort(first["flow_id"])
    await hass.async_block_till_done()
    assert not list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))

    hass.config_entries.flow.async_abort(second["flow_id"])
    await hass.async_block_till_done()
    assert list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


async def test_reconfigure_flow(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test where and how the device is reached can be changed."""
    await setup_integration(hass, mock_config_entry)

    result = await mock_config_entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["description_placeholders"] == {"name": mock_config_entry.title}
    # The form starts from what the entry has now
    assert {
        str(key): (key.description or {}).get("suggested_value")
        for key in result["data_schema"].schema
    } == {
        CONF_HOST: TEST_HOST,
        CONF_PORT: TEST_PORT,
        CONF_SSL: False,
        CONF_VERIFY_SSL: True,
        CONF_USERNAME: TEST_USERNAME,
        # The password is never shown
        CONF_PASSWORD: None,
    }

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "192.168.1.200",
            CONF_PORT: 443,
            CONF_SSL: True,
            CONF_VERIFY_SSL: False,
            CONF_USERNAME: TEST_USERNAME,
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data == {
        CONF_HOST: "192.168.1.200",
        CONF_PORT: 443,
        CONF_SSL: True,
        CONF_VERIFY_SSL: False,
        CONF_USERNAME: TEST_USERNAME,
        # Left empty, the password is kept
        CONF_PASSWORD: TEST_PASSWORD,
        # Recorded by the setup: the camera's own ID.
        CONF_RANDOM_ID: False,
    }
    # The device was reached the new way, with the stored credentials, and the
    # entry was loaded again with the new settings.
    mock_hikcamera.assert_called_with(
        "https://192.168.1.200", 443, TEST_USERNAME, TEST_PASSWORD, False
    )
    assert mock_config_entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({CONF_PORT: 8080}, id="port"),
        pytest.param({CONF_SSL: True}, id="ssl"),
        pytest.param({CONF_VERIFY_SSL: False}, id="verify_ssl"),
    ],
)
@pytest.mark.usefixtures("mock_hikcamera")
async def test_reconfigure_whose_reload_fails_to_unload_asks_for_a_restart(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    changes: dict[str, object],
) -> None:
    """Test settings saved by the flow, then held back by its reload, ask a restart.

    The flow already said it worked: the repair issue says what is left to do.
    """
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reconfigure_flow(hass)

    with patch.object(
        hass.config_entries,
        "async_unload_platforms_or_raise",
        side_effect=HomeAssistantError("stuck"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_HOST: TEST_HOST,
                CONF_PORT: TEST_PORT,
                CONF_SSL: False,
                CONF_VERIFY_SSL: True,
                CONF_USERNAME: TEST_USERNAME,
                **changes,
            },
        )
        await hass.async_block_till_done()

    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.state is ConfigEntryState.FAILED_UNLOAD
    assert issue_registry.async_get_issue(
        DOMAIN, f"restart_required_{mock_config_entry.entry_id}"
    )


@pytest.mark.usefixtures("mock_hikcamera")
async def test_reconfigure_stops_the_old_preloaded_stream(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the old camera's preloaded stream does not keep the old settings.

    Its worker would keep connecting to the old host with the old credentials.
    """
    await setup_integration(hass, mock_config_entry)
    entity = hass.data[CAMERA_DATA_COMPONENT].get_entity("camera.front_camera")
    assert entity is not None
    workers: list[Any] = []

    def _run_worker(_stream: Stream, control: Any) -> None:
        workers.append(control)
        control.interrupt.wait(timeout=10)

    stream = Stream(
        hass,
        f"rtsp://{TEST_USERNAME}:{TEST_PASSWORD}@{TEST_HOST}:554/Streaming/Channels/1",
        {},
        MagicMock(),
        DynamicStreamSettings(preload_stream=True),
    )
    entity.stream = stream
    with patch.object(Stream, "_run_worker", _run_worker):
        try:
            await stream.start()
            result = await mock_config_entry.start_reconfigure_flow(hass)
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"],
                {
                    CONF_HOST: "192.168.1.200",
                    CONF_PORT: TEST_PORT,
                    CONF_SSL: False,
                    CONF_VERIFY_SSL: True,
                    CONF_USERNAME: TEST_USERNAME,
                    CONF_PASSWORD: "new password",
                },
            )
            await hass.async_block_till_done()
            running = [control for control in workers if not control.is_stopped]
        finally:
            for control in workers:
                control.stop()

    assert result["reason"] == "reconfigure_successful"
    assert len(workers) == 1
    assert not running


async def test_reconfigure_flow_changes_the_credentials(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the username and the password can be changed, and are checked."""
    await setup_integration(hass, mock_config_entry)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_USERNAME: "viewer",
            CONF_PASSWORD: "new-secret",
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_USERNAME] == "viewer"
    assert mock_config_entry.data[CONF_PASSWORD] == "new-secret"
    mock_hikcamera.assert_called_with(
        f"http://{TEST_HOST}", TEST_PORT, "viewer", "new-secret", True
    )


@pytest.mark.usefixtures("mock_hikcamera")
async def test_the_password_is_masked_in_every_form(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the setup, reauthentication and reconfigure forms hide the password."""
    await setup_integration(hass, mock_config_entry)
    forms = [
        await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        ),
        await mock_config_entry.start_reauth_flow(hass),
        await mock_config_entry.start_reconfigure_flow(hass),
    ]

    for form in forms:
        [selector] = [
            value
            for key, value in form["data_schema"].schema.items()
            if str(key) == CONF_PASSWORD
        ]
        assert isinstance(selector, TextSelector)
        assert selector.config["type"] == TextSelectorType.PASSWORD


async def test_reconfigure_a_new_username_needs_its_password(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a new username with no password is not checked with the stored one.

    The stored password is the other user's: the form asks for the new one.
    """
    await setup_integration(hass, mock_config_entry)
    mock_hikcamera.reset_mock()
    form = {
        CONF_HOST: TEST_HOST,
        CONF_PORT: TEST_PORT,
        CONF_SSL: False,
        CONF_VERIFY_SSL: True,
        CONF_USERNAME: "viewer",
    }

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], form)

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_PASSWORD: "password_required"}
    mock_hikcamera.assert_not_called()

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**form, CONF_PASSWORD: "viewer-secret"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_USERNAME] == "viewer"
    assert mock_config_entry.data[CONF_PASSWORD] == "viewer-secret"


async def test_reconfigure_an_entry_that_cannot_reach_its_device(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a device that moved to another address is reached again.

    The entry retries its setup at the old address; saving the new one sets it up.
    """
    mock_hikcamera.side_effect = requests.exceptions.ConnectionError("unreachable")
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    mock_hikcamera.side_effect = None
    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "192.168.1.200",
            CONF_PORT: TEST_PORT,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_USERNAME: TEST_USERNAME,
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_HOST] == "192.168.1.200"
    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_hikcamera.assert_called_with(
        "http://192.168.1.200", TEST_PORT, TEST_USERNAME, TEST_PASSWORD, True
    )


@pytest.mark.parametrize("port", [0, 65536])
@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_port_out_of_range_is_refused(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    port: int,
) -> None:
    """Test the setup and reconfigure forms refuse a port no device can have."""
    form = {
        CONF_HOST: TEST_HOST,
        CONF_PORT: port,
        CONF_SSL: False,
        CONF_VERIFY_SSL: True,
        CONF_USERNAME: TEST_USERNAME,
        CONF_PASSWORD: TEST_PASSWORD,
    }
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with pytest.raises(InvalidData):
        await hass.config_entries.flow.async_configure(result["flow_id"], form)

    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    with pytest.raises(InvalidData):
        await hass.config_entries.flow.async_configure(result["flow_id"], form)


@pytest.mark.parametrize("ssl", [True, False], ids=["https", "http"])
@pytest.mark.usefixtures("mock_hikcamera")
async def test_reconfigure_flow_of_an_entry_from_before_verify_ssl(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    ssl: bool,
) -> None:
    """Test an entry without the option is shown with verification on.

    It verified the certificate whenever it used SSL: that is how it connects with
    SSL, it changes nothing without, and turning SSL on here keeps the certificate
    verified.
    """
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **{
                key: value
                for key, value in mock_config_entry.data.items()
                if key != CONF_VERIFY_SSL
            },
            CONF_SSL: ssl,
        },
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    result = await mock_config_entry.start_reconfigure_flow(hass)

    assert {
        str(key): (key.description or {}).get("suggested_value")
        for key in result["data_schema"].schema
    }[CONF_VERIFY_SSL] is True

    # SSL turned on, or kept, with the option as it was shown.
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "192.168.1.200",
            CONF_PORT: TEST_PORT,
            CONF_SSL: True,
            CONF_VERIFY_SSL: True,
            CONF_USERNAME: TEST_USERNAME,
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert mock_config_entry.data[CONF_SSL] is True
    assert mock_config_entry.data[CONF_VERIFY_SSL] is True


@pytest.mark.parametrize(
    ("get_id", "auth_failed", "side_effect", "error"),
    [
        (None, True, None, "invalid_auth"),
        (None, False, None, "cannot_connect"),
        (TEST_DEVICE_ID, False, requests.exceptions.ConnectionError, "cannot_connect"),
        (TEST_DEVICE_ID, False, RuntimeError, "unknown"),
    ],
)
async def test_reconfigure_flow_errors(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    get_id: str | None,
    auth_failed: bool,
    side_effect: type[Exception] | None,
    error: str,
) -> None:
    """Test reconfiguring reports why the device could not be reached."""
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    user_input = {
        CONF_HOST: "192.168.1.200",
        CONF_PORT: TEST_PORT,
        CONF_SSL: False,
        CONF_VERIFY_SSL: True,
        CONF_USERNAME: TEST_USERNAME,
    }

    mock_hikcamera.return_value.get_id = get_id
    mock_hikcamera.return_value.auth_failed = auth_failed
    mock_hikcamera.side_effect = side_effect
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": error}
    assert mock_config_entry.data[CONF_HOST] == TEST_HOST
    # The form keeps what was typed.
    suggested = {
        str(key): (key.description or {}).get("suggested_value")
        for key in result["data_schema"].schema
    }
    assert suggested[CONF_HOST] == "192.168.1.200"

    # Recover from the error
    mock_hikcamera.return_value.get_id = TEST_DEVICE_ID
    mock_hikcamera.return_value.auth_failed = False
    mock_hikcamera.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_HOST] == "192.168.1.200"


async def test_reconfigure_flow_different_device(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the entry cannot be moved to another device."""
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reconfigure_flow(hass)

    mock_hikcamera.return_value.get_id = "another-device"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "192.168.1.200",
            CONF_PORT: TEST_PORT,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_USERNAME: TEST_USERNAME,
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "different_device"
    assert mock_config_entry.data[CONF_HOST] == TEST_HOST


async def test_reconfigure_after_a_failed_unload_needs_a_restart(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the new settings are saved, and a restart asked for.

    Home Assistant does not reload an entry whose unload failed, so the flow must
    not say it was reloaded.
    """
    await setup_integration(hass, mock_config_entry)
    with patch.object(
        hass.config_entries,
        "async_unload_platforms_or_raise",
        side_effect=HomeAssistantError("boom"),
    ):
        await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.FAILED_UNLOAD

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "192.168.1.200",
            CONF_PORT: TEST_PORT,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_USERNAME: TEST_USERNAME,
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_restart_required"
    assert mock_config_entry.data[CONF_HOST] == "192.168.1.200"
    assert mock_config_entry.data[CONF_PASSWORD] == TEST_PASSWORD
    assert mock_config_entry.state is ConfigEntryState.FAILED_UNLOAD
    # The message can be dismissed: a repair issue asks for the restart. Nothing
    # connects with the old settings meanwhile.
    assert issue_registry.async_get_issue(
        DOMAIN, f"restart_required_{mock_config_entry.entry_id}"
    )
    assert mock_config_entry.runtime_data.login_rejected
    mock_hikcamera.return_value.disconnect.assert_called()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_unchanged_settings_saved_after_a_rejection_ask_for_nothing_more(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the settings a reconfiguration checked end the rejection noted before.

    The device rejected them for a while, and now accepts them: closing the form
    would ask for the credentials just checked.
    """
    await setup_integration(hass, mock_config_entry)
    with patch.object(
        hass.config_entries,
        "async_unload_platforms_or_raise",
        side_effect=HomeAssistantError("boom"),
    ):
        await hass.config_entries.async_unload(mock_config_entry.entry_id)
    async_note_rejected(
        hass, mock_config_entry, mock_config_entry.runtime_data.connection
    )

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_USERNAME: TEST_USERNAME,
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_restart_required"
    assert not list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


@pytest.mark.usefixtures("mock_hikcamera")
async def test_reconfigure_after_a_failed_unload_ends_the_reauth_prompt(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test settings saved after a failed unload end the prompt for credentials.

    A reload would end it, and its repair issue, but the entry is not reloaded.
    """
    await setup_integration(hass, mock_config_entry)
    with patch.object(
        hass.config_entries,
        "async_unload_platforms_or_raise",
        side_effect=HomeAssistantError("boom"),
    ):
        await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.FAILED_UNLOAD
    mock_config_entry.async_start_reauth(hass)
    await hass.async_block_till_done()
    reauth_issue = f"config_entry_reauth_{DOMAIN}_{mock_config_entry.entry_id}"
    assert list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))
    assert issue_registry.async_get_issue(HOMEASSISTANT_DOMAIN, reauth_issue)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "192.168.1.200",
            CONF_PORT: TEST_PORT,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_USERNAME: TEST_USERNAME,
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_restart_required"
    assert not list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))
    assert not issue_registry.async_get_issue(HOMEASSISTANT_DOMAIN, reauth_issue)
    assert issue_registry.async_get_issue(
        DOMAIN, f"restart_required_{mock_config_entry.entry_id}"
    )


STABLE_ID = uuid.uuid5(uuid.NAMESPACE_OID, "DS-2CD2143G0-I20200101AAWR123456789")


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        pytest.param(STABLE_ID, "reconfigure_successful", id="same_device"),
        pytest.param(
            uuid.uuid5(uuid.NAMESPACE_OID, "another"),
            "different_device",
            id="another_device",
        ),
        # Neither a serial number nor a MAC address: not the device it was.
        pytest.param(uuid.uuid4(), "different_device", id="random_id"),
    ],
)
async def test_an_entry_with_a_made_up_id_is_checked_against_its_stable_id(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    answer: uuid.UUID,
    reason: str,
) -> None:
    """Test an entry that keeps a made-up ID is checked against its stable ID.

    A setup with pyHik 0.5.1 recorded the ID it derives: another camera at the new
    address would take over the entry's entities and automations.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Front Camera",
        unique_id=str(uuid.uuid4()),
        data={
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_RANDOM_ID: True,
        },
    )
    mock_hikcamera.return_value.get_id = STABLE_ID
    await setup_integration(hass, entry)
    assert entry.data[CONF_STABLE_ID] == str(STABLE_ID)
    mock_hikcamera.return_value.get_id = answer

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "192.168.1.200",
            CONF_PORT: TEST_PORT,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_USERNAME: TEST_USERNAME,
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert entry.data[CONF_STABLE_ID] == str(STABLE_ID)


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        pytest.param("DS-OWN", "reconfigure_successful", id="same_device"),
        pytest.param("DS-OTHER", "different_device", id="another_device"),
    ],
)
async def test_a_confirmed_entry_is_checked_against_the_id_it_loaded_with(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    answer: str,
    reason: str,
) -> None:
    """Test a confirmed entry is checked against the stable ID a setup recorded.

    Also one the device gave as its own: the same device is not refused.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Front Camera",
        unique_id=str(uuid.uuid4()),
        data={
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_RANDOM_ID: True,
            CONF_CONFIRMED_ID: True,
        },
    )
    mock_hikcamera.return_value.get_id = "DS-OWN"
    await setup_integration(hass, entry)
    assert entry.data[CONF_STABLE_ID] == "DS-OWN"
    mock_hikcamera.return_value.get_id = answer

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "192.168.1.200",
            CONF_PORT: TEST_PORT,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_USERNAME: TEST_USERNAME,
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


@pytest.mark.parametrize(
    "unique_id",
    [None, str(uuid.uuid4())],
    ids=["without_an_id", "made_up_without_a_stable_id"],
)
@pytest.mark.parametrize(
    "owner_data",
    [
        {},
        {CONF_STABLE_ID: "another-device"},
        {CONF_RANDOM_ID: True, CONF_CONFIRMED_ID: "another-device"},
        {CONF_RANDOM_ID: True, CONF_OWN_IDS: ["another-device"]},
    ],
    ids=["its_id", "its_stable_id", "its_confirmed_id", "its_own_id"],
)
@pytest.mark.parametrize(
    ("source", "user_input"),
    [
        ("reauth", REAUTH_INPUT),
        (
            "reconfigure",
            {
                CONF_HOST: "192.168.1.200",
                CONF_PORT: TEST_PORT,
                CONF_SSL: False,
                CONF_VERIFY_SSL: True,
                CONF_USERNAME: TEST_USERNAME,
            },
        ),
    ],
    ids=["reauth", "reconfigure"],
)
async def test_a_device_another_entry_has_is_refused(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    unique_id: str | None,
    owner_data: dict[str, Any],
    source: str,
    user_input: dict[str, Any],
) -> None:
    """Test an entry that cannot check its device does not take another entry's.

    Without an ID, or with a made-up one and no stable ID yet, nothing tells it
    the device is another: the other entry's ID, the stable ID it recorded, until
    then the derived one the user confirmed, or the device's own ID it registered
    its entities under, does.
    """
    owner = MockConfigEntry(
        domain=DOMAIN,
        title="Other Camera",
        unique_id=str(uuid.uuid4()) if owner_data else "another-device",
        data={**mock_config_entry.data, CONF_HOST: "192.0.2.9", **owner_data},
    )
    owner.add_to_hass(hass)
    for own_id in owner_data.get(CONF_OWN_IDS, []):
        entity_registry.async_get_or_create(
            Platform.BINARY_SENSOR, DOMAIN, f"{own_id}_Motion_1", config_entry=owner
        )
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=unique_id,
        data={**mock_config_entry.data, CONF_RANDOM_ID: unique_id is not None},
    )
    data = dict(mock_config_entry.data)
    mock_hikcamera.return_value.get_id = "another-device"

    result = await getattr(mock_config_entry, f"start_{source}_flow")(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data == data
    assert mock_config_entry.unique_id == unique_id


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        pytest.param(STABLE_ID, "reauth_successful", id="same_device"),
        pytest.param(
            uuid.uuid5(uuid.NAMESPACE_OID, "another"), "wrong_device", id="another"
        ),
    ],
)
async def test_reauth_of_an_entry_with_a_made_up_id_checks_its_stable_id(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    answer: uuid.UUID,
    reason: str,
) -> None:
    """Test new credentials for another camera at the address are refused."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Front Camera",
        unique_id=str(uuid.uuid4()),
        data={
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_RANDOM_ID: True,
            CONF_STABLE_ID: str(STABLE_ID),
        },
    )
    entry.add_to_hass(hass)
    mock_hikcamera.return_value.get_id = answer

    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new password"},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


@pytest.mark.usefixtures("mock_setup_entry")
async def test_a_device_another_entry_confirmed_is_not_added_again(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a device whose derived ID the user confirmed for an entry is refused.

    No setup recorded it as its stable ID yet.
    """
    MockConfigEntry(
        domain=DOMAIN,
        title="Front Camera",
        unique_id=str(uuid.uuid4()),
        data={
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_RANDOM_ID: True,
            CONF_CONFIRMED_ID: str(_SAME_DERIVED_ID),
        },
    ).add_to_hass(hass)
    mock_hikcamera.return_value.get_id = _SAME_DERIVED_ID

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "192.168.1.200",
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_a_device_whose_entry_kept_a_uuid_object_is_not_added_again(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
) -> None:
    """Test an entry whose ID is pyHik's UUID object is found by the same ID as text."""
    MockConfigEntry(
        domain=DOMAIN,
        title="Front Camera",
        unique_id=_SAME_DERIVED_ID,
        data={
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
        },
    ).add_to_hass(hass)
    mock_hikcamera.return_value.get_id = _SAME_DERIVED_ID

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "192.168.1.200",
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("answer", "result_type"),
    [
        pytest.param(STABLE_ID, FlowResultType.ABORT, id="same_device"),
        pytest.param(
            uuid.uuid5(uuid.NAMESPACE_OID, "another"),
            FlowResultType.CREATE_ENTRY,
            id="another",
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_a_device_whose_entry_keeps_a_made_up_id_is_not_added_again(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    answer: uuid.UUID,
    result_type: FlowResultType,
) -> None:
    """Test the device of an entry with a made-up ID is known by its stable ID."""
    MockConfigEntry(
        domain=DOMAIN,
        title="Front Camera",
        unique_id=str(uuid.uuid4()),
        data={
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_RANDOM_ID: True,
            CONF_STABLE_ID: str(STABLE_ID),
        },
    ).add_to_hass(hass)
    mock_hikcamera.return_value.get_id = answer

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "192.168.1.200",
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
        },
    )

    assert result["type"] is result_type
    if result_type is FlowResultType.ABORT:
        assert result["reason"] == "already_configured"


async def test_reconfigure_an_entry_with_a_made_up_id(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a device whose ID pyHik makes up can be moved to a new address.

    It gets a new made-up ID each time, so it cannot be checked against the entry.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Front Camera",
        unique_id=str(uuid.uuid4()),
        data={
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_RANDOM_ID: True,
        },
    )
    mock_hikcamera.return_value.get_id = uuid.uuid4()
    await setup_integration(hass, entry)
    mock_hikcamera.return_value.get_id = uuid.uuid4()

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "192.168.1.200",
            CONF_PORT: TEST_PORT,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_USERNAME: TEST_USERNAME,
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_HOST] == "192.168.1.200"


async def test_a_reconfiguration_of_an_entry_removed_meanwhile_ends(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test settings checked for an entry removed meanwhile are not saved."""
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    connect = mock_hikcamera.side_effect

    def _connect(*args: object) -> MagicMock:
        # As the user removes the device while it is checked. A mocked job runs
        # in the event loop.
        hass.async_create_task(
            hass.config_entries.async_remove(mock_config_entry.entry_id)
        )
        return mock_hikcamera.return_value if connect is None else connect(*args)

    mock_hikcamera.side_effect = _connect
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "192.168.1.200",
            CONF_PORT: TEST_PORT,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_USERNAME: TEST_USERNAME,
        },
    )

    assert hass.config_entries.async_get_entry(mock_config_entry.entry_id) is None
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_removed"


@pytest.mark.parametrize(
    ("source", "user_input", "reason"),
    [
        (
            SOURCE_RECONFIGURE,
            {
                CONF_HOST: "192.168.1.200",
                CONF_PORT: TEST_PORT,
                CONF_SSL: False,
                CONF_VERIFY_SSL: True,
                CONF_USERNAME: TEST_USERNAME,
            },
            "different_device",
        ),
        (
            SOURCE_REAUTH,
            {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
            "wrong_device",
        ),
    ],
)
async def test_a_stable_id_recorded_meanwhile_checks_the_device_again(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    source: str,
    user_input: dict[str, Any],
    reason: str,
) -> None:
    """Test a device checked before a setup recorded the entry's stable ID.

    An entry with a made-up ID and no stable ID takes any device. A setup that
    records the stable ID of the entry's device while the settings wait to be
    saved makes another device a wrong one: saved, its reload would refuse it.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Front Camera",
        unique_id=str(uuid.uuid4()),
        data={
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_RANDOM_ID: True,
        },
    )
    entry.add_to_hass(hass)
    mock_hikcamera.return_value.get_id = "DS-OTHER0000000000000"
    result = await {
        SOURCE_RECONFIGURE: entry.start_reconfigure_flow,
        SOURCE_REAUTH: entry.start_reauth_flow,
    }[source](hass)

    # A setup under way, which records the stable ID of the entry's own device.
    async with entry.setup_lock:
        configure = hass.async_create_task(
            hass.config_entries.flow.async_configure(result["flow_id"], user_input)
        )
        for _ in range(50):
            await asyncio.sleep(0.01)
            if configure.done():
                break
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_STABLE_ID: str(STABLE_ID)}
        )
    result = await configure

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert entry.data[CONF_HOST] == TEST_HOST
    assert entry.data[CONF_PASSWORD] == TEST_PASSWORD


def _legacy_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Add an entry whose ID looks made up, with nothing to show where it came from."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=TEST_DEVICE_NAME,
        data={
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
        },
        unique_id=str(uuid.uuid4()),
    )
    entry.add_to_hass(hass)
    return entry


RECONFIGURED = {
    CONF_HOST: "192.168.1.200",
    CONF_PORT: TEST_PORT,
    CONF_SSL: False,
    CONF_VERIFY_SSL: True,
    CONF_USERNAME: TEST_USERNAME,
    CONF_PASSWORD: "new-password",
}


@pytest.mark.parametrize(
    ("returned_id", "confirmed"),
    [(_MADE_UP, True), (_CONFIRMED, str(_CONFIRMED))],
    ids=["random", "derived"],
)
async def test_a_reconfiguration_of_an_unknown_made_up_id_asks_for_the_device(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    issue_registry: ir.IssueRegistry,
    returned_id: uuid.UUID,
    confirmed: str | bool,
) -> None:
    """Test a device that gives a made-up ID is confirmed before it is saved.

    Saved as it is, the setup would ask instead, with the entry unavailable after
    the reconfiguration said it worked. A derived ID is recorded with the
    confirmation, to be checked again.
    """
    entry = _legacy_entry(hass)
    mock_hikcamera.return_value.get_id = returned_id
    result = await entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], RECONFIGURED
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_confirm_device"
    assert result["description_placeholders"] == {"name": entry.title}
    assert entry.data[CONF_HOST] == TEST_HOST

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_HOST] == "192.168.1.200"
    assert entry.data[CONF_RANDOM_ID] is True
    assert entry.data[CONF_CONFIRMED_ID] == confirmed
    assert entry.state is ConfigEntryState.LOADED
    assert not [
        issue for issue in issue_registry.issues.values() if issue.domain == DOMAIN
    ]


@pytest.mark.parametrize(
    ("random_id", "reason", "host"),
    [
        # Its own: the device, which gives a made-up one, is another.
        (False, "different_device", TEST_HOST),
        # Made up: checked again, it needs no confirmation.
        (True, "reconfigure_successful", "192.168.1.200"),
    ],
)
async def test_a_reconfiguration_confirmed_after_a_setup_settled_it_checks_again(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    random_id: bool,
    reason: str,
    host: str,
) -> None:
    """Test a device confirmed after a setup found where the entry's ID came from.

    It is checked again with what the setup found, as the reauthentication does.
    """
    entry = _legacy_entry(hass)
    mock_hikcamera.return_value.get_id = uuid.uuid4()
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], RECONFIGURED
    )
    assert result["step_id"] == "reconfigure_confirm_device"
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_RANDOM_ID: random_id}
    )

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert entry.data[CONF_HOST] == host
    assert entry.data[CONF_RANDOM_ID] is random_id


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_reconfiguration_of_an_entry_removed_before_it_is_sent_ends(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the form of an entry removed while it was open saves nothing."""
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    await hass.config_entries.async_remove(mock_config_entry.entry_id)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], RECONFIGURED
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_removed"


async def test_a_reconfiguration_to_confirm_for_an_entry_removed_meanwhile_ends(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a confirmation for an entry removed while it was asked saves nothing.

    Removing an entry only ends its reauthentication flows.
    """
    entry = _legacy_entry(hass)
    mock_hikcamera.return_value.get_id = uuid.uuid4()
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], RECONFIGURED
    )
    assert result["step_id"] == "reconfigure_confirm_device"
    await hass.config_entries.async_remove(entry.entry_id)

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_removed"


async def test_a_reconfiguration_of_an_older_entry_with_earlier_copies_saves_it(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test copies under earlier made-up IDs settle the reconfiguration too.

    They show the entry's ID was made up, as the setup records it: nothing to ask.
    """
    entry = _legacy_entry(hass)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, str(uuid.uuid4()))}
    )
    mock_hikcamera.return_value.get_id = uuid.uuid4()
    result = await entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], RECONFIGURED
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_RANDOM_ID] is True
    assert entry.data[CONF_HOST] == "192.168.1.200"


@pytest.mark.parametrize("source", [SOURCE_REAUTH, SOURCE_RECONFIGURE])
async def test_a_confirmed_device_another_entry_took_meanwhile_is_refused(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    source: str,
) -> None:
    """Test the device is checked against the other entries once confirmed.

    Both entries would connect to the same device.
    """
    entry = _legacy_entry(hass)
    device_id = uuid.uuid4()
    mock_hikcamera.return_value.get_id = device_id
    if source == SOURCE_REAUTH:
        result = await entry.start_reauth_flow(hass)
        user_input = {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"}
    else:
        result = await entry.start_reconfigure_flow(hass)
        user_input = RECONFIGURED
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["step_id"] == f"{source}_confirm_device"
    MockConfigEntry(domain=DOMAIN, unique_id=str(device_id)).add_to_hass(hass)

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_PASSWORD] == TEST_PASSWORD


async def test_a_confirmation_a_setup_settled_meanwhile_checks_the_device_again(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a device confirmed after a setup found the entry's ID is its own.

    Saved as confirmed, the entry would record its ID as made up, and the next
    reauthentication would take any device. It is checked as a device ID instead.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=TEST_DEVICE_NAME,
        data={
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
        },
        unique_id=str(uuid.uuid4()),
    )
    entry.add_to_hass(hass)
    mock_hikcamera.return_value.get_id = uuid.uuid4()
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
    )
    assert result["step_id"] == "reauth_confirm_device"
    # A setup finds the device gives the entry's ID as its own.
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_RANDOM_ID: False}
    )

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_device"
    assert entry.data[CONF_RANDOM_ID] is False
    assert entry.data[CONF_PASSWORD] == TEST_PASSWORD


async def test_a_reauthentication_a_setup_settled_meanwhile_checks_the_device_again(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
) -> None:
    """Test new credentials wait for a setup that found the entry's ID its own.

    Checked before, against an ID confirmed as made up: they are checked again,
    as a device ID now, and not saved for another device.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=TEST_DEVICE_NAME,
        data={
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
            CONF_RANDOM_ID: True,
            CONF_CONFIRMED_ID: True,
        },
        unique_id=str(uuid.uuid4()),
    )
    entry.add_to_hass(hass)
    camera = mock_hikcamera.return_value
    camera.get_id = uuid.uuid4()
    result = await entry.start_reauth_flow(hass)
    connected = threading.Event()

    def _connect(*args: object) -> MagicMock:
        connected.set()
        return camera

    mock_hikcamera.side_effect = _connect
    async with entry.setup_lock:
        saving = hass.async_create_task(
            hass.config_entries.flow.async_configure(
                result["flow_id"],
                {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
            )
        )
        assert await hass.async_add_executor_job(connected.wait, 5)
        # Checked, then waiting for the lock.
        for _ in range(20):
            await asyncio.sleep(0)
        assert not saving.done()
        # A setup finds the device gives the entry's ID as its own.
        data = {
            key: value for key, value in entry.data.items() if key != CONF_CONFIRMED_ID
        }
        hass.config_entries.async_update_entry(
            entry, data={**data, CONF_RANDOM_ID: False}
        )
    result = await saving

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_device"
    assert entry.data[CONF_PASSWORD] == TEST_PASSWORD


async def test_a_reauthentication_that_aborts_records_no_stable_id(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
) -> None:
    """Test the derived ID of a device the flow refuses is not recorded.

    Recorded, the entry's own camera would then have to be confirmed as another.
    """
    other_id = uuid.uuid5(uuid.NAMESPACE_URL, "serialNumber:other")
    MockConfigEntry(
        domain=DOMAIN,
        title="Other",
        data={
            CONF_HOST: "192.0.2.9",
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
        },
        unique_id=str(other_id),
    ).add_to_hass(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=TEST_DEVICE_NAME,
        data={
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
            CONF_RANDOM_ID: True,
        },
        unique_id=str(uuid.uuid4()),
    )
    entry.add_to_hass(hass)
    mock_hikcamera.return_value.get_id = other_id
    result = await entry.start_reauth_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert CONF_STABLE_ID not in entry.data


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("unique_id", "data"),
    [
        (DERIVED, {}),
        (str(uuid.uuid4()), {CONF_RANDOM_ID: True, CONF_STABLE_ID: str(DERIVED)}),
        (str(uuid.uuid4()), {CONF_RANDOM_ID: True, CONF_CONFIRMED_ID: str(DERIVED)}),
    ],
    ids=["uuid_object", "learned", "confirmed"],
)
async def test_a_device_whose_entry_kept_the_uuid_object_is_already_configured(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    unique_id: uuid.UUID | str,
    data: dict[str, object],
) -> None:
    """Test an entry that knows the device by another form of its ID is found.

    One from before the user flow stored its ID as text kept pyHik's UUID object;
    one that keeps a made-up ID knows the device by its derived ID: a second entry
    for the camera would be made.
    """
    derived = DERIVED
    MockConfigEntry(domain=DOMAIN, data=data, unique_id=unique_id).add_to_hass(hass)
    mock_hikcamera.return_value.get_id = derived
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_a_reauthentication_a_setup_learned_an_id_for_meanwhile_refuses(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
) -> None:
    """Test new credentials wait for a setup that learned another derived ID.

    The device that answered the flow gives another one: not the entry's, the
    credentials are not saved for it.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=TEST_DEVICE_NAME,
        data={
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
            CONF_RANDOM_ID: True,
        },
        unique_id=str(uuid.uuid4()),
    )
    entry.add_to_hass(hass)
    camera = mock_hikcamera.return_value
    camera.get_id = uuid.uuid5(uuid.NAMESPACE_URL, "serialNumber:answered")
    result = await entry.start_reauth_flow(hass)
    connected = threading.Event()

    def _connect(*args: object) -> MagicMock:
        connected.set()
        return camera

    mock_hikcamera.side_effect = _connect
    async with entry.setup_lock:
        saving = hass.async_create_task(
            hass.config_entries.flow.async_configure(
                result["flow_id"],
                {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
            )
        )
        assert await hass.async_add_executor_job(connected.wait, 5)
        for _ in range(20):
            await asyncio.sleep(0)
        assert not saving.done()
        # A setup learns the derived ID of the device it reached.
        hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                CONF_STABLE_ID: str(
                    uuid.uuid5(uuid.NAMESPACE_URL, "serialNumber:learned")
                ),
            },
        )
    result = await saving

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_device"
    assert entry.data[CONF_PASSWORD] == TEST_PASSWORD


@pytest.mark.parametrize(
    ("own_ids", "registered", "result_type"),
    [
        pytest.param(
            [str(DERIVED)], [str(DERIVED)], FlowResultType.ABORT, id="still_registered"
        ),
        pytest.param([str(DERIVED)], [], FlowResultType.CREATE_ENTRY, id="history"),
        # Under a longer complete ID that starts with it: another device's.
        pytest.param(
            [str(DERIVED), f"{DERIVED}_extra"],
            [f"{DERIVED}_extra"],
            FlowResultType.CREATE_ENTRY,
            id="longer_one_registered",
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_a_device_another_entry_has_under_its_own_id_is_already_configured(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    entity_registry: er.EntityRegistry,
    own_ids: list[str],
    registered: list[str],
    result_type: FlowResultType,
) -> None:
    """Test an ID another entry recorded as a device's own counts while it has it.

    Its entities or devices are under it: a second entry would take them. Once
    they went, as when the entry's own camera came back, it is history: the device
    can be added at its new address.
    """
    other = MockConfigEntry(
        domain=DOMAIN,
        unique_id=str(uuid.uuid4()),
        data={CONF_RANDOM_ID: True, CONF_OWN_IDS: own_ids},
    )
    other.add_to_hass(hass)
    for own_id in registered:
        entity_registry.async_get_or_create(
            Platform.BINARY_SENSOR, DOMAIN, f"{own_id}_Motion_1", config_entry=other
        )
    mock_hikcamera.return_value.get_id = DERIVED
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
        },
    )

    assert result["type"] is result_type


async def _async_set_up_a_legacy_entry_on(
    hass: HomeAssistant, mock_hikcamera: MagicMock, entry: MockConfigEntry
) -> None:
    """Set up an entry from before entries stored an ID, with a derived ID."""
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, unique_id=None)
    mock_hikcamera.return_value.get_id = DERIVED
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


async def test_a_device_a_legacy_entry_loaded_is_not_added_again(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the device an entry without an ID loads with is already configured.

    The entry records none of the IDs it loads with: its setup holds the one the
    device gives, and its devices were registered with it.
    """
    await _async_set_up_a_legacy_entry_on(hass, mock_hikcamera, mock_config_entry)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "192.168.1.200",
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_an_entry_is_not_reconfigured_to_a_device_a_legacy_entry_loaded(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a reconfiguration to the device of an entry without an ID is refused.

    Its reload would stop, as the device is the other entry's.
    """
    await _async_set_up_a_legacy_entry_on(hass, mock_hikcamera, mock_config_entry)
    other = MockConfigEntry(
        domain=DOMAIN,
        title="Other",
        unique_id=None,
        data={**mock_config_entry.data, CONF_HOST: "192.168.1.201"},
    )
    other.add_to_hass(hass)

    result = await other.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert other.data[CONF_HOST] == "192.168.1.201"
