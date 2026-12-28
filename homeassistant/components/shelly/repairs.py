"""Repairs flow for Shelly."""

from typing import TYPE_CHECKING, Any, override

from aioshelly.block_device import BlockDevice
from aioshelly.const import (
    FIRMWARE_PATTERN,
    MODEL_OUT_PLUG_S_G3,
    MODEL_PLUG_S_G3,
    RPC_GENERATIONS,
)
from aioshelly.exceptions import DeviceConnectionError, RpcCallError
from aioshelly.rpc_device import RpcDevice
from awesomeversion import AwesomeVersion
import probatio

from homeassistant.components.network import async_get_source_ip
from homeassistant.components.repairs import (
    ConfirmRepairFlow,
    RepairsFlow,
    RepairsFlowResult,
)
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, issue_registry as ir

from .const import (
    API_WS_URL,
    BLE_SCANNER_FIRMWARE_UNSUPPORTED_ISSUE_ID,
    BLE_SCANNER_MIN_FIRMWARE,
    BLU_TRV_MULTIPLE_GATEWAYS_ISSUE_ID,
    CONF_BLE_SCANNER_MODE,
    DEPRECATED_FIRMWARE_ISSUE_ID,
    DEPRECATED_FIRMWARES,
    DOMAIN,
    FIRMWARE_UNSUPPORTED_ISSUE_ID,
    IR_RAW_RECEIVE_DISABLED_ISSUE_ID,
    IR_RAW_RECEIVE_MIN_FIRMWARE,
    OPEN_WIFI_AP_ISSUE_ID,
    OUTBOUND_WEBSOCKET_INCORRECTLY_ENABLED_ISSUE_ID,
    RTSP_DISABLED_ISSUE_ID,
    BLEScannerMode,
)
from .utils import (
    format_ble_addr,
    get_coiot_port,
    get_device_entry_gen,
    get_rpc_key_id,
    get_rpc_key_instances,
)

if TYPE_CHECKING:
    from .coordinator import ShellyConfigEntry


@callback
def _async_create_firmware_issue(
    hass: HomeAssistant,
    entry: ShellyConfigEntry,
    issue_id: str,
    translation_key: str,
    translation_placeholders: dict[str, str],
    *,
    is_fixable: bool = True,
    is_persistent: bool = True,
    severity: ir.IssueSeverity = ir.IssueSeverity.WARNING,
) -> None:
    """Create an issue resolved by updating the device firmware."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=is_fixable,
        is_persistent=is_persistent,
        severity=severity,
        translation_key=translation_key,
        translation_placeholders=translation_placeholders,
        data={"entry_id": entry.entry_id},
        config_entry_id=entry.entry_id,
    )


@callback
def async_create_issue_unsupported_firmware(
    hass: HomeAssistant, entry: ShellyConfigEntry, is_fixable: bool = False
) -> None:
    """Create a repair issue if the device runs an unsupported firmware."""
    _async_create_firmware_issue(
        hass,
        entry,
        FIRMWARE_UNSUPPORTED_ISSUE_ID.format(unique=entry.unique_id),
        "unsupported_firmware_fixable" if is_fixable else "unsupported_firmware",
        {"device_name": entry.title, "ip_address": entry.data[CONF_HOST]},
        is_fixable=is_fixable,
        is_persistent=False,
        severity=ir.IssueSeverity.ERROR,
    )


@callback
def async_manage_ble_scanner_firmware_unsupported_issue(
    hass: HomeAssistant,
    entry: ShellyConfigEntry,
) -> None:
    """Manage the BLE scanner firmware unsupported issue."""
    issue_id = BLE_SCANNER_FIRMWARE_UNSUPPORTED_ISSUE_ID.format(unique=entry.unique_id)

    if TYPE_CHECKING:
        assert entry.runtime_data.rpc is not None

    device = entry.runtime_data.rpc.device
    supports_scripts = entry.runtime_data.rpc_supports_scripts

    if supports_scripts and device.model not in (MODEL_PLUG_S_G3, MODEL_OUT_PLUG_S_G3):
        firmware = AwesomeVersion(device.shelly["ver"])
        if firmware < BLE_SCANNER_MIN_FIRMWARE and entry.options.get(
            CONF_BLE_SCANNER_MODE
        ) in (BLEScannerMode.ACTIVE, BLEScannerMode.AUTO):
            _async_create_firmware_issue(
                hass,
                entry,
                issue_id,
                "ble_scanner_firmware_unsupported",
                {
                    "device_name": device.name,
                    "ip_address": device.ip_address,
                    "firmware": firmware,
                },
            )
            return

    ir.async_delete_issue(hass, DOMAIN, issue_id)


@callback
def async_manage_deprecated_firmware_issue(
    hass: HomeAssistant,
    entry: ShellyConfigEntry,
) -> None:
    """Manage deprecated firmware issue."""
    issue_id = DEPRECATED_FIRMWARE_ISSUE_ID.format(unique=entry.unique_id)

    if TYPE_CHECKING:
        assert entry.runtime_data.rpc is not None

    device = entry.runtime_data.rpc.device
    model = entry.data["model"]

    if model in DEPRECATED_FIRMWARES:
        min_firmware = DEPRECATED_FIRMWARES[model]["min_firmware"]
        ha_version = DEPRECATED_FIRMWARES[model]["ha_version"]

        firmware = AwesomeVersion(device.shelly["ver"])
        if firmware < min_firmware:
            _async_create_firmware_issue(
                hass,
                entry,
                issue_id,
                "deprecated_firmware",
                {
                    "device_name": device.name,
                    "ip_address": device.ip_address,
                    "firmware": firmware,
                    "ha_version": ha_version,
                },
            )
            return

    ir.async_delete_issue(hass, DOMAIN, issue_id)


@callback
def async_manage_outbound_websocket_incorrectly_enabled_issue(
    hass: HomeAssistant,
    entry: ShellyConfigEntry,
) -> None:
    """Manage the Outbound WebSocket incorrectly enabled issue."""
    issue_id = OUTBOUND_WEBSOCKET_INCORRECTLY_ENABLED_ISSUE_ID.format(
        unique=entry.unique_id
    )

    if TYPE_CHECKING:
        assert entry.runtime_data.rpc is not None

    device = entry.runtime_data.rpc.device

    if not device.initialized:
        return

    if (
        (ws_config := device.config.get("ws"))
        and ws_config["enable"]
        and (ws_config["server"] or "").endswith(API_WS_URL)
    ):
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=True,
            is_persistent=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key="outbound_websocket_incorrectly_enabled",
            translation_placeholders={
                "device_name": device.name,
                "ip_address": device.ip_address,
            },
            data={"entry_id": entry.entry_id},
            config_entry_id=entry.entry_id,
        )
        return

    ir.async_delete_issue(hass, DOMAIN, issue_id)


@callback
def async_manage_open_wifi_ap_issue(
    hass: HomeAssistant,
    entry: ShellyConfigEntry,
) -> None:
    """Manage the open WiFi AP issue."""
    issue_id = OPEN_WIFI_AP_ISSUE_ID.format(unique=entry.unique_id)

    if TYPE_CHECKING:
        assert entry.runtime_data.rpc is not None

    device = entry.runtime_data.rpc.device

    if not device.initialized:
        return

    # Check if WiFi AP is enabled and is open (no password)
    if (
        (wifi_config := device.config.get("wifi"))
        and (ap_config := wifi_config.get("ap"))
        and ap_config.get("enable")
        and ap_config.get("is_open")
    ):
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=True,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="open_wifi_ap",
            translation_placeholders={
                "device_name": device.name,
                "ip_address": device.ip_address,
            },
            data={"entry_id": entry.entry_id},
            config_entry_id=entry.entry_id,
        )
        return

    ir.async_delete_issue(hass, DOMAIN, issue_id)


@callback
def async_manage_rtsp_disabled_issue(
    hass: HomeAssistant,
    entry: ShellyConfigEntry,
) -> None:
    """Manage the RTSP disabled issue."""
    issue_id = RTSP_DISABLED_ISSUE_ID.format(unique=entry.unique_id)

    if TYPE_CHECKING:
        assert entry.runtime_data.rpc is not None

    device = entry.runtime_data.rpc.device

    if not device.initialized:
        return

    camera_keys = get_rpc_key_instances(device.status, "camera")
    if not camera_keys:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return

    disabled = [
        key
        for key in camera_keys
        if key in device.config and not device.config[key]["rtsp"]["enable"]
    ]

    if disabled:
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=True,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="rtsp_disabled",
            translation_placeholders={
                "device_name": device.name,
                "ip_address": device.ip_address,
            },
            data={"entry_id": entry.entry_id},
            config_entry_id=entry.entry_id,
        )
        return

    ir.async_delete_issue(hass, DOMAIN, issue_id)


@callback
def async_manage_ir_raw_receive_disabled_issue(
    hass: HomeAssistant,
    entry: ShellyConfigEntry,
) -> None:
    """Manage the infrared RAW receive disabled issue."""
    issue_id = IR_RAW_RECEIVE_DISABLED_ISSUE_ID.format(unique=entry.unique_id)

    if TYPE_CHECKING:
        assert entry.runtime_data.rpc is not None

    device = entry.runtime_data.rpc.device

    if not device.initialized:
        return

    firmware = FIRMWARE_PATTERN.search(device.firmware_version)

    if (
        firmware is not None
        and int(firmware[0]) >= IR_RAW_RECEIVE_MIN_FIRMWARE
        and "ir" in device.status
        and (ir_config := device.config.get("ir")) is not None
        and not ir_config.get("raw_receive")
    ):
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=True,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="ir_raw_receive_disabled",
            translation_placeholders={
                "device_name": device.name,
                "ip_address": device.ip_address,
            },
            data={"entry_id": entry.entry_id},
            config_entry_id=entry.entry_id,
        )
        return

    ir.async_delete_issue(hass, DOMAIN, issue_id)


class ShellyBlockRepairsFlow(RepairsFlow):
    """Handler for an issue fixing flow."""

    def __init__(self, device: BlockDevice) -> None:
        """Initialize."""
        self._device = device


class CoiotConfigureFlow(ShellyBlockRepairsFlow):
    """Handler for fixing CoIoT configuration flow."""

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of a fix flow."""
        issue_registry = ir.async_get(self.hass)
        description_placeholders = None
        if issue := issue_registry.async_get_issue(DOMAIN, self.issue_id):
            description_placeholders = issue.translation_placeholders

        return self.async_show_menu(
            step_id="init",
            menu_options=["confirm", "ignore"],
            description_placeholders=description_placeholders,
        )

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the confirm step of a fix flow."""
        coiot_addr = await async_get_source_ip(self.hass, self._device.ip_address)
        coiot_port = get_coiot_port(self.hass)
        try:
            await self._device.configure_coiot_protocol(coiot_addr, coiot_port)
            await self._device.trigger_reboot()
        except DeviceConnectionError:
            return self.async_abort(reason="cannot_connect")

        return self.async_create_entry(title="", data={})

    async def async_step_ignore(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the ignore step of a fix flow."""
        ir.async_ignore_issue(self.hass, DOMAIN, self.issue_id, True)
        return self.async_abort(reason="issue_ignored")


class ShellyConfirmRepairsFlow(RepairsFlow):
    """Handler for an issue fixing flow with a confirm step."""

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of a fix flow."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the confirm step of a fix flow."""
        if user_input is not None:
            return await self._async_step_confirm()

        issue_registry = ir.async_get(self.hass)
        description_placeholders = None
        if issue := issue_registry.async_get_issue(self.handler, self.issue_id):
            description_placeholders = issue.translation_placeholders

        return self.async_show_form(
            step_id="confirm",
            data_schema=probatio.Schema({}),
            description_placeholders=description_placeholders,
        )

    async def _async_step_confirm(self) -> RepairsFlowResult:
        """Handle the confirm step of a fix flow."""
        raise NotImplementedError


class ShellyRpcRepairsFlow(ShellyConfirmRepairsFlow):
    """Handler for an issue fixing flow."""

    def __init__(self, device: RpcDevice) -> None:
        """Initialize."""
        self._device = device


class FirmwareUpdateFlow(ShellyConfirmRepairsFlow):
    """Handler for Firmware Update flow."""

    def __init__(self, device: BlockDevice | RpcDevice) -> None:
        """Initialize."""
        self._device = device

    @override
    async def _async_step_confirm(self) -> RepairsFlowResult:
        """Handle the confirm step of a fix flow."""
        return await self.async_step_update_firmware()

    async def async_step_update_firmware(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the confirm step of a fix flow."""
        if not self._update_available():
            return self.async_abort(reason="update_not_available")
        try:
            await self._device.trigger_ota_update()
        except DeviceConnectionError, RpcCallError:
            return self.async_abort(reason="cannot_connect")

        return self.async_create_entry(title="", data={})

    def _update_available(self) -> bool:
        """Return if the device offers a firmware update."""
        return bool(self._device.status["sys"]["available_updates"])


class BlockFirmwareUpdateFlow(FirmwareUpdateFlow):
    """Handler for block device Firmware Update flow."""

    @override
    def _update_available(self) -> bool:
        """Return if the device offers a firmware update."""
        return bool(self._device.status["update"]["has_update"])


class DisableOutboundWebSocketFlow(ShellyRpcRepairsFlow):
    """Handler for Disable Outbound WebSocket flow."""

    @override
    async def _async_step_confirm(self) -> RepairsFlowResult:
        """Handle the confirm step of a fix flow."""
        return await self.async_step_disable_outbound_websocket()

    async def async_step_disable_outbound_websocket(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the confirm step of a fix flow."""
        try:
            result = await self._device.ws_setconfig(
                False, self._device.config["ws"]["server"]
            )
            if result["restart_required"]:
                await self._device.trigger_reboot()
        except DeviceConnectionError, RpcCallError:
            return self.async_abort(reason="cannot_connect")

        return self.async_create_entry(title="", data={})


class ShellyRpcMenuRepairsFlow(RepairsFlow):
    """Handler for an issue fixing flow with confirm and ignore menu."""

    def __init__(self, device: RpcDevice) -> None:
        """Initialize."""
        self._device = device

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step of a fix flow."""
        issue_registry = ir.async_get(self.hass)
        description_placeholders = None
        if issue := issue_registry.async_get_issue(DOMAIN, self.issue_id):
            description_placeholders = issue.translation_placeholders

        return self.async_show_menu(
            step_id="init",
            menu_options=["confirm", "ignore"],
            description_placeholders=description_placeholders,
        )

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the confirm step of a fix flow."""
        try:
            await self._async_apply()
        except DeviceConnectionError, RpcCallError:
            return self.async_abort(reason="cannot_connect")

        return self.async_create_entry(title="", data={})

    async def async_step_ignore(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Handle the ignore step of a fix flow."""
        ir.async_ignore_issue(self.hass, DOMAIN, self.issue_id, True)
        return self.async_abort(reason="issue_ignored")

    async def _async_apply(self) -> None:
        """Apply the fix on the device."""
        raise NotImplementedError


class DisableOpenWiFiApFlow(ShellyRpcMenuRepairsFlow):
    """Handler for Disable Open WiFi AP flow."""

    @override
    async def _async_apply(self) -> None:
        """Apply the fix on the device."""
        result = await self._device.wifi_setconfig(ap_enable=False)
        if result.get("restart_required"):
            await self._device.trigger_reboot()


class EnableRtspFlow(ShellyRpcMenuRepairsFlow):
    """Handler for Enable RTSP flow."""

    @override
    async def _async_apply(self) -> None:
        """Apply the fix on the device."""
        for key in get_rpc_key_instances(self._device.status, "camera"):
            if (
                key in self._device.config
                and not self._device.config[key]["rtsp"]["enable"]
            ):
                await self._device.set_camera_rtsp(get_rpc_key_id(key), True)


class EnableIrRawReceiveFlow(ShellyRpcMenuRepairsFlow):
    """Handler for Enable infrared RAW receive flow."""

    @override
    async def _async_apply(self) -> None:
        """Apply the fix on the device."""
        await self._device.ir_set_raw_receive(True)


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, str] | None
) -> RepairsFlow:
    """Create flow."""
    if TYPE_CHECKING:
        assert isinstance(data, dict)

    entry_id = data["entry_id"]
    entry = hass.config_entries.async_get_entry(entry_id)

    if TYPE_CHECKING:
        assert entry is not None

    if get_device_entry_gen(entry) in RPC_GENERATIONS:
        device = entry.runtime_data.rpc.device
    else:
        device = entry.runtime_data.block.device

    if "coiot_unconfigured" in issue_id:
        return CoiotConfigureFlow(device)

    # Also matches ble_scanner_firmware_unsupported
    if "firmware_unsupported" in issue_id or "deprecated_firmware" in issue_id:
        if isinstance(device, BlockDevice):
            return BlockFirmwareUpdateFlow(device)
        return FirmwareUpdateFlow(device)

    if "outbound_websocket_incorrectly_enabled" in issue_id:
        return DisableOutboundWebSocketFlow(device)

    if "open_wifi_ap" in issue_id:
        return DisableOpenWiFiApFlow(device)

    if "rtsp_disabled" in issue_id:
        return EnableRtspFlow(device)

    if "ir_raw_receive_disabled" in issue_id:
        return EnableIrRawReceiveFlow(device)

    return ConfirmRepairFlow()


@callback
def async_manage_blu_trv_multiple_gateways_issues(
    hass: HomeAssistant,
    entry: ShellyConfigEntry,
    config: dict[str, Any],
    blockers: dict[str, set[str]],
) -> None:
    """Manage the issues of BLU TRVs handled by another gateway."""
    dev_reg = dr.async_get(hass)
    issue_ids = set()
    for key, device_ids in blockers.items():
        addr = config[key]["addr"]
        blocking_device = dev_reg.async_get(min(device_ids))
        if TYPE_CHECKING:
            assert blocking_device is not None
            assert blocking_device.config_entry_id is not None
        other_entry = hass.config_entries.async_get_entry(
            blocking_device.config_entry_id
        )
        if TYPE_CHECKING:
            assert other_entry is not None
        issue_id = BLU_TRV_MULTIPLE_GATEWAYS_ISSUE_ID.format(
            unique=entry.unique_id, addr=format_ble_addr(addr)
        )
        issue_ids.add(issue_id)
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="blu_trv_multiple_gateways",
            translation_placeholders={
                "trv_name": config[key]["name"]
                or f"shellyblutrv-{addr.replace(':', '')}",
                "gateway_name": entry.title,
                "other_gateway_name": other_entry.title,
            },
            config_entry_id=entry.entry_id,
        )

    prefix = BLU_TRV_MULTIPLE_GATEWAYS_ISSUE_ID.format(unique=entry.unique_id, addr="")
    for domain, issue_id in list(ir.async_get(hass).issues):
        if (
            domain == DOMAIN
            and issue_id.startswith(prefix)
            and issue_id not in issue_ids
        ):
            ir.async_delete_issue(hass, DOMAIN, issue_id)
