"""Test emulated_roku component setup process."""

from unittest.mock import AsyncMock, Mock, patch

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components import emulated_roku
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component


async def test_config_required_fields(hass: HomeAssistant) -> None:
    """Test that configuration is successful with required fields."""
    with (
        patch.object(emulated_roku, "configured_servers", return_value=[]),
        patch(
            "homeassistant.components.emulated_roku.binding.EmulatedRokuServer",
            return_value=Mock(start=AsyncMock(), close=AsyncMock()),
        ),
    ):
        assert (
            await async_setup_component(
                hass,
                emulated_roku.DOMAIN,
                {
                    emulated_roku.DOMAIN: {
                        emulated_roku.CONF_SERVERS: [
                            {
                                emulated_roku.CONF_NAME: "Emulated Roku Test",
                                emulated_roku.CONF_LISTEN_PORT: 8060,
                            }
                        ]
                    }
                },
            )
            is True
        )


async def test_config_already_registered_not_configured(hass: HomeAssistant) -> None:
    """Test that an already registered name causes the entry to be ignored."""
    with (
        patch(
            "homeassistant.components.emulated_roku.binding.EmulatedRokuServer",
            return_value=Mock(start=AsyncMock(), close=AsyncMock()),
        ) as instantiate,
        patch.object(
            emulated_roku, "configured_servers", return_value=["Emulated Roku Test"]
        ),
    ):
        assert (
            await async_setup_component(
                hass,
                emulated_roku.DOMAIN,
                {
                    emulated_roku.DOMAIN: {
                        emulated_roku.CONF_SERVERS: [
                            {
                                emulated_roku.CONF_NAME: "Emulated Roku Test",
                                emulated_roku.CONF_LISTEN_PORT: 8060,
                            }
                        ]
                    }
                },
            )
            is True
        )

    assert len(instantiate.mock_calls) == 0


async def test_setup_entry_successful(hass: HomeAssistant) -> None:
    """Test setup entry is successful."""
    entry = MockConfigEntry(
        domain=emulated_roku.DOMAIN,
        data={
            emulated_roku.CONF_NAME: "Emulated Roku Test",
            emulated_roku.CONF_LISTEN_PORT: 8060,
            emulated_roku.CONF_HOST_IP: "1.2.3.5",
            emulated_roku.CONF_ADVERTISE_IP: "1.2.3.4",
            emulated_roku.CONF_ADVERTISE_PORT: 8071,
            emulated_roku.CONF_UPNP_BIND_MULTICAST: False,
        },
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.emulated_roku.binding.EmulatedRokuServer",
        return_value=Mock(start=AsyncMock(), close=AsyncMock()),
    ) as instantiate:
        assert await hass.config_entries.async_setup(entry.entry_id) is True

    assert len(instantiate.mock_calls) == 1
    assert entry.runtime_data.roku_usn == "Emulated Roku Test"


async def test_setup_entry_uses_title_when_name_missing(hass: HomeAssistant) -> None:
    """Test setup uses the entry title when no stored name exists."""
    entry = MockConfigEntry(
        domain=emulated_roku.DOMAIN,
        title="Roku from title",
        data={emulated_roku.CONF_LISTEN_PORT: 8060},
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.emulated_roku.binding.EmulatedRokuServer",
        return_value=Mock(start=AsyncMock(), close=AsyncMock()),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id) is True

    assert entry.runtime_data.roku_usn == "Roku from title"


async def test_setup_entry_failed(hass: HomeAssistant) -> None:
    """Test setup entry fails when the server can't be set up."""
    entry = MockConfigEntry(
        domain=emulated_roku.DOMAIN,
        data={
            emulated_roku.CONF_NAME: "Emulated Roku Test",
            emulated_roku.CONF_LISTEN_PORT: 8060,
        },
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.emulated_roku.EmulatedRoku.setup",
        return_value=False,
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.reason == "Failed to set up Emulated Roku Emulated Roku Test"


async def test_unload_entry(hass: HomeAssistant) -> None:
    """Test being able to unload an entry."""
    entry = MockConfigEntry(
        domain=emulated_roku.DOMAIN,
        data={
            "name": "Emulated Roku Test",
            "listen_port": 8060,
            emulated_roku.CONF_HOST_IP: "1.2.3.5",
        },
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.emulated_roku.binding.EmulatedRokuServer",
        return_value=Mock(start=AsyncMock(), close=AsyncMock()),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id) is True

    await hass.async_block_till_done()

    assert await hass.config_entries.async_unload(entry.entry_id)
