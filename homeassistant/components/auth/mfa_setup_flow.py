"""Helpers to setup multi-factor auth module."""

import logging
from typing import TYPE_CHECKING, Any, override

import probatio

from homeassistant import data_entry_flow
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowContext
from homeassistant.helpers import config_validation as cv
from homeassistant.util.hass_dict import HassKey

from .impersonation import async_is_restricted_session

DATA_SETUP_FLOW_MGR: HassKey[MfaFlowManager] = HassKey("auth_mfa_setup_flow_manager")

_LOGGER = logging.getLogger(__name__)


class MfaFlowContext(FlowContext, total=False):
    """Typed context dict for MFA setup flow."""

    user_id: str


class MfaFlowManager(data_entry_flow.FlowManager):
    """Manage multi factor authentication flows."""

    @override
    async def async_create_flow(  # type: ignore[override]
        self,
        handler_key: str,
        *,
        context: MfaFlowContext | None,
        data: dict[str, Any] | None,
    ) -> data_entry_flow.FlowHandler:
        """Create a setup flow. handler is a mfa module."""
        mfa_module = self.hass.auth.get_auth_mfa_module(handler_key)
        if mfa_module is None:
            raise ValueError(f"Mfa module {handler_key} is not found")

        if TYPE_CHECKING:
            assert context is not None
        return await mfa_module.async_setup_flow(context["user_id"])

    @override
    async def async_finish_flow(
        self, flow: data_entry_flow.FlowHandler, result: data_entry_flow.FlowResult
    ) -> data_entry_flow.FlowResult:
        """Complete an mfa setup flow.

        This method is called when a flow step returns FlowResultType.ABORT or
        FlowResultType.CREATE_ENTRY.
        """
        _LOGGER.debug("flow_result: %s", result)
        return result


@callback
def async_setup(hass: HomeAssistant) -> None:
    """Init mfa setup flow manager."""
    hass.data[DATA_SETUP_FLOW_MGR] = MfaFlowManager(hass)

    websocket_api.async_register_command(hass, websocket_setup_mfa)
    websocket_api.async_register_command(hass, websocket_depose_mfa)


@callback
@websocket_api.websocket_command(
    probatio.All(
        probatio.Schema(
            {
                probatio.Required("type"): "auth/setup_mfa",
                probatio.Exclusive("mfa_module_id", "module_or_flow_id"): str,
                probatio.Exclusive("flow_id", "module_or_flow_id"): str,
                probatio.Optional("user_input"): object,
            }
        ),
        probatio.AtLeastOne("mfa_module_id", "flow_id"),
    )
)
@websocket_api.ws_require_user(allow_system_user=False)
def websocket_setup_mfa(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Return a setup flow for mfa auth module."""
    if async_is_restricted_session(hass, connection.refresh_token_id):
        connection.send_error(
            msg["id"],
            websocket_api.ERR_UNAUTHORIZED,
            "Unable to change multi-factor authentication while impersonating",
        )
        return

    async def async_setup_flow(msg: dict[str, Any]) -> None:
        """Return a setup flow for mfa auth module."""
        flow_manager = hass.data[DATA_SETUP_FLOW_MGR]

        if (flow_id := msg.get("flow_id")) is not None:
            result = await flow_manager.async_configure(flow_id, msg.get("user_input"))
            connection.send_message(
                websocket_api.result_message(msg["id"], _prepare_result_json(result))
            )
            return

        mfa_module_id = msg["mfa_module_id"]
        if hass.auth.get_auth_mfa_module(mfa_module_id) is None:
            connection.send_message(
                websocket_api.error_message(
                    msg["id"], "no_module", f"MFA module {mfa_module_id} is not found"
                )
            )
            return

        result = await flow_manager.async_init(
            mfa_module_id, context=MfaFlowContext(user_id=connection.user.id)
        )

        connection.send_message(
            websocket_api.result_message(msg["id"], _prepare_result_json(result))
        )

    hass.async_create_task(async_setup_flow(msg))


@callback
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "auth/depose_mfa",
        probatio.Required("mfa_module_id"): str,
    }
)
@websocket_api.ws_require_user(allow_system_user=False)
def websocket_depose_mfa(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Remove user from mfa module."""
    if async_is_restricted_session(hass, connection.refresh_token_id):
        connection.send_error(
            msg["id"],
            websocket_api.ERR_UNAUTHORIZED,
            "Unable to change multi-factor authentication while impersonating",
        )
        return

    async def async_depose(msg: dict[str, Any]) -> None:
        """Remove user from mfa auth module."""
        mfa_module_id = msg["mfa_module_id"]
        try:
            await hass.auth.async_disable_user_mfa(
                connection.user, msg["mfa_module_id"]
            )
        except ValueError as err:
            connection.send_message(
                websocket_api.error_message(
                    msg["id"],
                    "disable_failed",
                    f"Cannot disable MFA Module {mfa_module_id}: {err}",
                )
            )
            return

        connection.send_message(websocket_api.result_message(msg["id"], "done"))

    hass.async_create_task(async_depose(msg))


def _prepare_result_json(result: data_entry_flow.FlowResult) -> dict[str, Any]:
    """Convert result to JSON serializable dict."""
    if result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY:
        return dict(result)
    if result["type"] is not data_entry_flow.FlowResultType.FORM:
        return result  # type: ignore[return-value]

    data = dict(result)
    if (schema := result["data_schema"]) is None:
        data["data_schema"] = []
    else:
        data["data_schema"] = probatio.to_field_list(
            schema, custom_serializer=cv.custom_serializer
        )

    return data
