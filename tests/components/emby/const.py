"""Constants for the Emby tests."""

from homeassistant.const import CONF_API_KEY, CONF_HOST, CONF_PORT, CONF_SSL

ENTRY_ID = "01KCEMBY0000000000000000AB"
SERVER_ID = "4b9c6e1f2a8d4e7c9b3a5f6d8e0c1a2b"
SERVER_NAME = "Media server"

USER_INPUT = {
    CONF_HOST: "192.168.1.10",
    CONF_PORT: 8096,
    CONF_SSL: False,
    CONF_API_KEY: "test-api-key",
}

SERVER_INFO = {"Id": SERVER_ID, "ServerName": SERVER_NAME, "Version": "4.9.1.80"}
