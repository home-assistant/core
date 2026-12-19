"""Test constants."""

from pytest_homeassistant.common import (
    load_json_array_fixture,
    load_json_object_fixture,
)

MOCK_HOST = "myrouter.freeboxos.fr"
MOCK_PORT = 1234
MOCK_REGISTRATION_NAME = "my-home-assistant"

# router
DATA_SYSTEM_GET_CONFIG = load_json_object_fixture("freebox/system_get_config.json")

# sensors
DATA_CONNECTION_GET_STATUS = load_json_object_fixture(
    "freebox/connection_get_status.json"
)

DATA_CALL_GET_CALLS_LOG = load_json_array_fixture("freebox/call_get_calls_log.json")

DATA_STORAGE_GET_DISKS = load_json_array_fixture("freebox/storage_get_disks.json")

DATA_STORAGE_GET_RAIDS = load_json_array_fixture("freebox/storage_get_raids.json")

DATA_SWITCH_GET_STATUS = load_json_array_fixture("freebox/switch_get_status.json")

DATA_SWITCH_GET_PORT_STATS = load_json_object_fixture(
    "freebox/switch_get_port_stats.json"
)

# switch
DATA_WIFI_GET_GLOBAL_CONFIG = load_json_object_fixture(
    "freebox/wifi_get_global_config.json"
)

# device_tracker
DATA_WIFI_GET_BSS = load_json_array_fixture("freebox/wifi_get_bss.json")

DATA_LAN_GET_INTERFACES = load_json_array_fixture("freebox/lan_get_interfaces.json")
DATA_LAN_GET_HOSTS_LIST = load_json_array_fixture("freebox/lan_get_hosts_list.json")
DATA_LAN_GET_HOSTS_LIST_GUEST = load_json_array_fixture(
    "freebox/lan_get_hosts_list_guest.json"
)
DATA_LAN_GET_HOSTS_LIST_MODE_BRIDGE = load_json_object_fixture(
    "freebox/lan_get_hosts_list_bridge.json"
)

# Home
# ALL
DATA_HOME_GET_NODES = load_json_array_fixture("freebox/home_get_nodes.json")

# Home
# PIR node id 26, endpoint id 6
DATA_HOME_PIR_GET_VALUE = load_json_object_fixture("freebox/home_pir_get_value.json")

# Home
# ALARM node id 7, endpoint id 11
DATA_HOME_ALARM_GET_VALUE = load_json_object_fixture(
    "freebox/home_alarm_get_value.json"
)

# Home
# Set a node value with success
DATA_HOME_SET_VALUE = load_json_object_fixture("freebox/home_set_value.json")

# Home
# SHUTTER node id 150/151, endpoint id 4
DATA_HOME_SHUTTER_GET_VALUE = load_json_object_fixture(
    "freebox/home_shutter_get_value.json"
)
