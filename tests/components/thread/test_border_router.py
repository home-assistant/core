"""Test the Thread border router interface."""

from typing import override
from unittest.mock import AsyncMock

import pytest
from python_otbr_api import tlv_parser
from python_otbr_api.tlv_parser import MeshcopTLVType

from homeassistant.components.thread import (
    BorderRouterFeature,
    ThreadBorderRouter,
    async_change_channel,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from . import DATASET_1


async def test_change_channel(hass: HomeAssistant) -> None:
    """Test the pending dataset of a channel change."""
    border_router = AsyncMock(spec=ThreadBorderRouter)
    border_router.async_get_active_dataset_tlvs.return_value = bytes.fromhex(DATASET_1)

    await async_change_channel(hass, border_router, 20, 300000)

    border_router.async_set_pending_dataset_tlvs.assert_awaited_once()
    pending_tlvs = border_router.async_set_pending_dataset_tlvs.await_args.args[0]
    pending = {
        tag: str(item) for tag, item in tlv_parser.parse_tlv(pending_tlvs.hex()).items()
    }
    active = {tag: str(item) for tag, item in tlv_parser.parse_tlv(DATASET_1).items()}
    # Only the channel changes, with timestamps one second ahead of the active one
    assert pending == active | {
        MeshcopTLVType.ACTIVETIMESTAMP: "0000000000020000",
        MeshcopTLVType.CHANNEL: "000014",
        MeshcopTLVType.DELAYTIMER: "000493e0",
        MeshcopTLVType.PENDINGTIMESTAMP: "0000000000020000",
    }


@pytest.mark.parametrize(
    ("active_dataset", "translation_key"),
    [
        pytest.param(None, "border_router_has_no_dataset", id="no_dataset"),
        pytest.param(b"", "border_router_has_no_dataset", id="empty_dataset"),
        pytest.param(
            b"\x0e\x08", "border_router_dataset_invalid", id="invalid_dataset"
        ),
    ],
)
async def test_change_channel_no_usable_dataset(
    hass: HomeAssistant, active_dataset: bytes | None, translation_key: str
) -> None:
    """Test nothing is written if the border router has no dataset to change."""
    border_router = AsyncMock(spec=ThreadBorderRouter)
    border_router.async_get_active_dataset_tlvs.return_value = active_dataset

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_change_channel(hass, border_router, 20, 300000)

    assert exc_info.value.translation_key == translation_key
    border_router.async_set_pending_dataset_tlvs.assert_not_awaited()


class ReadOnlyBorderRouter(ThreadBorderRouter):
    """A border router which implements no more than it has to."""

    @override
    async def async_get_supported_features(self) -> BorderRouterFeature:
        return BorderRouterFeature(0)

    @override
    async def async_get_border_agent_id(self) -> bytes:
        raise NotImplementedError

    @override
    async def async_get_extended_address(self) -> bytes | None:
        raise NotImplementedError

    @override
    async def async_get_active_dataset_tlvs(self) -> bytes | None:
        raise NotImplementedError

    @override
    async def async_set_pending_dataset_tlvs(self, dataset: bytes) -> None:
        raise NotImplementedError

    @override
    async def async_validate_active_dataset_tlvs(self, dataset: bytes) -> None:
        raise NotImplementedError

    @override
    async def async_set_active_dataset_tlvs(self, dataset: bytes) -> None:
        raise NotImplementedError


async def test_reset_unsupported() -> None:
    """Test a border router can't be reset unless its backend implements it."""
    with pytest.raises(HomeAssistantError) as exc_info:
        await ReadOnlyBorderRouter().async_reset()

    assert exc_info.value.translation_key == "border_router_reset_unsupported"
