"""Test the Iperf3 integration setup."""

from unittest.mock import AsyncMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.iperf3.const import CONF_DURATION, DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    CONF_HOSTS,
    CONF_PARALLEL,
    CONF_PORT,
    CONF_PROTOCOL,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component


@pytest.mark.usefixtures("iperf3")
async def test_entry_setup_unload(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test integration setup and unload."""

    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(config_entry.entry_id)

    assert config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.usefixtures("iperf3")
async def test_import(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test yaml import."""

    await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                CONF_HOSTS: [
                    {
                        CONF_HOST: "speedtest.example.com",
                        CONF_PORT: 5201,
                        CONF_DURATION: 10,
                        CONF_PARALLEL: 1,
                        CONF_PROTOCOL: "tcp",
                    }
                ]
            }
        },
    )

    await hass.async_block_till_done()

    assert len(mock_setup_entry.mock_calls) == 1
    assert len(entries := hass.config_entries.async_entries(DOMAIN)) == 1

    assert entries[0].title == "speedtest.example.com"
    assert entries[0].data == {
        CONF_HOST: "speedtest.example.com",
        CONF_PORT: 5201,
    }
    assert entries[0].options == {
        CONF_DURATION: 10,
        CONF_PARALLEL: 1,
        CONF_PROTOCOL: "tcp",
    }

    assert issue_registry.async_get_issue(
        domain=HOMEASSISTANT_DOMAIN,
        issue_id=f"deprecated_yaml_{DOMAIN}",
    )


async def test_import_error(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    issue_registry: ir.IssueRegistry,
    iperf3: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test yaml import aborts with error."""

    iperf3.run.side_effect = ValueError

    await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                CONF_HOSTS: [
                    {
                        CONF_HOST: "speedtest.example.com",
                        CONF_PORT: 5201,
                        CONF_DURATION: 10,
                        CONF_PARALLEL: 1,
                        CONF_PROTOCOL: "tcp",
                    }
                ]
            }
        },
    )

    await hass.async_block_till_done()

    assert len(mock_setup_entry.mock_calls) == 0
    assert len(hass.config_entries.async_entries(DOMAIN)) == 0

    assert not issue_registry.async_get_issue(
        domain=HOMEASSISTANT_DOMAIN,
        issue_id=f"deprecated_yaml_{DOMAIN}",
    )

    issue = issue_registry.async_get_issue(
        domain=DOMAIN,
        issue_id="deprecated_yaml_import_issue_error_speedtest.example.com",
    )
    assert issue
    assert issue.translation_placeholders == snapshot
