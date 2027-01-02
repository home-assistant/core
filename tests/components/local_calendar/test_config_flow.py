"""Test the Local Calendar config flow."""

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from pathlib import Path
import textwrap
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.local_calendar.const import (
    ATTR_CREATE_EMPTY,
    ATTR_IMPORT_ICS_FILE,
    CONF_CALENDAR_NAME,
    CONF_ICS_FILE,
    CONF_IMPORT,
    CONF_STORAGE_KEY,
    DOMAIN,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType


@pytest.fixture
def mock_ics_content() -> bytes:
    """Mock ics file content."""
    return textwrap.dedent(
        """\
        BEGIN:VCALENDAR
        VERSION:2.0
        PRODID:-//hacksw/handcal//NONSGML v1.0//EN
        END:VCALENDAR
        """
    ).encode()


@pytest.fixture
def mock_process_uploaded_file(
    tmp_path: Path, mock_ics_content: bytes
) -> Generator[MagicMock]:
    """Mock upload ics file."""
    file_id_ics = str(uuid4())

    @contextmanager
    def _mock_process_uploaded_file(
        hass: HomeAssistant, uploaded_file_id: str
    ) -> Iterator[Path | None]:
        with open(tmp_path / uploaded_file_id, "wb") as icsfile:
            icsfile.write(mock_ics_content)
        yield tmp_path / uploaded_file_id

    with (
        patch(
            "homeassistant.components.local_calendar.config_flow.process_uploaded_file",
            side_effect=_mock_process_uploaded_file,
        ) as mock_upload,
        patch(
            "shutil.move",
        ),
    ):
        mock_upload.file_id = {
            CONF_ICS_FILE: file_id_ics,
        }
        yield mock_upload


async def test_form(hass: HomeAssistant) -> None:
    """Test we get the form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None

    with patch(
        "homeassistant.components.local_calendar.async_setup_entry",
        return_value=None,
    ) as mock_setup_entry:
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_CALENDAR_NAME: "My Calendar",
            },
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "My Calendar"
    assert result2["data"] == {
        CONF_CALENDAR_NAME: "My Calendar",
        CONF_IMPORT: ATTR_CREATE_EMPTY,
        CONF_STORAGE_KEY: "my_calendar",
    }
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    "mock_ics_content",
    [
        pytest.param(
            textwrap.dedent(
                """\
                BEGIN:VCALENDAR
                VERSION:2.0
                PRODID:-//hacksw/handcal//NONSGML v1.0//EN
                END:VCALENDAR
                """
            ).encode(),
            id="valid",
        ),
        pytest.param(
            textwrap.dedent(
                """\
                BEGIN:VCALENDAR
                VERSION:2.0
                PRODID:-//hacksw/handcal//NONSGML v1.0//EN
                BEGIN:VEVENT
                SUMMARY:Bastille Day Party
                DTSTART:19970714
                DTEND:19970710
                END:VEVENT
                END:VCALENDAR
                """
            ).encode(),
            id="inverted_dtend",
        ),
        pytest.param(
            textwrap.dedent(
                """\
                BEGIN:VCALENDAR
                VERSION:2.0
                PRODID:-//hacksw/handcal//NONSGML v1.0//EN
                METHOD:PUBLISH
                BEGIN:VEVENT
                SUMMARY:Team Sync
                DTSTART:20261002T100000Z
                DTEND:20261002T110000Z
                ATTENDEE:mailto:user@example.com
                END:VEVENT
                END:VCALENDAR
                """
            ).encode(),
            id="method_publish_attendee",
        ),
    ],
)
async def test_form_import_ics(
    hass: HomeAssistant,
    mock_process_uploaded_file: MagicMock,
) -> None:
    """Test we get the import form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_CALENDAR_NAME: "My Calendar", CONF_IMPORT: ATTR_IMPORT_ICS_FILE},
    )
    assert result2["type"] is FlowResultType.FORM

    with patch(
        "homeassistant.components.local_calendar.async_setup_entry",
        return_value=None,
    ) as mock_setup_entry:
        file_id = mock_process_uploaded_file.file_id
        result3 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_ICS_FILE: file_id[CONF_ICS_FILE]},
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY
    assert len(mock_setup_entry.mock_calls) == 1


async def test_duplicate_name(
    hass: HomeAssistant, setup_integration: None, config_entry: MockConfigEntry
) -> None:
    """Test two calendars cannot be added with the same name."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert not result.get("errors")

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            # Pick a name that has the same slugify value as an existing config entry
            CONF_CALENDAR_NAME: "light schedule",
        },
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "already_configured"


@pytest.mark.parametrize("mock_ics_content", [b"invalid-ics-content"])
async def test_invalid_ics(
    hass: HomeAssistant,
    mock_process_uploaded_file: MagicMock,
    tmp_path: Path,
) -> None:
    """Test invalid ics content raises error."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_CALENDAR_NAME: "My Calendar", CONF_IMPORT: ATTR_IMPORT_ICS_FILE},
    )
    assert result2["type"] is FlowResultType.FORM

    file_id = mock_process_uploaded_file.file_id
    result3 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_ICS_FILE: file_id[CONF_ICS_FILE]},
    )
    assert result3["type"] is FlowResultType.FORM
    assert result3["errors"] == {CONF_ICS_FILE: "invalid_ics_file"}

    valid_ics = tmp_path / "valid.ics"
    await hass.async_add_executor_job(
        valid_ics.write_text,
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//hacksw/handcal//NONSGML v1.0//EN\nEND:VCALENDAR\n",
    )
    mock_process_uploaded_file.side_effect = None
    mock_process_uploaded_file.return_value.__enter__.return_value = valid_ics
    with patch(
        "homeassistant.components.local_calendar.async_setup_entry",
        return_value=None,
    ):
        result4 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_ICS_FILE: file_id[CONF_ICS_FILE]},
        )
        await hass.async_block_till_done()
    assert result4["type"] is FlowResultType.CREATE_ENTRY
