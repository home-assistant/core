"""Tests for reading the built-in ESP-Weaver profiles."""

from collections.abc import Generator
from pathlib import Path
import shutil
from unittest.mock import patch

import esp_weaver_profiles
import pytest

from homeassistant.components.esp_weaver.config_flow import CONF_PRODUCT, CONF_VENDOR
from homeassistant.components.esp_weaver.const import DOMAIN
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant


@pytest.fixture
def profile_dir(tmp_path: Path) -> Generator[Path]:
    """A profile directory with one good product among files that are not."""
    vendor = tmp_path / "espressif" / "classic"
    vendor.mkdir(parents=True)
    shutil.copy(
        esp_weaver_profiles.VENDORS_DIR / "espressif" / "classic" / "lightbulb.yaml",
        vendor,
    )
    (vendor / "broken.yaml").write_text("version: 1\nvendor: [", encoding="utf-8")
    (vendor / "codepage.yaml").write_bytes("vendor: caf\xe9".encode("latin-1"))
    (vendor / ".backup.yaml").write_text("", encoding="utf-8")
    with patch("esp_weaver_profiles.VENDORS_DIR", tmp_path):
        yield tmp_path


@pytest.mark.usefixtures("profile_dir")
async def test_unusable_profile_costs_only_itself(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that the products that can be read are still offered."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_VENDOR: "espressif"}
    )

    assert result["data_schema"] is not None
    options = result["data_schema"].schema[CONF_PRODUCT].config["options"]
    assert [option["value"] for option in options] == [
        "builtin:espressif/classic/lightbulb.yaml"
    ]
    assert "broken.yaml" in caplog.text
    assert "Profile espressif/classic/codepage.yaml is not UTF-8 encoded" in caplog.text
    assert ".backup.yaml" not in caplog.text
