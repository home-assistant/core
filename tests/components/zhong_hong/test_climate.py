"""Test the zhong_hong climate platform."""

from datetime import timedelta
import threading

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from zhong_hong_hvac.protocol import StatusFanMode, StatusOperation, StatusSwitch

from homeassistant.components.climate import (
    ATTR_CURRENT_TEMPERATURE,
    ATTR_FAN_MODE,
    ATTR_FAN_MODES,
    DOMAIN as CLIMATE_DOMAIN,
    FAN_HIGH,
    FAN_LOW,
    FAN_MIDDLE,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.components.zhong_hong.const import (
    ALL_FAN_MODES,
    CONF_FAN_MODES,
    CONF_GATEWAY_ADDRESS,
    DEFAULT_GATEWAY_ADDRESS,
    DEFAULT_PORT,
    DOMAIN,
    FAN_MEDIUM_HIGH,
    FAN_MEDIUM_LOW,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_TEMPERATURE,
    CONF_HOST,
    CONF_PORT,
    STATE_OFF,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.translation import async_get_translations

from . import setup_integration
from .conftest import DEVICE_ADDRESS, ENTITY_ID, HOST, FakeGateway, build_status

# Spelled out instead of importing SCAN_INTERVAL and READBACK_DELAY, so that
# changing either in the integration makes these tests fail instead of
# following along.
POLL_INTERVAL = timedelta(seconds=60)
READBACK_DELAY = timedelta(seconds=5)


async def test_entity_registration(
    hass: HomeAssistant,
    mock_gateway: FakeGateway,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the entity keeps the identifier the YAML platform gave it."""
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_OFF

    entity_entry = entity_registry.async_get(ENTITY_ID)
    assert entity_entry is not None
    # The address on the bus is not unique on its own: another gateway can
    # have an air conditioner at the same one.
    assert entity_entry.unique_id == f"{mock_config_entry.entry_id}_1_1"


async def test_push_updates_the_entity(
    hass: HomeAssistant, mock_gateway: FakeGateway, mock_config_entry: MockConfigEntry
) -> None:
    """Test a status pushed by the gateway reaches the entity."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID).state == STATE_OFF

    mock_gateway.push_status(build_status())
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.state == HVACMode.COOL
    assert state.attributes[ATTR_TEMPERATURE] == 26
    assert state.attributes[ATTR_CURRENT_TEMPERATURE] == 25
    assert state.attributes[ATTR_FAN_MODE] == FAN_LOW


async def test_push_of_a_switched_off_device(
    hass: HomeAssistant, mock_gateway: FakeGateway, mock_config_entry: MockConfigEntry
) -> None:
    """Test a device reporting an operation while off still reads as off."""
    await setup_integration(hass, mock_config_entry)

    mock_gateway.push_status(
        build_status(switch=StatusSwitch.OFF, operation=StatusOperation.HEAT)
    )
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_OFF


async def test_push_of_an_unknown_operation(
    hass: HomeAssistant, mock_gateway: FakeGateway, mock_config_entry: MockConfigEntry
) -> None:
    """Test a device that is on but reports an operation we cannot decode."""
    await setup_integration(hass, mock_config_entry)

    # 0x7F is not one of the operations the library knows about, so it decodes
    # to None while the device still reports itself as switched on.
    mock_gateway.push_status(build_status(operation=0x7F))
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_UNKNOWN


async def test_scheduled_poll_queries_the_gateway(
    hass: HomeAssistant,
    mock_gateway: FakeGateway,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the gateway is polled for the pushes that were missed."""
    await setup_integration(hass, mock_config_entry)

    assert mock_gateway.query_all_status_calls == 1

    freezer.tick(POLL_INTERVAL)
    async_fire_time_changed(hass)
    # The coordinator refreshes in a background task.
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_gateway.query_all_status_calls == 2


async def test_a_push_does_not_postpone_the_poll(
    hass: HomeAssistant,
    mock_gateway: FakeGateway,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a unit that reports often does not hold off the poll.

    The poll is there for the units whose reports went missing, and a gateway
    usually has more than one air conditioner on it. Were a push to put the
    next poll a full interval out, one unit reporting every few seconds would
    be enough to keep the others from ever being asked about.
    """
    await setup_integration(hass, mock_config_entry)

    assert mock_gateway.query_all_status_calls == 1

    freezer.tick(POLL_INTERVAL / 2)
    mock_gateway.push_status(build_status())
    await hass.async_block_till_done()

    freezer.tick(POLL_INTERVAL / 2)
    async_fire_time_changed(hass)
    # The coordinator refreshes in a background task.
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_gateway.query_all_status_calls == 2


async def test_unavailable_when_the_gateway_connection_drops(
    hass: HomeAssistant,
    mock_gateway: FakeGateway,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a dropped gateway connection makes the entity unavailable."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID).state == STATE_OFF

    mock_gateway.connected = False
    freezer.tick(POLL_INTERVAL)
    async_fire_time_changed(hass)
    # The coordinator refreshes in a background task.
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    # The gateway is not talked to while the connection is known to be down.
    assert mock_gateway.query_all_status_calls == 1


async def test_unavailable_when_the_query_cannot_be_sent(
    hass: HomeAssistant,
    mock_gateway: FakeGateway,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a poll that cannot be sent makes the entity unavailable.

    A gateway that goes quiet without dropping the connection is caught by
    the connection going stale instead, which is what `connected` reports.
    """
    await setup_integration(hass, mock_config_entry)

    mock_gateway.query_all_status_result = False
    freezer.tick(POLL_INTERVAL)
    async_fire_time_changed(hass)
    # The coordinator refreshes in a background task.
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


async def test_turn_on_success(
    hass: HomeAssistant, mock_gateway: FakeGateway, mock_config_entry: MockConfigEntry
) -> None:
    """Test turn_on does not raise when the command is sent."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )


@pytest.mark.parametrize(
    ("service", "service_data", "command"),
    [
        (ClimateService.TURN_ON, {}, "turn-on"),
        (ClimateService.TURN_OFF, {}, "turn-off"),
        (
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: 25},
            "temperature",
        ),
        (
            ClimateService.SET_FAN_MODE,
            {ClimateServiceArgument.FAN_MODE: FAN_LOW},
            "fan",
        ),
    ],
)
async def test_command_send_failure_raises(
    hass: HomeAssistant,
    mock_gateway: FakeGateway,
    mock_config_entry: MockConfigEntry,
    service: str,
    service_data: dict[str, object],
    command: str,
) -> None:
    """Test a command that cannot be sent surfaces as an error."""
    mock_gateway.send_result = False
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: ENTITY_ID} | service_data,
            blocking=True,
        )

    assert exc_info.value.translation_key == "send_command_failed"
    assert exc_info.value.translation_placeholders == {"command": command}


async def test_set_temperature_with_hvac_mode(
    hass: HomeAssistant, mock_gateway: FakeGateway, mock_config_entry: MockConfigEntry
) -> None:
    """Test setting the temperature and the mode in one call sends both."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.TEMPERATURE: 25,
            ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
        },
        blocking=True,
    )

    # Temperature, then the implicit turn-on the device needs, then the mode.
    assert mock_gateway.send_calls == 3


async def test_set_hvac_mode_send_failure_raises(
    hass: HomeAssistant, mock_gateway: FakeGateway, mock_config_entry: MockConfigEntry
) -> None:
    """Test set_hvac_mode raises when the mode command cannot be sent."""
    # The device is off, so set_hvac_mode turns it on first. Let that command
    # succeed and fail only the mode command that follows it.
    mock_gateway.send_results = [True, False]
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "send_command_failed"
    assert exc_info.value.translation_placeholders == {"command": "mode"}


async def test_set_hvac_mode_success(
    hass: HomeAssistant, mock_gateway: FakeGateway, mock_config_entry: MockConfigEntry
) -> None:
    """Test set_hvac_mode does not raise when the command is sent."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
        },
        blocking=True,
    )


async def test_set_hvac_mode_off_turns_the_device_off(
    hass: HomeAssistant, mock_gateway: FakeGateway, mock_config_entry: MockConfigEntry
) -> None:
    """Test switching to off only sends the power command."""
    await setup_integration(hass, mock_config_entry)

    mock_gateway.push_status(build_status())
    await hass.async_block_till_done()
    sent_before = mock_gateway.send_calls

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.HVAC_MODE: HVACMode.OFF,
        },
        blocking=True,
    )

    assert mock_gateway.send_calls == sent_before + 1


async def test_set_fan_mode_success(
    hass: HomeAssistant, mock_gateway: FakeGateway, mock_config_entry: MockConfigEntry
) -> None:
    """Test set_fan_mode does not raise when the command is sent."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.FAN_MODE: FAN_LOW},
        blocking=True,
    )

    assert mock_gateway.send_calls == 1


async def test_set_fan_mode_unsupported_logs_error(
    hass: HomeAssistant,
    mock_gateway: FakeGateway,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an unsupported fan mode logs an error and sends nothing."""
    await setup_integration(hass, mock_config_entry)

    # The service call is not usable here: climate rejects a fan mode outside
    # fan_modes before it ever reaches the entity, so the guard under test can
    # only be exercised by calling the entity method directly.
    entity = hass.data[CLIMATE_DOMAIN].get_entity(ENTITY_ID)
    assert entity is not None
    await entity.async_set_fan_mode("unknown")

    assert "Unsupported fan mode: unknown" in caplog.text
    assert mock_gateway.send_calls == 0


async def test_fan_modes_are_mapped(
    hass: HomeAssistant, mock_gateway: FakeGateway, mock_config_entry: MockConfigEntry
) -> None:
    """Test the gateway's fan modes are offered under their HA names."""
    await setup_integration(hass, mock_config_entry)

    mock_gateway.push_status(build_status(fan_mode=StatusFanMode.MIDHIGH))
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.attributes[ATTR_FAN_MODE] == FAN_MEDIUM_HIGH
    # The two intermediate speeds used to reach the user under the names the
    # protocol uses on the wire, because they had no mapping.
    assert state.attributes[ATTR_FAN_MODES] == ALL_FAN_MODES


async def test_device_address_is_used_for_the_entity(
    hass: HomeAssistant, mock_gateway: FakeGateway, mock_config_entry: MockConfigEntry
) -> None:
    """Test a gateway with more than one device gets one entity each."""
    mock_gateway.discovery_result = [DEVICE_ADDRESS, (1, 2)]

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID) is not None
    assert hass.states.get("climate.ac_1_2") is not None


async def test_a_command_is_read_back(
    hass: HomeAssistant,
    mock_gateway: FakeGateway,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the gateway is re-read shortly after being commanded.

    A unit reports the new state itself once it acts, so this only matters
    for the reports that go missing: without it the entity would show the old
    state until the next scheduled poll.
    """
    await setup_integration(hass, mock_config_entry)

    assert mock_gateway.query_all_status_calls == 1

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.FAN_MODE: FAN_HIGH},
        blocking=True,
    )

    assert mock_gateway.query_all_status_calls == 1

    freezer.tick(READBACK_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_gateway.query_all_status_calls == 2


async def test_commands_in_a_row_are_read_back_once(
    hass: HomeAssistant,
    mock_gateway: FakeGateway,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a burst of commands does not queue up a re-read for each one.

    Each command cancels the re-read the one before it scheduled, so only the
    last should survive to query the gateway. The commands are spread out
    rather than sent at once to put each re-read at its own moment: one left
    over from an earlier command then comes due on its own, where the
    assertion below catches it, instead of landing on the same tick as the
    survivor and passing for it.
    """
    await setup_integration(hass, mock_config_entry)

    assert mock_gateway.query_all_status_calls == 1

    commands = (FAN_HIGH, FAN_LOW, FAN_MIDDLE)
    for fan_mode in commands:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_FAN_MODE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.FAN_MODE: fan_mode},
            blocking=True,
        )
        freezer.tick(timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    # The clock stands a second per command past the first of them. Take it
    # the rest of the way to where that command's own re-read would have come
    # due: one left over from it fires here, and the commands after it have
    # not pushed their re-read this far forward.
    freezer.tick(READBACK_DELAY - timedelta(seconds=len(commands)))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_gateway.query_all_status_calls == 1

    freezer.tick(READBACK_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_gateway.query_all_status_calls == 2


async def test_a_later_command_is_read_back_on_time(
    hass: HomeAssistant,
    mock_gateway: FakeGateway,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a command soon after a re-read gets its own re-read on time.

    The delay is chosen to sit past the time a unit takes to act. A re-read
    held back beyond it would read the state the command was meant to change.
    """
    await setup_integration(hass, mock_config_entry)

    assert mock_gateway.query_all_status_calls == 1

    for _ in range(2):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_FAN_MODE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.FAN_MODE: FAN_HIGH},
            blocking=True,
        )
        freezer.tick(READBACK_DELAY)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_gateway.query_all_status_calls == 3


@pytest.mark.parametrize("expected_lingering_timers", [False])
async def test_a_pending_readback_does_not_outlive_the_entry(
    hass: HomeAssistant,
    mock_gateway: FakeGateway,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test unloading the entry drops a re-read that was still to come.

    The re-read sits on a timer of its own, which nothing else knows to
    cancel. A leftover one does not reach the gateway — the coordinator it
    would refresh has been shut down by then — but it stays on the loop, and
    holds on to that coordinator until it comes due. So what this test looks
    at is the timer rather than the gateway: the harness is asked not to
    forgive a lingering one, and the test ends while it would still be there.
    """
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.FAN_MODE: FAN_HIGH},
        blocking=True,
    )

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize("expected_lingering_timers", [False])
async def test_a_command_landing_after_the_unload_schedules_nothing(
    hass: HomeAssistant,
    mock_gateway: FakeGateway,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a command still in flight at unload does not leave a re-read behind.

    A command sits in the executor while it is sent, so one held up there is
    still on its way out when the entry is taken down, and asks for its
    re-read once the unload has already been through and found nothing to
    cancel. Asking then would put back the timer the unload has just taken
    away, and it would outlive the entry.
    """
    await setup_integration(hass, mock_config_entry)

    mock_gateway.send_gate = threading.Event()
    command = hass.async_create_task(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_FAN_MODE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.FAN_MODE: FAN_HIGH},
            blocking=True,
        )
    )

    assert await hass.async_add_executor_job(mock_gateway.send_entered.wait, 10)

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)

    mock_gateway.send_gate.set()
    await command
    await hass.async_block_till_done()


async def test_every_fan_mode_has_a_name(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_gateway: FakeGateway,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test every speed the entity offers is named in the interface.

    The climate component names low, middle, and high. medium_low and
    medium_high have no name there, so they are named here. middle is named
    here as well, so the stored value stays middle while the label reads
    Medium.
    """
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(ENTITY_ID)
    assert state
    entry = entity_registry.async_get(ENTITY_ID)
    assert entry

    # Asked for one integration at a time, these come back as the cache itself
    # rather than a copy of it, so neither is merged into the other.
    named_by_component = await async_get_translations(
        hass, "en", "entity_component", [CLIMATE_DOMAIN]
    )
    named_here = await async_get_translations(hass, "en", "entity", [DOMAIN])

    by_component = (
        f"component.{CLIMATE_DOMAIN}.entity_component._"
        ".state_attributes.fan_mode.state."
    )
    by_integration = (
        f"component.{DOMAIN}.entity.climate.{entry.translation_key}"
        ".state_attributes.fan_mode.state."
    )
    fan_modes = state.attributes[ATTR_FAN_MODES]

    assert fan_modes == ALL_FAN_MODES

    # medium_low and medium_high have no component name. middle is relabeled
    # here: the component calls the same stored value Middle.
    assert {mode: named_here.get(f"{by_integration}{mode}") for mode in fan_modes} == {
        FAN_LOW: None,
        FAN_MEDIUM_LOW: "Medium low",
        FAN_MIDDLE: "Medium",
        FAN_MEDIUM_HIGH: "Medium high",
        FAN_HIGH: None,
    }
    assert {
        mode: named_by_component.get(f"{by_component}{mode}") for mode in fan_modes
    } == {
        FAN_LOW: "Low",
        FAN_MEDIUM_LOW: None,
        FAN_MIDDLE: "Middle",
        FAN_MEDIUM_HIGH: None,
        FAN_HIGH: "High",
    }


async def test_an_entity_offers_the_fan_modes_set_for_its_gateway(
    hass: HomeAssistant,
    mock_gateway: FakeGateway,
) -> None:
    """Test an air conditioner offers the fan speeds chosen for its gateway."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: HOST,
            CONF_PORT: DEFAULT_PORT,
            CONF_GATEWAY_ADDRESS: DEFAULT_GATEWAY_ADDRESS,
        },
        options={CONF_FAN_MODES: [FAN_LOW, FAN_HIGH]},
    )
    await setup_integration(hass, entry)

    assert hass.states.get(ENTITY_ID).attributes[ATTR_FAN_MODES] == [FAN_LOW, FAN_HIGH]


async def test_an_entity_without_options_offers_every_fan_mode(
    hass: HomeAssistant,
    mock_gateway: FakeGateway,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an air conditioner offers all five speeds until the options narrow them."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID).attributes[ATTR_FAN_MODES] == ALL_FAN_MODES
