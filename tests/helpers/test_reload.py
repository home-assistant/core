"""Tests for the reload helper."""

import logging
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import probatio
import pytest
from pytest_homeassistant.common import (
    MockModule,
    MockPlatform,
    get_fixture_path,
    mock_integration,
    mock_platform,
)

from homeassistant import config
from homeassistant.const import SERVICE_RELOAD
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigValidationError, HomeAssistantError
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.helpers.entity_platform import async_get_platforms
from homeassistant.helpers.reload import (
    async_get_platform_without_config_entry,
    async_integration_yaml_config,
    async_reload_integration_platforms,
    async_setup_reload_service,
)
from homeassistant.loader import async_get_integration

_LOGGER = logging.getLogger(__name__)
DOMAIN = "test_domain"
PLATFORM_DOMAIN = "test_platform"


async def test_reload_platform(hass: HomeAssistant) -> None:
    """Test the polling of only updated entities."""
    component_setup = Mock(return_value=True)

    setup_called = []

    async def setup_platform(*args):
        setup_called.append(args)

    mock_integration(hass, MockModule(DOMAIN, setup=component_setup))
    mock_integration(hass, MockModule(PLATFORM_DOMAIN, dependencies=[DOMAIN]))

    platform = MockPlatform(async_setup_platform=setup_platform)
    mock_platform(hass, f"{PLATFORM_DOMAIN}.{DOMAIN}", platform)

    component = EntityComponent(_LOGGER, DOMAIN, hass)

    await component.async_setup(
        {DOMAIN: {"platform": PLATFORM_DOMAIN, "sensors": None}}
    )
    await hass.async_block_till_done()
    assert component_setup.called

    assert f"{PLATFORM_DOMAIN}.{DOMAIN}" in hass.config.components
    assert len(setup_called) == 1

    platform = async_get_platform_without_config_entry(hass, PLATFORM_DOMAIN, DOMAIN)
    assert platform.platform_name == PLATFORM_DOMAIN
    assert platform.domain == DOMAIN

    yaml_path = get_fixture_path("helpers/reload_configuration.yaml")
    with patch.object(config, "YAML_CONFIG_FILE", yaml_path):
        await async_reload_integration_platforms(hass, PLATFORM_DOMAIN, [DOMAIN])

    assert len(setup_called) == 2

    existing_platforms = async_get_platforms(hass, PLATFORM_DOMAIN)
    for existing_platform in existing_platforms:
        existing_platform.config_entry = "abc"
    assert not async_get_platform_without_config_entry(hass, PLATFORM_DOMAIN, DOMAIN)


async def test_setup_reload_service(hass: HomeAssistant) -> None:
    """Test setting up a reload service."""
    component_setup = Mock(return_value=True)

    setup_called = []

    async def setup_platform(*args):
        setup_called.append(args)

    mock_integration(hass, MockModule(DOMAIN, setup=component_setup))
    mock_integration(hass, MockModule(PLATFORM_DOMAIN, dependencies=[DOMAIN]))

    platform = MockPlatform(async_setup_platform=setup_platform)
    mock_platform(hass, f"{PLATFORM_DOMAIN}.{DOMAIN}", platform)

    component = EntityComponent(_LOGGER, DOMAIN, hass)

    await component.async_setup(
        {DOMAIN: {"platform": PLATFORM_DOMAIN, "sensors": None}}
    )
    await hass.async_block_till_done()
    assert component_setup.called

    assert f"{PLATFORM_DOMAIN}.{DOMAIN}" in hass.config.components
    assert len(setup_called) == 1

    await async_setup_reload_service(hass, PLATFORM_DOMAIN, [DOMAIN])

    yaml_path = get_fixture_path("helpers/reload_configuration.yaml")
    with patch.object(config, "YAML_CONFIG_FILE", yaml_path):
        await hass.services.async_call(
            PLATFORM_DOMAIN,
            SERVICE_RELOAD,
            {},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert len(setup_called) == 2


async def test_setup_reload_service_when_async_process_component_config_fails(
    hass: HomeAssistant,
) -> None:
    """Test setting up a reload service with the config processing failing."""
    component_setup = Mock(return_value=True)

    setup_called = []

    async def setup_platform(*args):
        setup_called.append(args)

    mock_integration(hass, MockModule(DOMAIN, setup=component_setup))
    mock_integration(hass, MockModule(PLATFORM_DOMAIN, dependencies=[DOMAIN]))

    platform = MockPlatform(async_setup_platform=setup_platform)
    mock_platform(hass, f"{PLATFORM_DOMAIN}.{DOMAIN}", platform)

    component = EntityComponent(_LOGGER, DOMAIN, hass)

    await component.async_setup(
        {DOMAIN: {"platform": PLATFORM_DOMAIN, "sensors": None}}
    )
    await hass.async_block_till_done()
    assert component_setup.called

    assert f"{PLATFORM_DOMAIN}.{DOMAIN}" in hass.config.components
    assert len(setup_called) == 1

    await async_setup_reload_service(hass, PLATFORM_DOMAIN, [DOMAIN])

    yaml_path = get_fixture_path("helpers/reload_configuration.yaml")
    with (
        patch.object(config, "YAML_CONFIG_FILE", yaml_path),
        patch.object(
            config,
            "async_process_component_config",
            return_value=config.IntegrationConfigInfo(None, []),
        ),
    ):
        await hass.services.async_call(
            PLATFORM_DOMAIN,
            SERVICE_RELOAD,
            {},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert len(setup_called) == 1


async def test_setup_reload_service_with_platform_that_provides_async_reset_platform(
    hass: HomeAssistant,
) -> None:
    """Test reload service setup with platform's own async_reset_platform."""
    component_setup = AsyncMock(return_value=True)

    setup_called = []
    async_reset_platform_called = []

    async def setup_platform(*args):
        setup_called.append(args)

    async def async_reset_platform(*args):
        async_reset_platform_called.append(args)

    mock_integration(hass, MockModule(DOMAIN, async_setup=component_setup))
    integration = await async_get_integration(hass, DOMAIN)
    integration.get_component().async_reset_platform = async_reset_platform

    mock_integration(hass, MockModule(PLATFORM_DOMAIN, dependencies=[DOMAIN]))

    platform = MockPlatform(async_setup_platform=setup_platform)
    mock_platform(hass, f"{PLATFORM_DOMAIN}.{DOMAIN}", platform)

    component = EntityComponent(_LOGGER, DOMAIN, hass)

    await component.async_setup({DOMAIN: {"platform": PLATFORM_DOMAIN, "name": "xyz"}})
    await hass.async_block_till_done()
    assert component_setup.called

    assert f"{PLATFORM_DOMAIN}.{DOMAIN}" in hass.config.components
    assert len(setup_called) == 1

    await async_setup_reload_service(hass, PLATFORM_DOMAIN, [DOMAIN])

    yaml_path = get_fixture_path("helpers/reload_configuration.yaml")
    with patch.object(config, "YAML_CONFIG_FILE", yaml_path):
        await hass.services.async_call(
            PLATFORM_DOMAIN,
            SERVICE_RELOAD,
            {},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert len(setup_called) == 1
    assert len(async_reset_platform_called) == 1


async def test_async_integration_yaml_config(hass: HomeAssistant) -> None:
    """Test loading yaml config for an integration."""
    mock_integration(hass, MockModule(DOMAIN))

    yaml_path = get_fixture_path(f"helpers/{DOMAIN}_configuration.yaml")
    with patch.object(config, "YAML_CONFIG_FILE", yaml_path):
        processed_config = await async_integration_yaml_config(hass, DOMAIN)
        assert processed_config == {DOMAIN: [{"name": "one"}, {"name": "two"}]}
        # Test fetching yaml config does not raise when
        # the raise_on_failure option is set
        processed_config = await async_integration_yaml_config(
            hass, DOMAIN, raise_on_failure=True
        )
        assert processed_config == {DOMAIN: [{"name": "one"}, {"name": "two"}]}


@pytest.mark.parametrize(
    ("packages", "error"),
    [
        pytest.param(
            "{test_package: {test_domain: []}}",
            "cannot be merged, expected a dict",
            id="invalid-integration",
        ),
        pytest.param(
            "{test_package: []}", "Invalid package definition", id="invalid-package"
        ),
        pytest.param("[]", "Invalid package configuration", id="invalid-packages"),
    ],
)
async def test_async_integration_yaml_config_package_errors(
    hass: HomeAssistant, tmp_path: Path, packages: str, error: str
) -> None:
    """Reject package errors only when strict package validation is requested."""
    mock_integration(hass, MockModule(DOMAIN))
    config_path = tmp_path / "configuration.yaml"
    config_path.write_text(
        f"homeassistant:\n  packages: {packages}\n{DOMAIN}: {{name: base}}\n",
        encoding="utf-8",
    )

    with patch.object(config, "YAML_CONFIG_FILE", str(config_path)):
        result = await async_integration_yaml_config(
            hass, DOMAIN, raise_on_failure=True
        )
        assert result[DOMAIN] == {"name": "base"}

        with pytest.raises(HomeAssistantError, match=error):
            await async_integration_yaml_config(
                hass, DOMAIN, raise_on_package_error=True
            )


@pytest.fixture(
    params=[
        pytest.param((depth, duplicate_first), id=f"depth-{depth}-{ordering}")
        for depth in (1, 2, 3)
        for duplicate_first, ordering in (
            (True, "duplicate-first"),
            (False, "duplicate-last"),
        )
    ]
)
def nested_package_duplicate(
    hass: HomeAssistant,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> dict[str, object]:
    """Write a package with a nested duplicate and a valid sibling."""
    depth, duplicate_first = request.param
    mock_integration(hass, MockModule(DOMAIN))
    config_path = tmp_path / "configuration.yaml"
    base = "{key: base}"
    duplicate = "{key: new, skipped: 1}"
    expected: dict[str, object] = {"key": "base"}
    for _ in range(depth):
        base = f"{{nested: {base}}}"
        duplicate = f"{{nested: {duplicate}}}"
        expected = {"nested": expected}

    siblings = (duplicate[1:-1], "other: {added: 2}")
    package = ", ".join(siblings if duplicate_first else reversed(siblings))
    config_path.write_text(
        f"homeassistant:\n  packages:\n    test_package:\n"
        f"      {DOMAIN}: {{{package}}}\n{DOMAIN}: {base}\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(config, "YAML_CONFIG_FILE", str(config_path))
    return {**expected, "other": {"added": 2}}


@pytest.mark.usefixtures("nested_package_duplicate")
async def test_async_integration_yaml_config_rejects_nested_package_duplicate(
    hass: HomeAssistant,
) -> None:
    """Reject a partially merged package in strict mode."""
    with pytest.raises(HomeAssistantError, match="duplicate key 'key'"):
        await async_integration_yaml_config(hass, DOMAIN, raise_on_package_error=True)


async def test_async_integration_yaml_config_logs_nested_package_duplicate(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    nested_package_duplicate: dict[str, object],
) -> None:
    """Log the duplicate while keeping the usable merge in default mode."""
    result = await async_integration_yaml_config(hass, DOMAIN, raise_on_failure=True)
    assert result[DOMAIN] == nested_package_duplicate
    assert "duplicate key 'key'" in caplog.text


async def test_async_integration_failing_yaml_config(hass: HomeAssistant) -> None:
    """Test reloading yaml config for an integration fails.

    In case an integration reloads its yaml configuration it should throw when
    the new config failed to load and raise_on_failure is set to True.
    """
    schema_without_name_attr = probatio.Schema({probatio.Required("some_option"): str})

    mock_integration(hass, MockModule(DOMAIN, config_schema=schema_without_name_attr))

    yaml_path = get_fixture_path(f"helpers/{DOMAIN}_configuration.yaml")
    with patch.object(config, "YAML_CONFIG_FILE", yaml_path):
        # Test fetching yaml config does not raise without raise_on_failure option
        processed_config = await async_integration_yaml_config(hass, DOMAIN)
        assert processed_config is None
        # Test fetching yaml config does not raise when
        # the raise_on_failure option is set
        with pytest.raises(ConfigValidationError):
            await async_integration_yaml_config(hass, DOMAIN, raise_on_failure=True)


async def test_async_integration_failing_on_reload(hass: HomeAssistant) -> None:
    """Test reloading yaml config for an integration fails with an other exception.

    In case an integration reloads its yaml configuration it should throw when
    the new config failed to load and raise_on_failure is set to True.
    """
    mock_integration(hass, MockModule(DOMAIN))

    yaml_path = get_fixture_path(f"helpers/{DOMAIN}_configuration.yaml")
    with (
        patch.object(config, "YAML_CONFIG_FILE", yaml_path),
        patch(
            "homeassistant.config.async_process_component_config",
            side_effect=HomeAssistantError(),
        ),
        pytest.raises(HomeAssistantError),
    ):
        # Test fetching yaml config does raise when the raise_on_failure option is set
        await async_integration_yaml_config(hass, DOMAIN, raise_on_failure=True)


async def test_async_integration_missing_yaml_config(hass: HomeAssistant) -> None:
    """Test loading missing yaml config for an integration."""
    mock_integration(hass, MockModule(DOMAIN))

    yaml_path = get_fixture_path("helpers/does_not_exist_configuration.yaml")
    with (
        pytest.raises(FileNotFoundError),
        patch.object(config, "YAML_CONFIG_FILE", yaml_path),
    ):
        await async_integration_yaml_config(hass, DOMAIN)
