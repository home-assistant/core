"""Utilities for the Huawei LTE integration."""

from contextlib import suppress
import re
from typing import Any
from urllib.parse import urlparse
import warnings

from huawei_lte_api.api.Sms import Message, merge_multipart_messages
from huawei_lte_api.enums.sms import TypeEnum
from huawei_lte_api.Session import GetResponseType
import requests
from urllib3.exceptions import InsecureRequestWarning

from homeassistant.helpers.device_registry import format_mac


def get_device_macs(
    device_info: GetResponseType, wlan_settings: GetResponseType
) -> list[str]:
    """Get list of device MAC addresses.

    :param device_info: the device.information structure for the device
    :param wlan_settings: the wlan.multi_basic_settings structure for the device
    """
    macs = [
        device_info.get(x)
        for x in ("MacAddress1", "MacAddress2", "WifiMacAddrWl0", "WifiMacAddrWl1")
    ]
    # Assume not supported when exception is thrown
    with suppress(Exception):
        macs.extend(x.get("WifiMac") for x in wlan_settings["Ssids"]["Ssid"])

    return sorted({format_mac(str(x)) for x in macs if x})


def non_verifying_requests_session(url: str) -> requests.Session:
    """Get requests.Session that does not verify HTTPS, filter warnings about it."""
    parsed_url = urlparse(url)
    assert parsed_url.hostname
    requests_session = requests.Session()
    requests_session.verify = False
    warnings.filterwarnings(
        "ignore",
        message=rf"^.*\b{re.escape(parsed_url.hostname)}\b",
        category=InsecureRequestWarning,
        module=r"^urllib3\.connectionpool$",
    )
    return requests_session


def is_multipart_sms(message: dict[str, Any]) -> bool:
    """Tell whether a router message is a part of a long SMS."""
    # The library would make up the current time for a missing date
    return message.get("SmsType") == str(TypeEnum.MULTIPART.value) and bool(
        (message.get("Date") or "").strip()
    )


def merge_sms_parts(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge the parts of long messages, adding the indexes of each in PartIndexes."""
    # Only parts are converted, the library raises on message types it does not know
    merged = merge_multipart_messages(
        Message.from_dict(message) for message in messages if is_multipart_sms(message)
    )
    pending = {index: message for message in merged for index in message.part_indexes}

    result = []
    for raw in messages:
        index = int(raw["Index"])
        if not is_multipart_sms(raw):
            result.append({**raw, "PartIndexes": [index]})
        elif message := pending.get(index):
            result.append({**message.to_dict(), "PartIndexes": message.part_indexes})
            for part_index in message.part_indexes:
                del pending[part_index]
    return result
