"""Test the DSMR config flow."""

from itertools import chain, repeat
from typing import Any
from unittest.mock import DEFAULT, AsyncMock, MagicMock, patch

from dsmr_parser.exceptions import DecryptionError
from dsmr_parser.obis_references import P1_MESSAGE_TIMESTAMP
from dsmr_parser.objects import CosemObject
import pytest
from pytest_homeassistant.common import MockConfigEntry, get_schema_suggested_value
from serialx.common import UnknownUriScheme

from homeassistant import config_entries
from homeassistant.components.dsmr.config_flow import (
    CannotCommunicate,
    CannotConnect,
    InvalidKey,
)
from homeassistant.components.dsmr.const import DOMAIN
from homeassistant.components.usb import SerialDevice
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

SERIAL_DATA = {"serial_id": "12345678", "serial_id_gas": "123456789"}
SERIAL_DATA_SWEDEN = {"serial_id": None, "serial_id_gas": None}


def com_port() -> SerialDevice:
    """Mock of a serial port."""
    return SerialDevice(
        device="/dev/ttyUSB1234",
        serial_number="1234",
        manufacturer="Virtual serial port",
        description="Some serial port",
    )


async def test_setup_network(
    hass: HomeAssistant,
    dsmr_connection_send_validate_fixture: tuple[MagicMock, MagicMock, MagicMock],
) -> None:
    """Test we can setup a network connection via a socket URL."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    with patch("homeassistant.components.dsmr.async_setup_entry", return_value=None):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "port": "socket://10.10.0.1:1234",
                "dsmr_version": "2.2",
            },
        )
        await hass.async_block_till_done()

    entry_data = {
        "port": "socket://10.10.0.1:1234",
        "dsmr_version": "2.2",
        "protocol": "dsmr_protocol",
    }

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "socket://10.10.0.1:1234"
    assert result["data"] == {**entry_data, **SERIAL_DATA}
    assert result["result"].unique_id == "12345678"


async def test_setup_network_rfxtrx(
    hass: HomeAssistant,
    dsmr_connection_send_validate_fixture: tuple[MagicMock, MagicMock, MagicMock],
    rfxtrx_dsmr_connection_send_validate_fixture: tuple[
        MagicMock, MagicMock, MagicMock
    ],
) -> None:
    """Test we can setup a network connection via a socket URL for rfxtrx."""
    (_connection_factory, _transport, protocol) = dsmr_connection_send_validate_fixture

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    # set-up DSMRProtocol to yield no valid telegram,
    # this will retry with RFXtrxDSMRProtocol
    protocol.telegram = {}

    with patch("homeassistant.components.dsmr.async_setup_entry", return_value=None):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "port": "socket://10.10.0.1:1234",
                "dsmr_version": "2.2",
            },
        )
        await hass.async_block_till_done()

    entry_data = {
        "port": "socket://10.10.0.1:1234",
        "dsmr_version": "2.2",
        "protocol": "rfxtrx_dsmr_protocol",
    }

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "socket://10.10.0.1:1234"
    assert result["data"] == {**entry_data, **SERIAL_DATA}
    assert result["result"].unique_id == "12345678"


@pytest.mark.parametrize("version", ["5S", "ISKRA_IE"])
async def test_setup_silent_port_unencrypted(
    hass: HomeAssistant,
    dsmr_connection_send_validate_fixture: tuple[MagicMock, MagicMock, MagicMock],
    rfxtrx_dsmr_connection_send_validate_fixture: tuple[
        MagicMock, MagicMock, MagicMock
    ],
    version: str,
) -> None:
    """Test an unencrypted meter without a received telegram is rejected."""
    (connection_factory, transport, protocol) = dsmr_connection_send_validate_fixture
    (rfxtrx_connection_factory, _rfxtrx_transport, rfxtrx_protocol) = (
        rfxtrx_dsmr_connection_send_validate_fixture
    )
    protocol.telegram = {}
    rfxtrx_protocol.telegram = {}

    async def return_empty_telegram(
        *_args: Any, **_kwargs: Any
    ) -> tuple[MagicMock, MagicMock]:
        return transport, protocol

    connection_factory.side_effect = return_empty_telegram

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"port": com_port().device, "dsmr_version": version},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_communicate"}
    connection_factory.assert_called_once()
    rfxtrx_connection_factory.assert_called_once()

    # A subsequent valid telegram should allow the same flow to complete.
    protocol.telegram = {
        P1_MESSAGE_TIMESTAMP: CosemObject(
            P1_MESSAGE_TIMESTAMP, [{"value": "12345678", "unit": ""}]
        ),
    }
    rfxtrx_protocol.telegram = protocol.telegram
    connection_factory.reset_mock()
    rfxtrx_connection_factory.reset_mock()
    with patch("homeassistant.components.dsmr.async_setup_entry", return_value=None):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"port": com_port().device, "dsmr_version": version},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["serial_id"] is None
    assert result["data"]["serial_id_gas"] is None


async def test_setup_silent_port_sagemcom_t210_d_r(
    hass: HomeAssistant,
    dsmr_connection_send_validate_fixture: tuple[MagicMock, MagicMock, MagicMock],
    rfxtrx_dsmr_connection_send_validate_fixture: tuple[
        MagicMock, MagicMock, MagicMock
    ],
) -> None:
    """Test a silent encrypted Sagemcom meter is rejected and can recover."""
    (connection_factory, transport, protocol) = dsmr_connection_send_validate_fixture
    (rfxtrx_connection_factory, _rfxtrx_transport, _rfxtrx_protocol) = (
        rfxtrx_dsmr_connection_send_validate_fixture
    )
    protocol.telegram = {}

    async def return_empty_telegram(
        *_args: Any, **_kwargs: Any
    ) -> tuple[MagicMock, MagicMock]:
        return transport, protocol

    connection_factory.side_effect = return_empty_telegram

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"port": com_port().device, "dsmr_version": "SAGEMCOM_T210_D_R"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "encryption_key"

    encryption_key = "aabbccddeeff00112233445566778899"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"encryption_key": encryption_key}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "encryption_key"
    assert result["errors"] == {"base": "cannot_communicate"}
    connection_factory.assert_called_once()
    # Encrypted profiles must not fall back to the RFXtrx reader.
    rfxtrx_connection_factory.assert_not_called()

    # A subsequent valid telegram should allow the same flow to complete.
    connection_factory.side_effect = None
    protocol.telegram = {
        P1_MESSAGE_TIMESTAMP: CosemObject(
            P1_MESSAGE_TIMESTAMP, [{"value": "12345678", "unit": ""}]
        ),
    }
    connection_factory.reset_mock()
    with patch("homeassistant.components.dsmr.async_setup_entry", return_value=None):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"encryption_key": encryption_key}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["serial_id"] is None
    assert result["data"]["serial_id_gas"] is None
    rfxtrx_connection_factory.assert_not_called()


@pytest.mark.parametrize(
    ("version", "entry_data", "expected_unique_id"),
    [
        (
            "2.2",
            {
                "port": "/dev/ttyUSB1234",
                "dsmr_version": "2.2",
                "protocol": "dsmr_protocol",
                "serial_id": "12345678",
                "serial_id_gas": "123456789",
            },
            "12345678",
        ),
        (
            "4",
            {
                "port": "/dev/ttyUSB1234",
                "dsmr_version": "4",
                "protocol": "dsmr_protocol",
                "serial_id": "12345678",
                "serial_id_gas": "123456789",
            },
            "12345678",
        ),
        (
            "5",
            {
                "port": "/dev/ttyUSB1234",
                "dsmr_version": "5",
                "protocol": "dsmr_protocol",
                "serial_id": "12345678",
                "serial_id_gas": "123456789",
            },
            "12345678",
        ),
        (
            "5B",
            {
                "port": "/dev/ttyUSB1234",
                "dsmr_version": "5B",
                "protocol": "dsmr_protocol",
                "serial_id": "12345678",
                "serial_id_gas": "123456789",
            },
            "12345678",
        ),
        (
            "5L",
            {
                "port": "/dev/ttyUSB1234",
                "dsmr_version": "5L",
                "protocol": "dsmr_protocol",
                "serial_id": "12345678",
                "serial_id_gas": "123456789",
            },
            "12345678",
        ),
        (
            "5EONHU",
            {
                "port": "/dev/ttyUSB1234",
                "dsmr_version": "5EONHU",
                "protocol": "dsmr_protocol",
                "serial_id": "12345678",
                "serial_id_gas": None,
            },
            "12345678",
        ),
        (
            "5ESOLT",
            {
                "port": "/dev/ttyUSB1234",
                "dsmr_version": "5ESOLT",
                "protocol": "dsmr_protocol",
                "serial_id": "12345678",
                "serial_id_gas": "123456789",
            },
            "12345678",
        ),
        (
            "5S",
            {
                "port": "/dev/ttyUSB1234",
                "dsmr_version": "5S",
                "protocol": "dsmr_protocol",
                "serial_id": None,
                "serial_id_gas": None,
            },
            None,
        ),
        (
            "Q3D",
            {
                "port": "/dev/ttyUSB1234",
                "dsmr_version": "Q3D",
                "protocol": "dsmr_protocol",
                "serial_id": "12345678",
                "serial_id_gas": None,
            },
            "12345678",
        ),
        (
            "5SWISS",
            {
                "port": "/dev/ttyUSB1234",
                "dsmr_version": "5SWISS",
                "protocol": "dsmr_protocol",
                "serial_id": "12345678",
                "serial_id_gas": None,
            },
            "12345678",
        ),
        (
            "ISKRA_IE",
            {
                "port": "/dev/ttyUSB1234",
                "dsmr_version": "ISKRA_IE",
                "protocol": "dsmr_protocol",
                "serial_id": None,
                "serial_id_gas": None,
            },
            None,
        ),
    ],
)
async def test_setup_serial(
    hass: HomeAssistant,
    dsmr_connection_send_validate_fixture: tuple[MagicMock, MagicMock, MagicMock],
    version: str,
    entry_data: dict[str, Any],
    expected_unique_id: str | None,
) -> None:
    """Test we can setup serial."""
    (connection_factory, _transport, _protocol) = dsmr_connection_send_validate_fixture
    port = com_port()

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    with patch("homeassistant.components.dsmr.async_setup_entry", return_value=None):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"port": port.device, "dsmr_version": version},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == port.device
    assert result["data"] == entry_data
    assert result["result"].unique_id == expected_unique_id
    assert connection_factory.call_args.args[1] == version


@pytest.mark.parametrize(
    ("version", "serial_data", "expected_unique_id"),
    [
        ("MSn", SERIAL_DATA, "12345678"),
        ("SAGEMCOM_T210_D_R", SERIAL_DATA_SWEDEN, None),
    ],
)
async def test_setup_serial_encrypted(
    hass: HomeAssistant,
    dsmr_connection_send_validate_fixture: tuple[MagicMock, MagicMock, MagicMock],
    version: str,
    serial_data: dict[str, str | None],
    expected_unique_id: str | None,
) -> None:
    """Test we can setup an encrypted meter that asks for an encryption key."""
    (connection_factory, _transport, _protocol) = dsmr_connection_send_validate_fixture
    port = com_port()

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"port": port.device, "dsmr_version": version},
    )

    # An encrypted version asks for the encryption key in a second step
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "encryption_key"

    with patch("homeassistant.components.dsmr.async_setup_entry", return_value=None):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"encryption_key": "aabbccddeeff00112233445566778899"},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == port.device
    assert result["data"] == {
        "port": port.device,
        "dsmr_version": version,
        "protocol": "dsmr_protocol",
        "encryption_key": "aabbccddeeff00112233445566778899",
        **serial_data,
    }
    assert result["result"].unique_id == expected_unique_id
    # The key is decrypted without verifying the GCM authentication tag
    assert (
        connection_factory.call_args.kwargs["encryption_key"]
        == "aabbccddeeff00112233445566778899"
    )
    assert connection_factory.call_args.kwargs["authentication_key"] is None


async def test_setup_serial_encrypted_invalid_key(
    hass: HomeAssistant,
    dsmr_connection_send_validate_fixture: tuple[MagicMock, MagicMock, MagicMock],
) -> None:
    """Test an encrypted meter with a wrong encryption key reports an error."""
    (connection_factory, _transport, protocol) = dsmr_connection_send_validate_fixture
    port = com_port()

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"port": port.device, "dsmr_version": "MSn"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "encryption_key"

    # A wrong key makes the protocol report a decryption error
    protocol.decryption_error = DecryptionError("wrong key")

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"encryption_key": "00000000000000000000000000000000"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "encryption_key"
    assert result["errors"] == {"base": "invalid_key"}

    protocol.decryption_error = None
    connection_factory.reset_mock()
    with patch("homeassistant.components.dsmr.async_setup_entry", return_value=None):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"encryption_key": "aabbccddeeff00112233445566778899"},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    "encryption_key",
    [
        "tooshort",
        "nothexnothexnothexnothexnothexgg",
        "aabbccddeeff00112233445566778899ff",
    ],
    ids=["too_short", "non_hex", "too_long"],
)
async def test_setup_serial_encrypted_malformed_key(
    hass: HomeAssistant,
    dsmr_connection_send_validate_fixture: tuple[MagicMock, MagicMock, MagicMock],
    encryption_key: str,
) -> None:
    """Test a malformed encryption key is rejected without a connection attempt."""
    (connection_factory, _transport, _protocol) = dsmr_connection_send_validate_fixture
    port = com_port()

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"port": port.device, "dsmr_version": "MSn"},
    )

    assert result["step_id"] == "encryption_key"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"encryption_key": encryption_key},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "encryption_key"
    assert result["errors"] == {"base": "invalid_key"}
    # A malformed key must not reach the reader
    connection_factory.assert_not_called()

    with patch("homeassistant.components.dsmr.async_setup_entry", return_value=None):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"encryption_key": "aabbccddeeff00112233445566778899"},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("dsmr_connection_send_validate_fixture")
async def test_setup_serial_encrypted_cannot_communicate(
    hass: HomeAssistant,
) -> None:
    """Test an encrypted meter does not fall back to RFXtrx when it stays silent."""
    port = com_port()

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"port": port.device, "dsmr_version": "MSn"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "encryption_key"

    with patch(
        "homeassistant.components.dsmr.config_flow._validate_dsmr_connection",
        side_effect=CannotCommunicate,
    ) as validate:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"encryption_key": "aabbccddeeff00112233445566778899"},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "encryption_key"
    assert result["errors"] == {"base": "cannot_communicate"}
    # Encrypted meters must not retry over the RFXtrx protocol
    assert validate.call_count == 1

    with patch("homeassistant.components.dsmr.async_setup_entry", return_value=None):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"encryption_key": "aabbccddeeff00112233445566778899"},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_setup_serial_rfxtrx(
    hass: HomeAssistant,
    dsmr_connection_send_validate_fixture: tuple[MagicMock, MagicMock, MagicMock],
    rfxtrx_dsmr_connection_send_validate_fixture: tuple[
        MagicMock, MagicMock, MagicMock
    ],
) -> None:
    """Test we can setup serial."""
    (_connection_factory, _transport, protocol) = dsmr_connection_send_validate_fixture

    port = com_port()

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    # set-up DSMRProtocol to yield no valid telegram,
    # this will retry with RFXtrxDSMRProtocol
    protocol.telegram = {}

    with patch("homeassistant.components.dsmr.async_setup_entry", return_value=None):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"port": port.device, "dsmr_version": "2.2"},
        )
        await hass.async_block_till_done()

    entry_data = {
        "port": port.device,
        "dsmr_version": "2.2",
        "protocol": "rfxtrx_dsmr_protocol",
    }

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == port.device
    assert result["data"] == {**entry_data, **SERIAL_DATA}
    assert result["result"].unique_id == "12345678"


@pytest.mark.parametrize(
    "exception",
    [
        pytest.param(OSError, id="os_error"),
        pytest.param(
            UnknownUriScheme("No handler registered for URI scheme 'http://'"),
            id="unknown_uri_scheme",
        ),
    ],
)
async def test_setup_serial_fail(
    hass: HomeAssistant,
    dsmr_connection_send_validate_fixture: tuple[MagicMock, MagicMock, MagicMock],
    exception: Exception | type[Exception],
) -> None:
    """Test failed serial connection."""
    (_connection_factory, transport, protocol) = dsmr_connection_send_validate_fixture

    port = com_port()

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    # override the mock to have it fail the first time and succeed after
    first_fail_connection_factory = AsyncMock(
        return_value=(transport, protocol),
        side_effect=chain([exception], repeat(DEFAULT)),
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    with patch(
        "homeassistant.components.dsmr.config_flow.create_dsmr_reader",
        first_fail_connection_factory,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"port": port.device, "dsmr_version": "2.2"},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}

    with patch("homeassistant.components.dsmr.async_setup_entry", return_value=None):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"port": port.device, "dsmr_version": "2.2"},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_setup_serial_timeout(
    hass: HomeAssistant,
    dsmr_connection_send_validate_fixture: tuple[MagicMock, MagicMock, MagicMock],
    rfxtrx_dsmr_connection_send_validate_fixture: tuple[
        MagicMock, MagicMock, MagicMock
    ],
) -> None:
    """Test failed serial connection."""
    (connection_factory, _transport, protocol) = dsmr_connection_send_validate_fixture
    (
        _connection_factory,
        _transport,
        rfxtrx_protocol,
    ) = rfxtrx_dsmr_connection_send_validate_fixture

    port = com_port()

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    wait_closed = protocol.wait_closed
    first_timeout_wait_closed = AsyncMock(
        return_value=True,
        side_effect=chain([TimeoutError], repeat(DEFAULT)),
    )
    protocol.wait_closed = first_timeout_wait_closed

    first_timeout_wait_closed = AsyncMock(
        return_value=True,
        side_effect=chain([TimeoutError], repeat(DEFAULT)),
    )
    rfxtrx_protocol.wait_closed = first_timeout_wait_closed

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    with patch("homeassistant.components.dsmr.async_setup_entry", return_value=None):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"port": port.device, "dsmr_version": "2.2"}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_communicate"}

    protocol.wait_closed = wait_closed
    connection_factory.reset_mock()
    with patch("homeassistant.components.dsmr.async_setup_entry", return_value=None):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"port": port.device, "dsmr_version": "2.2"},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_setup_serial_wrong_telegram(
    hass: HomeAssistant,
    dsmr_connection_send_validate_fixture: tuple[MagicMock, MagicMock, MagicMock],
    rfxtrx_dsmr_connection_send_validate_fixture: tuple[
        MagicMock, MagicMock, MagicMock
    ],
) -> None:
    """Test failed telegram data."""
    (connection_factory, _transport, protocol) = dsmr_connection_send_validate_fixture
    (
        _rfxtrx_connection_factory,
        _transport,
        rfxtrx_protocol,
    ) = rfxtrx_dsmr_connection_send_validate_fixture

    port = com_port()

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    telegram = protocol.telegram
    protocol.telegram = {}
    rfxtrx_protocol.telegram = {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"port": port.device, "dsmr_version": "2.2"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_communicate"}

    protocol.telegram = telegram
    connection_factory.reset_mock()
    with patch("homeassistant.components.dsmr.async_setup_entry", return_value=None):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"port": port.device, "dsmr_version": "2.2"},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_options_flow(hass: HomeAssistant) -> None:
    """Test options flow."""

    entry_data = {
        "port": "/dev/ttyUSB0",
        "dsmr_version": "2.2",
    }

    entry = MockConfigEntry(
        domain=DOMAIN,
        data=entry_data,
        unique_id="/dev/ttyUSB0",
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "time_between_update": 15,
        },
    )

    with (
        patch("homeassistant.components.dsmr.async_setup_entry", return_value=None),
        patch("homeassistant.components.dsmr.async_unload_entry", return_value=None),
    ):
        assert result["type"] is FlowResultType.CREATE_ENTRY

        await hass.async_block_till_done()

    assert entry.options == {"time_between_update": 15}


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a DSMR config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="/dev/ttyUSB0",
        unique_id="12345678",
        data={
            "port": "/dev/ttyUSB0",
            "dsmr_version": "2.2",
            "protocol": "dsmr_protocol",
            **SERIAL_DATA,
        },
    )


@pytest.mark.usefixtures("dsmr_connection_send_validate_fixture")
async def test_reconfigure(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test reconfiguring the port of the meter reloads the entry once."""
    mock_config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dsmr.sensor.async_setup_entry", return_value=None
    ) as mock_setup_platform:
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        result = await mock_config_entry.start_reconfigure_flow(hass)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reconfigure"
        assert result["errors"] == {}

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"port": "socket://10.10.0.1:1234"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data == {
        "port": "socket://10.10.0.1:1234",
        "dsmr_version": "2.2",
        "protocol": "dsmr_protocol",
        **SERIAL_DATA,
    }
    assert mock_config_entry.state is ConfigEntryState.LOADED
    # Initial setup plus a single reload by the update listener
    assert mock_setup_platform.call_count == 2


@pytest.mark.usefixtures("dsmr_connection_send_validate_fixture")
async def test_reconfigure_legacy_network_entry(hass: HomeAssistant) -> None:
    """Test reconfiguring an entry with separate host and port fields."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="12345678",
        data={
            "host": "10.10.0.1",
            "port": "1234",
            "dsmr_version": "2.2",
            "protocol": "dsmr_protocol",
            **SERIAL_DATA,
        },
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert (
        get_schema_suggested_value(result["data_schema"].schema, "port")
        == "socket://10.10.0.1:1234"
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"port": "socket://10.10.0.2:4321"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {
        "port": "socket://10.10.0.2:4321",
        "dsmr_version": "2.2",
        "protocol": "dsmr_protocol",
        **SERIAL_DATA,
    }


async def test_reconfigure_encrypted(
    hass: HomeAssistant,
    dsmr_connection_send_validate_fixture: tuple[MagicMock, MagicMock, MagicMock],
) -> None:
    """Test reconfiguring an encrypted meter asks for the encryption key."""
    (connection_factory, _transport, _protocol) = dsmr_connection_send_validate_fixture
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="12345678",
        data={
            "port": "/dev/ttyUSB0",
            "dsmr_version": "MSn",
            "protocol": "dsmr_protocol",
            "encryption_key": "00000000000000000000000000000000",
            **SERIAL_DATA,
        },
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"port": "/dev/ttyUSB1", "encryption_key": "tooshort"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": "invalid_key"}
    connection_factory.assert_not_called()

    with patch("homeassistant.components.dsmr.async_setup_entry", return_value=None):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "port": "/dev/ttyUSB1",
                "encryption_key": "aabbccddeeff00112233445566778899",
            },
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {
        "port": "/dev/ttyUSB1",
        "dsmr_version": "MSn",
        "protocol": "dsmr_protocol",
        "encryption_key": "aabbccddeeff00112233445566778899",
        **SERIAL_DATA,
    }


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        pytest.param(CannotConnect, "cannot_connect", id="cannot_connect"),
        pytest.param(CannotCommunicate, "cannot_communicate", id="cannot_communicate"),
        pytest.param(InvalidKey, "invalid_key", id="invalid_key"),
    ],
)
@pytest.mark.usefixtures("dsmr_connection_send_validate_fixture")
async def test_reconfigure_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    exception: type[Exception],
    error: str,
) -> None:
    """Test reconfigure errors are shown and the flow can recover."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    with patch(
        "homeassistant.components.dsmr.config_flow._validate_dsmr_connection",
        side_effect=exception,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"port": "/dev/ttyUSB1"}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": error}

    with patch("homeassistant.components.dsmr.async_setup_entry", return_value=None):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"port": "/dev/ttyUSB1"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data["port"] == "/dev/ttyUSB1"


@pytest.mark.usefixtures("dsmr_connection_send_validate_fixture")
async def test_reconfigure_unique_id_mismatch(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test reconfiguring to a different meter aborts."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, unique_id="87654321")

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"port": "/dev/ttyUSB1"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert mock_config_entry.data["port"] == "/dev/ttyUSB0"


async def test_reconfigure_port_already_configured(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test reconfiguring to the port of another entry aborts."""
    mock_config_entry.add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="87654321",
        data={"port": "/dev/ttyUSB1", "dsmr_version": "2.2"},
    ).add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"port": "/dev/ttyUSB1"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data["port"] == "/dev/ttyUSB0"
