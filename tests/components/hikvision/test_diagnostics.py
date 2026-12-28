"""Test Hikvision diagnostics."""

import asyncio
from datetime import timedelta
import json
import math
import threading
from typing import Any
from unittest.mock import MagicMock, patch
import uuid

from freezegun.api import FrozenDateTimeFactory
import pyhik
from pyhik.image import ImageSetting, ImageSettingType
from pyhik.isapi import ISAPIConnectionError, RawResponse
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_fixture,
)
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import props

from homeassistant.components.hikvision.const import (
    CONF_CONFIRMED_ID,
    CONF_DECLINED,
    CONF_DISABLED_FOR_A_MOVE,
    CONF_DISABLED_WITH,
    CONF_OWN_IDS,
    CONF_RANDOM_ID,
    CONF_RECORDER,
    CONF_RECORDER_ID,
    CONF_STABLE_ID,
    DOMAIN,
)
from homeassistant.components.hikvision.coordinator import SCAN_INTERVAL
from homeassistant.components.hikvision.diagnostics import (
    DIAGNOSTICS_TIME,
    TO_REDACT,
    async_get_config_entry_diagnostics,
)
from homeassistant.components.hikvision.tasks import async_run_to_end
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    Platform,
)
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from . import setup_integration
from .conftest import TEST_DEVICE_ID

CAPABILITIES = "/ISAPI/Image/channels/1/capabilities"
VALUES = "/ISAPI/Image/channels/1"


@pytest.fixture
async def raw_documents(
    hass: HomeAssistant, mock_image_settings: MagicMock
) -> dict[str, str]:
    """Make the mocked camera send its image documents when asked directly."""
    documents = {
        CAPABILITIES: await async_load_fixture(hass, "image_capabilities.xml", DOMAIN),
        VALUES: await async_load_fixture(hass, "image_values.xml", DOMAIN),
    }
    mock_image_settings.request_raw.side_effect = lambda method, endpoint: RawResponse(
        200, documents[endpoint].encode()
    )
    return documents


@pytest.mark.usefixtures(
    "raw_documents", "mock_hikcamera", "mock_image_settings", "mock_detections"
)
async def test_entry_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the diagnostics of a camera with image settings."""
    await setup_integration(hass, mock_config_entry)

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    # The version of the installed library changes with every bump
    assert result.pop("pyhik_version") == pyhik.__version__
    assert result == snapshot(exclude=props("created_at", "modified_at", "entry_id"))


@pytest.mark.usefixtures("raw_documents", "mock_hikcamera", "mock_image_settings")
@pytest.mark.parametrize(
    "recorded",
    [{}, {CONF_RECORDER: True, CONF_RECORDER_ID: TEST_DEVICE_ID}],
    ids=["camera", "recorder"],
)
async def test_credentials_are_redacted(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    recorded: dict[str, Any],
) -> None:
    """Test the credentials, the address and every recorded device ID are redacted.

    The recorded IDs are those other devices at its address gave, the one the user
    confirmed or a setup learned, the one its camera endpoints answered with, the
    one it gave as a recorder, and the registry IDs the repairs keep.
    """
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **mock_config_entry.data,
            CONF_OWN_IDS: ["own-id-of-another-device"],
            CONF_CONFIRMED_ID: "confirmed-derived-id",
            CONF_STABLE_ID: "learned-derived-id",
            CONF_DECLINED: ["declined-copy-registry-id"],
            CONF_DISABLED_WITH: {"entity-registry-id": "device-registry-id"},
            **recorded,
        },
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    assert TEST_DEVICE_ID not in json.dumps(result["entry"])

    data = result["entry"]["data"]
    assert data["host"] == "**REDACTED**"
    assert data["username"] == "**REDACTED**"
    assert data["password"] == "**REDACTED**"
    assert result["entry"]["title"] == "**REDACTED**"
    assert result["entry"]["unique_id"] == "**REDACTED**"
    assert data["own_ids"] == "**REDACTED**"
    assert data["confirmed_id"] == "**REDACTED**"
    assert data["stable_id"] == "**REDACTED**"
    assert data["declined_copies"] == "**REDACTED**"
    assert data["disabled_with"] == "**REDACTED**"
    # Kept only while a setup or a repair moves entities: redacted then too.
    assert CONF_DISABLED_FOR_A_MOVE in TO_REDACT


@pytest.mark.usefixtures("raw_documents", "mock_image_settings")
async def test_the_stable_id_of_an_entry_with_a_made_up_id_is_redacted(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_hikcamera: MagicMock,
) -> None:
    """Test the stable ID recorded for an entry that keeps a made-up ID is redacted.

    It comes from the device's serial number or MAC address.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Front Camera",
        unique_id=str(uuid.uuid4()),
        data={
            CONF_HOST: "192.0.2.1",
            CONF_PORT: 80,
            CONF_USERNAME: "admin",
            CONF_PASSWORD: "secret",
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_RANDOM_ID: True,
        },
    )
    mock_hikcamera.return_value.get_id = uuid.uuid5(uuid.NAMESPACE_OID, "serial")
    await setup_integration(hass, entry)
    assert CONF_STABLE_ID in entry.data

    result = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert result["entry"]["data"][CONF_STABLE_ID] == "**REDACTED**"


@pytest.mark.usefixtures("raw_documents", "mock_image_settings")
async def test_repair_issues_are_redacted(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the repair issues of the download do not name the camera either."""
    assert await async_setup_component(hass, "repairs", {})
    own, *made_up = (str(uuid.uuid4()) for _ in range(3))
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=own)
    given = uuid.uuid4()
    mock_hikcamera.return_value.get_id = given
    # Two earlier setups registered a copy of the camera under made-up IDs, which
    # the registry cannot tell apart: an issue asks which to keep.
    now = dt_util.utcnow()
    freezer.move_to("2024-01-01T00:00:00+00:00")
    for earlier in made_up:
        device = device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={(DOMAIN, earlier)},
        )
        entity_registry.async_get_or_create(
            Platform.BINARY_SENSOR,
            DOMAIN,
            f"{earlier}_Motion_1",
            config_entry=mock_config_entry,
            device_id=device.id,
        )
    freezer.move_to(now)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    # New credentials after an unload that failed: an issue asks for a restart.
    with patch.object(
        hass.config_entries,
        "async_unload_platforms_or_raise",
        side_effect=HomeAssistantError("boom"),
    ):
        await hass.config_entries.async_unload(mock_config_entry.entry_id)
    result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "new-user", CONF_PASSWORD: "new-password"}
    )
    assert result["reason"] == "reauth_restart_required"
    assert await async_setup_component(hass, "diagnostics", {})
    client = await hass_client()

    response = await client.get(
        f"/api/diagnostics/config_entry/{mock_config_entry.entry_id}"
    )

    issues = {issue["issue_id"]: issue for issue in (await response.json())["issues"]}
    assert len(issues) == 2
    text = json.dumps(issues)
    assert mock_config_entry.title not in text
    assert all(earlier not in text for earlier in made_up)
    assert own not in text
    assert str(given) not in text
    # Only a persistent issue is exported with its placeholders and data.
    issue = next(i for i in issues.values() if i["is_persistent"])
    assert issue["translation_placeholders"] == {"name": "**REDACTED**"}
    data = issue["data"]
    assert data == {
        "entry_id": mock_config_entry.entry_id,
        "devices": "**REDACTED**",
        "entities": "**REDACTED**",
        "stream_ids": "**REDACTED**",
    }


@pytest.mark.usefixtures("raw_documents", "mock_hikcamera")
async def test_unknown_settings_and_values_are_reported(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a setting the integration has no entity for can be reported."""
    mock_image_settings.get_image_settings.return_value = [
        ImageSetting(
            "Gain/GainLevel", ImageSettingType.NUMBER, min_value=0, max_value=100
        ),
        ImageSetting("Foo/barMode", ImageSettingType.SELECT, options=["a", "b"]),
    ]
    mock_image_settings.get_image_values.return_value = {
        "Gain/GainLevel": "50",
        "Foo/barMode": "a",
        "Foo/unlisted": "1",
    }
    await setup_integration(hass, mock_config_entry)

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    settings = result["image_settings"]["settings"]
    assert settings["Gain/GainLevel"]["known"] is True
    assert settings["Gain/GainLevel"]["value"] == "50"
    assert settings["Foo/barMode"]["known"] is False
    assert settings["Foo/barMode"]["options"] == ["a", "b"]
    assert result["image_settings"]["other_values"] == {"Foo/unlisted": "1"}


@pytest.mark.parametrize(
    ("owner", "disabled_by", "known"),
    [
        # The other entry's: Home Assistant refuses this entry's entity.
        pytest.param("other", None, False, id="other_entry"),
        # This entry's, disabled: no entity is added, but it has one.
        pytest.param(
            "this", er.RegistryEntryDisabler.USER, True, id="this_entry_disabled"
        ),
    ],
)
@pytest.mark.usefixtures("raw_documents", "mock_hikcamera")
async def test_a_setting_whose_entity_another_entry_has_is_not_known(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    entity_registry: er.EntityRegistry,
    owner: str,
    disabled_by: er.RegistryEntryDisabler | None,
    known: bool,
) -> None:
    """Test only an entity this entry owns, disabled or not, makes a setting known.

    An entity of another entry for the same device does not.
    """
    mock_image_settings.get_image_settings.return_value = [
        ImageSetting(
            "Gain/GainLevel", ImageSettingType.NUMBER, min_value=0, max_value=100
        ),
        ImageSetting(
            "Sharpness/SharpnessLevel",
            ImageSettingType.NUMBER,
            min_value=0,
            max_value=100,
        ),
    ]
    mock_image_settings.get_image_values.return_value = {
        "Gain/GainLevel": "50",
        "Sharpness/SharpnessLevel": "50",
    }
    await setup_integration(hass, mock_config_entry)
    other = MockConfigEntry(
        domain=DOMAIN,
        title="Other",
        data={**mock_config_entry.data, CONF_HOST: "192.0.2.9"},
        unique_id="other",
    )
    other.add_to_hass(hass)
    entity_registry.async_update_entity(
        entity_registry.async_get_entity_id(
            Platform.NUMBER, DOMAIN, f"{TEST_DEVICE_ID}_image_gain"
        ),
        config_entry_id=other.entry_id,
    )
    entity_registry.async_update_entity(
        entity_registry.async_get_entity_id(
            Platform.NUMBER, DOMAIN, f"{TEST_DEVICE_ID}_image_sharpness"
        ),
        config_entry_id={"other": other, "this": mock_config_entry}[owner].entry_id,
        disabled_by=disabled_by,
    )

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    settings = result["image_settings"]["settings"]
    assert settings["Gain/GainLevel"]["known"] is False
    assert settings["Sharpness/SharpnessLevel"]["known"] is known


@pytest.mark.usefixtures("raw_documents", "mock_hikcamera")
async def test_an_entity_of_another_platform_does_not_make_a_setting_known(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a unique ID counts only on the platform of this setup's entity.

    The shutter has the same unique ID as a number, a select or a sensor. This
    entry kept a select from an earlier setup, and another entry took over the
    number this setup made.
    """
    mock_image_settings.get_image_settings.return_value = [
        ImageSetting(
            "Shutter/ShutterLevel", ImageSettingType.NUMBER, min_value=0, max_value=9
        )
    ]
    mock_image_settings.get_image_values.return_value = {"Shutter/ShutterLevel": "3"}
    mock_config_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        Platform.SELECT,
        DOMAIN,
        f"{TEST_DEVICE_ID}_image_shutter_speed",
        config_entry=mock_config_entry,
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    other = MockConfigEntry(
        domain=DOMAIN,
        title="Other",
        data={**mock_config_entry.data, CONF_HOST: "192.0.2.9"},
        unique_id="other",
    )
    other.add_to_hass(hass)
    entity_registry.async_update_entity(
        entity_registry.async_get_entity_id(
            Platform.NUMBER, DOMAIN, f"{TEST_DEVICE_ID}_image_shutter_speed"
        ),
        config_entry_id=other.entry_id,
    )

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    assert (
        result["image_settings"]["settings"]["Shutter/ShutterLevel"]["known"] is False
    )


@pytest.mark.usefixtures("raw_documents", "mock_hikcamera")
async def test_a_setting_that_is_no_longer_accepted_is_not_known(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an entity that an earlier setup left in the registry does not count."""
    mock_config_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        Platform.SELECT,
        DOMAIN,
        f"{TEST_DEVICE_ID}_image_scene_mode",
        config_entry=mock_config_entry,
    )
    mock_image_settings.get_image_settings.return_value = [
        # Two values that would become the same option, so there is no entity.
        ImageSetting("Scene/mode", ImageSettingType.SELECT, options=["Auto", "auto"]),
        ImageSetting(
            "Gain/GainLevel", ImageSettingType.NUMBER, min_value=0, max_value=100
        ),
    ]
    mock_image_settings.get_image_values.return_value = {
        "Scene/mode": "auto",
        "Gain/GainLevel": "50",
    }
    await setup_integration(hass, mock_config_entry)

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    settings = result["image_settings"]["settings"]
    assert settings["Scene/mode"]["known"] is False
    assert settings["Gain/GainLevel"]["known"] is True


@pytest.mark.usefixtures("mock_hikcamera")
async def test_diagnostics_without_image_settings(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a camera without image settings reports none."""
    await setup_integration(hass, mock_config_entry)

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    assert result["image_settings"] is None
    assert result["device_type"]


@pytest.mark.usefixtures("mock_hikcamera")
async def test_raw_documents_are_reported_as_sent(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    raw_documents: dict[str, str],
) -> None:
    """Test the camera's own documents are included, for bug reports and tests."""
    await setup_integration(hass, mock_config_entry)

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    assert result["image_settings"]["raw_documents"] == {
        "capabilities": raw_documents[CAPABILITIES],
        "values": raw_documents[VALUES],
    }
    assert {call.args for call in mock_image_settings.request_raw.call_args_list} == {
        ("GET", CAPABILITIES),
        ("GET", VALUES),
    }


@pytest.mark.usefixtures("mock_hikcamera")
@pytest.mark.parametrize(
    ("response", "capabilities", "values", "sent"),
    [
        pytest.param(
            RawResponse(404, b"<ResponseStatus/>"),
            "error: HTTP 404",
            "error: HTTP 404",
            2,
            id="http_error",
        ),
        # The next one would wait as long, holding the client.
        pytest.param(
            ISAPIConnectionError("Timeout connecting to 192.0.2.1"),
            "error: ISAPIConnectionError",
            "error: not read, the camera did not answer",
            1,
            id="connection_error",
        ),
    ],
)
async def test_unreadable_raw_documents(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    response: RawResponse | Exception,
    capabilities: str,
    values: str,
    sent: int,
) -> None:
    """Test a document that cannot be read is reported as such."""
    mock_image_settings.request_raw.side_effect = [response, response]
    await setup_integration(hass, mock_config_entry)

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    assert result["image_settings"]["raw_documents"] == {
        "capabilities": capabilities,
        "values": values,
    }
    assert mock_image_settings.request_raw.call_count == sent
    # The address from the error text is not in the diagnostics.
    assert "192.0.2.1" not in str(result)


@pytest.mark.usefixtures("mock_hikcamera")
async def test_raw_documents_past_the_time_of_the_download_are_not_read(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the raw documents are not read once the values took all the time.

    Each would wait for its timeout too, holding the client.
    """
    await setup_integration(hass, mock_config_entry)
    values = mock_image_settings.get_image_values.return_value

    def _slow_values(*args: Any, **kwargs: Any) -> dict[str, str]:
        freezer.tick(DIAGNOSTICS_TIME)
        return dict(values)

    mock_image_settings.get_image_values.side_effect = _slow_values

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    assert result["image_settings"]["raw_documents"] == dict.fromkeys(
        ("capabilities", "values"), "error: not read, the download took too long"
    )
    mock_image_settings.request_raw.assert_not_called()


async def _async_hold_the_client(
    hass: HomeAssistant,
    mock_image_settings: MagicMock,
    freezer: FrozenDateTimeFactory | None = None,
) -> threading.Event:
    """Start a poll that holds the client until the event returned is set.

    As its interval starts it, with a frozen clock; as updating an entity does
    otherwise.
    """
    started = threading.Event()
    release = threading.Event()
    values = dict(mock_image_settings.get_image_values.return_value)

    def _slow_values(*args: Any, **kwargs: Any) -> dict[str, str]:
        started.set()
        release.wait(5)
        return values

    mock_image_settings.get_image_values.side_effect = _slow_values
    for frozen in filter(None, [freezer]):
        frozen.tick(SCAN_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
    for _ in [None] * (freezer is None):
        assert await async_setup_component(hass, "homeassistant", {})
        hass.async_create_task(
            hass.services.async_call(
                "homeassistant",
                "update_entity",
                {"entity_id": "switch.front_camera_highlight_compensation"},
                blocking=True,
            )
        )
    assert await hass.async_add_executor_job(started.wait, 5)
    return release


@pytest.mark.usefixtures("mock_hikcamera")
async def test_reads_whose_turn_comes_too_late_are_not_sent(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test reads that waited past the deadline for a poll are not sent.

    The deadline was not reached when they were asked for: each would wait for its
    own timeout too, holding back the writes behind it. The values come from the
    cache.
    """
    await setup_integration(hass, mock_config_entry)
    release = await _async_hold_the_client(hass, mock_image_settings, freezer)
    download = hass.async_create_task(
        get_diagnostics_for_config_entry(hass, hass_client, mock_config_entry)
    )
    # Until it waits for the client: nothing else runs.
    for _ in range(200):
        await asyncio.sleep(0)
    assert not download.done()
    freezer.tick(DIAGNOSTICS_TIME)
    polls = mock_image_settings.get_image_values.call_count
    release.set()

    result = await download

    assert result["image_settings"]["values_source"] == "cached"
    assert result["image_settings"]["raw_documents"] == dict.fromkeys(
        ("capabilities", "values"), "error: not read, the download took too long"
    )
    assert mock_image_settings.get_image_values.call_count == polls
    mock_image_settings.request_raw.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_raw_document_stops_waiting_for_its_turn_at_the_deadline(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a read gives up at the deadline while a poll or write still runs.

    Behind slow requests of an NVR, it would wait minutes before the download
    falls back to the cached values. The deadline is the download's, which only the
    coordinator's request sees: it is given here.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    release = await _async_hold_the_client(hass, mock_image_settings)
    request = hass.async_create_task(
        coordinator.async_diagnostics_request(
            mock_image_settings.request_raw,
            "GET",
            "/x",
            deadline=hass.loop.time() + 0.05,
        )
    )
    done, _ = await asyncio.wait({request}, timeout=5)
    # Still running.
    assert not release.is_set()
    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert request in done
    with pytest.raises(TimeoutError):
        await request
    mock_image_settings.request_raw.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_raw_document_whose_worker_starts_too_late_is_not_read(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a read a busy executor starts past the deadline is not sent.

    Checked before it was handed over: sent, it would hold the client for another
    timeout of the device.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators

    async def _started_late(*args: Any, **kwargs: Any) -> Any:
        freezer.tick(2)
        return await async_run_to_end(*args, **kwargs)

    with (
        patch(
            "homeassistant.components.hikvision.coordinator.async_run_to_end",
            _started_late,
        ),
        pytest.raises(TimeoutError),
    ):
        await coordinator.async_diagnostics_request(
            mock_image_settings.request_raw,
            "GET",
            "/x",
            deadline=hass.loop.time() + 1,
        )
    mock_image_settings.request_raw.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_raw_documents_are_not_read_with_a_rejected_password(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the diagnostics do not send a password the camera already rejected.

    Rejected when an earlier download asked for a document.
    """
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.request_raw.side_effect = [RawResponse(401, b"")]
    await get_diagnostics_for_config_entry(hass, hass_client, mock_config_entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_image_settings.request_raw.reset_mock()

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    mock_image_settings.request_raw.assert_not_called()
    assert result["image_settings"]["raw_documents"] == {
        "capabilities": "error: credentials rejected",
        "values": "error: credentials rejected",
    }


async def test_a_rejected_password_stops_reading_raw_documents(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test the second document is not asked for with a password just rejected.

    The stream is stopped and new credentials are asked for, as after a write.
    """
    mock_image_settings.request_raw.side_effect = [RawResponse(401, b"")]
    await setup_integration(hass, mock_config_entry)

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    assert mock_image_settings.request_raw.call_count == 1
    assert result["image_settings"]["raw_documents"] == {
        "capabilities": "error: HTTP 401",
        "values": "error: credentials rejected",
    }
    # The rejection is dealt with as for any other request.
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_hikcamera.return_value.disconnect.assert_called_once()
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


@pytest.mark.usefixtures("mock_hikcamera")
async def test_raw_documents_are_not_read_with_credentials_replaced_meanwhile(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    raw_documents: dict[str, str],
) -> None:
    """Test the second document is not asked for once new credentials were saved.

    Saved while the first one was read: the old ones must not be sent again.
    """
    await setup_integration(hass, mock_config_entry)
    read = mock_image_settings.request_raw.side_effect

    async def _replace() -> None:
        hass.config_entries.async_update_entry(
            mock_config_entry,
            data={**mock_config_entry.data, CONF_PASSWORD: "new-password"},
        )

    def _read_and_replace(method: str, endpoint: str) -> RawResponse:
        asyncio.run_coroutine_threadsafe(_replace(), hass.loop).result(5)
        return read(method, endpoint)

    mock_image_settings.request_raw.side_effect = _read_and_replace

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    assert mock_image_settings.request_raw.call_count == 1
    assert result["image_settings"]["raw_documents"] == {
        "capabilities": raw_documents[CAPABILITIES],
        "values": "error: the image settings client is closing",
    }


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_password_the_stream_rejects_meanwhile_is_not_sent_again(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    raw_documents: dict[str, str],
) -> None:
    """Test the second document is not asked for once the stream had it rejected.

    The rejection comes while the first document is read.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators

    def _rejected_meanwhile(method: str, endpoint: str) -> RawResponse:
        coordinator.credentials_rejected = True
        return RawResponse(200, raw_documents[endpoint].encode())

    mock_image_settings.request_raw.side_effect = _rejected_meanwhile

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    mock_image_settings.request_raw.assert_called_once_with("GET", CAPABILITIES)
    assert result["image_settings"]["raw_documents"] == {
        "capabilities": raw_documents[CAPABILITIES],
        "values": "error: credentials rejected",
    }


@pytest.mark.usefixtures("mock_hikcamera")
async def test_raw_documents_are_not_read_while_home_assistant_stops(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test no request is sent once this client is closing.

    Called directly: the HTTP API refuses requests while Home Assistant stops.
    """
    await setup_integration(hass, mock_config_entry)

    hass.set_state(CoreState.stopping)
    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)
    hass.set_state(CoreState.running)

    mock_image_settings.request_raw.assert_not_called()
    assert result["image_settings"]["raw_documents"] == {
        "capabilities": "error: the image settings client is closing",
        "values": "error: the image settings client is closing",
    }


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_cancelled_download_keeps_the_client_until_the_request_ends(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a raw read runs to its end before the next one, though its download stops.

    Another request would otherwise overlap it on the same client.
    """
    await setup_integration(hass, mock_config_entry)
    first_started = threading.Event()
    finish = threading.Event()
    running: list[str] = []
    overlapped: list[str] = []

    def _slow_read(method: str, endpoint: str) -> RawResponse:
        if running:
            overlapped.append(endpoint)
        running.append(endpoint)
        if not first_started.is_set():
            first_started.set()
            finish.wait(5)
        running.remove(endpoint)
        return RawResponse(200, b"<ImageChannel/>")

    mock_image_settings.request_raw.side_effect = _slow_read
    download = hass.async_create_task(
        async_get_config_entry_diagnostics(hass, mock_config_entry)
    )
    await hass.async_add_executor_job(first_started.wait, 5)

    download.cancel()
    another = hass.async_create_task(
        async_get_config_entry_diagnostics(hass, mock_config_entry)
    )
    for _ in range(100):
        await asyncio.sleep(0)
    # Not sent while the first one runs.
    assert mock_image_settings.request_raw.call_count == 1

    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await download
    await another
    assert mock_image_settings.request_raw.call_count > 1
    assert overlapped == []


@pytest.mark.usefixtures("raw_documents", "mock_hikcamera")
async def test_the_flag_of_a_linked_mode_is_not_an_unknown_value(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a value that a discovered setting covers is not reported as unknown.

    pyHik folds the enabled flag of a mode into the mode's setting. The camera may
    also spell a path in another case in its values.
    """
    mock_image_settings.get_image_settings.return_value = [
        ImageSetting(
            "BLC/BLCMode",
            ImageSettingType.SELECT,
            options=["CLOSE", "UP"],
            value="UP",
            linked_enabled_path="BLC/enabled",
            off_value="CLOSE",
        ),
    ]
    mock_image_settings.get_image_values.return_value = {
        "BLC/BLCMode": "UP",
        "BLC/enabled": "true",
        "blc/blcMode": "UP",
        "Color/brightnessLevel": "50",
    }
    await setup_integration(hass, mock_config_entry)

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    assert result["image_settings"]["other_values"] == {"Color/brightnessLevel": "50"}
    assert (
        result["image_settings"]["settings"]["BLC/BLCMode"]["linked_enabled_path"]
        == "BLC/enabled"
    )


@pytest.mark.usefixtures("raw_documents", "mock_hikcamera")
async def test_a_range_json_cannot_hold_is_reported_as_text(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the ends of a range that are not numbers do not break the download.

    The number platform skips such a setting, but it stays a discovered setting.
    """
    mock_image_settings.get_image_settings.return_value = [
        ImageSetting(
            "Color/brightnessLevel",
            ImageSettingType.NUMBER,
            min_value=math.nan,
            max_value=math.inf,
            value="50",
        ),
        ImageSetting(
            "Color/contrastLevel",
            ImageSettingType.NUMBER,
            min_value=-math.inf,
            max_value=100,
            value="50",
        ),
    ]
    mock_image_settings.get_image_values.return_value = {
        "Color/brightnessLevel": "50",
        "Color/contrastLevel": "50",
    }
    await setup_integration(hass, mock_config_entry)

    # Read through the HTTP API, which would refuse to send NaN or Infinity.
    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    settings = result["image_settings"]["settings"]
    assert (
        settings["Color/brightnessLevel"]["min"],
        settings["Color/brightnessLevel"]["max"],
    ) == ("nan", "inf")
    assert (
        settings["Color/contrastLevel"]["min"],
        settings["Color/contrastLevel"]["max"],
    ) == ("-inf", 100)
    assert "NaN" not in json.dumps(result, allow_nan=False)


@pytest.mark.usefixtures("raw_documents", "mock_hikcamera")
async def test_a_value_spelled_otherwise_is_shown_with_its_setting(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a value the camera spells in another case is found for its setting."""
    mock_image_settings.get_image_settings.return_value = [
        ImageSetting(
            "BLC/BLCMode",
            ImageSettingType.SELECT,
            options=["CLOSE", "UP"],
            value="UP",
        ),
    ]
    mock_image_settings.get_image_values.return_value = {"blc/blcMode": "UP"}
    await setup_integration(hass, mock_config_entry)

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    assert result["image_settings"]["settings"]["BLC/BLCMode"]["value"] == "UP"
    assert result["image_settings"]["other_values"] == {}


@pytest.mark.usefixtures("mock_hikcamera", "mock_image_settings")
async def test_diagnostics_of_an_unloaded_entry(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an entry without runtime data still gives the entry and the version."""
    await setup_integration(hass, mock_config_entry)
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    assert result["entry"]["data"]["password"] == "**REDACTED**"
    assert result["pyhik_version"] == pyhik.__version__
    assert result["device_type"] is None
    assert result["channels"] == []
    assert result["image_settings"] is None


@pytest.mark.usefixtures("raw_documents", "mock_hikcamera")
async def test_current_values_are_read_from_the_camera(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the values are read when the diagnostics are built, not taken cached.

    The coordinator does not poll when no entity listens, as when they are all
    disabled, so its cached values can be old.
    """
    mock_image_settings.get_image_settings.return_value = [
        ImageSetting(
            "Gain/GainLevel", ImageSettingType.NUMBER, min_value=0, max_value=100
        ),
    ]
    mock_image_settings.get_image_values.return_value = {"Gain/GainLevel": "50"}
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.get_image_values.return_value = {"gain/gainLevel": "70"}

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    assert result["image_settings"]["values_source"] == "camera"
    assert result["image_settings"]["settings"]["Gain/GainLevel"]["value"] == "70"
    assert result["image_settings"]["other_values"] == {}
    # Only the diagnostics got the new values.
    assert hass.states.get("number.front_camera_gain").state == "50.0"


@pytest.mark.usefixtures("raw_documents", "mock_hikcamera")
async def test_cached_values_are_reported_if_the_camera_cannot_be_read(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the last values read are reported when the camera does not answer."""
    mock_image_settings.get_image_settings.return_value = [
        ImageSetting(
            "Gain/GainLevel", ImageSettingType.NUMBER, min_value=0, max_value=100
        ),
    ]
    mock_image_settings.get_image_values.return_value = {"Gain/GainLevel": "50"}
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.get_image_values.side_effect = ISAPIConnectionError("Timeout")

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    assert result["image_settings"]["values_source"] == "cached"
    assert result["image_settings"]["settings"]["Gain/GainLevel"]["value"] == "50"
    # Nothing more sent to a camera that did not answer: each would wait as long.
    assert result["image_settings"]["raw_documents"] == {
        "capabilities": "error: the camera did not answer",
        "values": "error: the camera did not answer",
    }
    mock_image_settings.request_raw.assert_not_called()


@pytest.mark.usefixtures("raw_documents", "mock_hikcamera", "mock_detections")
async def test_cached_detections_are_not_other_values(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the stored detections are reported as detections, not unknown values."""
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.get_image_values.side_effect = ISAPIConnectionError("Timeout")

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    image_settings = result["image_settings"]
    assert image_settings["values_source"] == "cached"
    assert not any(
        path.startswith("detection:") for path in image_settings["other_values"]
    )
    assert image_settings["detections"]["fieldDetection"] == "true"


@pytest.mark.usefixtures("raw_documents", "mock_hikcamera", "mock_detections")
async def test_detections_after_a_failed_poll_are_not_known(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the detections are reported as unknown while the poll fails.

    The values of the last poll that worked are kept, but the switches are
    unavailable: they say nothing about the camera now.
    """
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.get_image_values.side_effect = ISAPIConnectionError("Timeout")
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    detections = result["image_settings"]["detections"]
    assert detections
    assert set(detections.values()) == {None}


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_camera_with_only_detections_sends_no_image_request(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test the diagnostics of a camera without image settings read none of them.

    Its detections come from the last poll.
    """
    client = mock_isapi_client.return_value
    client.get_detection_enabled.side_effect = lambda detection, channel=1: (
        detection == "motionDetection"
    )
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    assert coordinator.settings == []

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    image_settings = result["image_settings"]
    assert image_settings["values_source"] is None
    assert image_settings["raw_documents"] == {}
    assert image_settings["detections"]["motionDetection"] == "true"
    client.get_image_values.assert_not_called()
    client.request_raw.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera", "mock_detections")
async def test_detections_after_a_raw_document_refused_are_not_known(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the detections are unknown once a raw document gets a 401.

    The 401 fails the coordinator, and its detection switches are unavailable: the
    download must not show their old states.
    """
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.request_raw.side_effect = lambda method, endpoint: RawResponse(
        401, b""
    )

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    detections = result["image_settings"]["detections"]
    assert detections
    assert set(detections.values()) == {None}


@pytest.mark.usefixtures(
    "raw_documents", "mock_hikcamera", "mock_device_controls", "mock_image_settings"
)
async def test_device_controls_are_reported(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the device's own controls are reported apart from the image settings."""
    await setup_integration(hass, mock_config_entry)

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    local = {"proxy": False, "channel": None}
    assert result["device_controls"] == {
        "outputs": [
            {"id": "1", **local, "number": "1"},
            {"id": "2", **local, "number": "2"},
        ],
        "inputs": [{"id": "1", **local, "number": "1"}],
        "input_states": [{"id": "1", **local, "number": "1"}],
        "holidays": [
            {
                "id": "1",
                "name": "**REDACTED**",
                "enabled": False,
                "mode": "date",
                "start": "2026-12-24",
                "end": "2026-12-26",
            }
        ],
        "values": {
            "output:1": "false",
            "output:2": "true",
            "input:1": "true",
            "input_state:1": "false",
            "holiday:1": "false",
        },
    }
    # The image settings are still those of the camera.
    assert result["image_settings"]["values_source"] == "camera"
