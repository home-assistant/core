"""Test the Hikvision config flow."""

import asyncio
from collections.abc import Callable
import threading
from typing import Any
from unittest.mock import MagicMock, patch
import uuid

import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry
import requests

from homeassistant.components.hikvision.const import (
    CONF_CONFIRMED_ID,
    CONF_DERIVED_ID,
    CONF_OWN_IDS,
    CONF_RANDOM_ID,
    CONF_RECORDER,
    CONF_RECORDER_ID,
    DOMAIN,
)
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er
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

    assert result["reason"] == "credentials_changed"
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
async def test_reauth_credentials_overtaken_while_checked_are_not_saved(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    meanwhile: Callable[[HomeAssistant, MockConfigEntry, str], None],
    password: str,
) -> None:
    """Test credentials checked while the flow ended, or others were saved, wait.

    Saved, they would overwrite newer ones and reload the entry again. Nor is what
    the device showed recorded: it may be another than the newer settings reach.
    """
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reauth_flow(hass)
    flow_id = result["flow_id"]
    camera = mock_hikcamera.return_value

    def _connect(*args: object, **kwargs: object) -> MagicMock:
        # On the loop: the mocked class is made there.
        meanwhile(hass, mock_config_entry, flow_id)
        return camera

    mock_hikcamera.side_effect = _connect

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"}
    )
    await hass.async_block_till_done()

    assert result["reason"] == "credentials_changed"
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
    ],
)
async def test_reauth_of_an_entry_that_kept_a_uuid_object(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    stored_unique_id: uuid.UUID,
    returned_id: uuid.UUID,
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
    ("other", "recorded"),
    [
        pytest.param(
            uuid.uuid5(uuid.NAMESPACE_URL, "serialNumber:sn4"),
            str(uuid.uuid5(uuid.NAMESPACE_URL, "serialNumber:sn4")),
            id="another_derived",
        ),
        # pyHik derives one from any serial number or MAC address: a device that
        # reports neither is another one.
        pytest.param(uuid.uuid4(), True, id="random"),
    ],
)
async def test_reauth_of_a_confirmed_device_with_another_derived_id_asks_again(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    other: uuid.UUID,
    recorded: str | bool,
) -> None:
    """Test a device confirmed with a derived ID that gives another one is asked.

    Another device at its address would: confirmed, the new one is recorded.
    """
    entry = _confirmed_entry(hass)
    mock_hikcamera.return_value.get_id = other
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
    )
    assert result["step_id"] == "reauth_confirm_device"
    assert entry.data[CONF_PASSWORD] == TEST_PASSWORD

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new-password"
    assert entry.data[CONF_CONFIRMED_ID] == recorded


async def test_reauth_confirming_another_device_drops_the_id_a_setup_learned(
    hass: HomeAssistant, mock_hikcamera: MagicMock
) -> None:
    """Test the derived ID a setup learned goes once the user confirms another.

    Kept, it would still match the earlier camera: adding that one again would be
    refused as already configured.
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
            CONF_DERIVED_ID: str(DERIVED),
        },
    )
    entry.add_to_hass(hass)
    other = uuid.uuid5(uuid.NAMESPACE_URL, "serialNumber:sn4")
    mock_hikcamera.return_value.get_id = other
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
    )
    assert result["step_id"] == "reauth_confirm_device"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_CONFIRMED_ID] == str(other)
    assert CONF_DERIVED_ID not in entry.data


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


@pytest.mark.parametrize(
    ("recorded", "answer"),
    [
        pytest.param({}, uuid.uuid4(), id="origin_unknown"),
        pytest.param(
            {CONF_RANDOM_ID: True, CONF_CONFIRMED_ID: str(_DERIVED_ID)},
            _DERIVED_SN3,
            id="another_derived_id",
        ),
    ],
)
async def test_a_confirmation_a_setup_settled_meanwhile_checks_the_device_again(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    recorded: dict[str, Any],
    answer: uuid.UUID,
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
            **recorded,
        },
        unique_id=str(uuid.uuid4()),
    )
    entry.add_to_hass(hass)
    mock_hikcamera.return_value.get_id = answer
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
    )
    assert result["step_id"] == "reauth_confirm_device"
    # A setup finds the device gives the entry's ID as its own.
    data = {key: value for key, value in entry.data.items() if key != CONF_CONFIRMED_ID}
    hass.config_entries.async_update_entry(entry, data={**data, CONF_RANDOM_ID: False})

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


async def test_new_credentials_are_saved_for_an_entry_that_learned_a_derived_id(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a derived ID a setup learned does not make the flow check the device's own.

    Only one the user confirmed does: the entry's random ID cannot be checked
    against an ID the device gives as its own, which a setup accepts too.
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
            CONF_DERIVED_ID: str(uuid.uuid5(uuid.NAMESPACE_URL, "serialNumber:sn1")),
        },
        unique_id=str(uuid.uuid4()),
    )
    entry.add_to_hass(hass)
    mock_hikcamera.return_value.get_id = "DS-OWN-ID-0000"
    result = await entry.start_reauth_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new-password"


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("unique_id", "data"),
    [
        (DERIVED, {}),
        (str(uuid.uuid4()), {CONF_RANDOM_ID: True, CONF_DERIVED_ID: str(DERIVED)}),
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


async def test_a_reauthentication_a_setup_learned_an_id_for_meanwhile_confirms(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
) -> None:
    """Test new credentials wait for a setup that learned another derived ID.

    The device that answered the flow gives another one: it is to be confirmed,
    not saved as the entry's.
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
                CONF_DERIVED_ID: str(
                    uuid.uuid5(uuid.NAMESPACE_URL, "serialNumber:learned")
                ),
            },
        )
    result = await saving

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm_device"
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
