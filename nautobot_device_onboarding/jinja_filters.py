"""Filters for Jinja2 PostProcessing."""

import logging
from itertools import chain

from django_jinja import library
from nautobot.apps.choices import InterfaceModeChoices
from netutils.bandwidth import name_to_bits
from netutils.ip import is_ip
from netutils.vlan import vlanconfig_to_list

from nautobot_device_onboarding.constants import INTERFACE_TYPE_MAP_STATIC

# https://docs.nautobot.com/projects/core/en/stable/development/apps/api/platform-features/jinja2-filters/

logger = logging.getLogger(__name__)


@library.filter
def map_interface_type(interface_type):
    """Map interface type to a Nautobot type."""
    return INTERFACE_TYPE_MAP_STATIC.get(interface_type, "other")


@library.filter
def extract_prefix(network):
    """Extract the prefix length from the IP/Prefix. E.g 192.168.1.1/24."""
    return network.split("/")[-1]


@library.filter
def interface_status_to_bool(status):
    """Take links or admin status and change to boolean."""
    return "up" in status.lower()

@library.filter
def cisco_interface_status_to_bool(status):
    """
    Take links or admin status and change to boolean.
    
    administratively down -> False
    down -> True
    up -> True
    """
    return "admin" not in status.lower()

@library.filter
def nxos_switchport_mode_to_nautobot_interface_mode(interface_object):
    """Convert the switchport mode from the "show interface switchport" command output to a Nautobot interface mode."""
    if isinstance(interface_object, (list, set)):
        if len(interface_object) == 0:
            # Interface not present in "show interface switchport". Return blank
            return ""
        interface_object = interface_object[0]

    mode = interface_object.get("mode", "")
    trunking_vlans = interface_object.get("trunking_vlans", "")

    if mode in ("trunk", "bridged"):
        if trunking_vlans == "1-4094":
            return InterfaceModeChoices.MODE_TAGGED_ALL
        return InterfaceModeChoices.MODE_TAGGED

    if mode == "access":
        return InterfaceModeChoices.MODE_ACCESS

    return ""


@library.filter
def key_exist_or_default(dict_obj, key):
    """Take a dict with a key and if its not truthy return a default."""
    if not dict_obj.get(key):
        return {}
    return dict_obj


@library.filter
def flatten_list_of_dict_from_value(list_of_dicts, value):
    """Takes a list of dictionaries with a value and flattens it."""
    flat_data = {list(item.keys())[0]: item[list(item.keys())[0]][value] for item in list_of_dicts}
    return flat_data


@library.filter
def flatten_dict_from_value(main_dict, wanted_value):
    """Takes a dictionary of dictionaries with a value and flattens it."""
    return {k: v[wanted_value] for k, v in main_dict.items()}


@library.filter
def get_entry_from_dict(dict_obj, key):
    """Take a dict with a key and return its object."""
    return dict_obj.get(key, "")


def _interface_mode_logic(dict_item):  # pylint: disable=too-many-return-statements
    """Helper for interface_mode_logic to make it more DRY."""
    if dict_item.get("admin_mode"):
        if "access" in dict_item["admin_mode"].lower():
            return "access"
        if dict_item["admin_mode"] == "trunk" and dict_item["trunking_vlans"] in ["ALL", "1-4094", ["ALL"], ["1-4094"]]:
            return "tagged-all"
        if dict_item["admin_mode"] == "trunk":
            return "tagged"
        if "dynamic" in dict_item["admin_mode"]:
            if "access" in dict_item["mode"]:
                return "access"
            if dict_item["mode"] in ["trunk", "down"] and dict_item["trunking_vlans"] in [
                "ALL",
                "1-4094",
                ["ALL"],
                ["1-4094"],
            ]:
                return "tagged-all"
            if dict_item["mode"] == "trunk":
                return "tagged"
    return ""


@library.filter
def interface_mode_logic(item):  # pylint: disable=too-many-return-statements
    """Logic to translate network modes to nautobot mode."""
    if isinstance(item, dict):
        return _interface_mode_logic(item)
    if len(item) == 1:
        return _interface_mode_logic(item[0])
    return item


@library.filter
def get_vlan_data(item, vlan_mapping, tag_type):  # pylint: disable=too-many-return-statements
    """Get vlan information from an item."""
    current_item = item
    # If for some reason the vlan mapping does not come back, skip adding vlans.
    if isinstance(vlan_mapping, list):
        logger.debug(f"Unable to format, vlan dict not returned: vlan_mapping {vlan_mapping}")
        return []
    if isinstance(item, list) and len(item) == 1:
        current_item = item[0]
    int_mode = interface_mode_logic(item)
    if int_mode == "tagged-all" and tag_type == "tagged":
        return []
    if int_mode == "tagged-all" and tag_type == "untagged":
        return [
            {
                "id": current_item["native_vlan"],
                "name": vlan_mapping.get(
                    str(current_item["native_vlan"]), f"VLAN{str(current_item['native_vlan']).zfill(4)}"
                ),
            }
        ]
    if current_item and int_mode:
        if tag_type == "untagged":
            if int_mode == "access":
                if current_item.get("access_vlan"):
                    return [
                        {
                            "id": current_item["access_vlan"],
                            "name": vlan_mapping.get(
                                str(current_item["access_vlan"]), f"VLAN{str(current_item['access_vlan']).zfill(4)}"
                            ),
                        }
                    ]
            vid = current_item["native_vlan"]
            if not vid:
                vid = "1"
            return [
                {
                    "id": vid,
                    "name": vlan_mapping.get(str(vid), f"VLAN{str(vid).zfill(4)}"),
                }
            ]
        if tag_type == "tagged":
            if int_mode == "access":
                return []
            if not isinstance(current_item["trunking_vlans"], list):
                trunk_vlans = [current_item["trunking_vlans"]]
            else:
                trunk_vlans = current_item["trunking_vlans"]
            if any(isinstance(v, str) and v.lower() == "none" for v in trunk_vlans):
                return []
            allowed_vids = chain.from_iterable(vlanconfig_to_list(vlan_stanza) for vlan_stanza in trunk_vlans)
            # A trunk's allowed range (e.g. "1-1000") can include VLANs that don't exist on the device.
            # When the device's VLAN database is known, only keep VLANs that actually exist on it.
            if isinstance(vlan_mapping, dict) and vlan_mapping:
                return [
                    {"id": str(vid), "name": vlan_mapping[str(vid)]} for vid in allowed_vids if str(vid) in vlan_mapping
                ]
            return [{"id": str(vid), "name": f"VLAN{str(vid).zfill(4)}"} for vid in allowed_vids]
    return []


@library.filter
def parse_junos_ip_address(item):
    """Parse Junos IP and destination prefix.

    Example:
    >>> [{'prefix_length': [], 'ip_address': []}]
    >>> [{'prefix_length': ['10.65.229.106/31'], 'ip_address': ['10.65.229.106']}]
    >>> [{'prefix_length': ['10.65.133.0/29', '10.65.133.0/29'], 'ip_address': ['10.65.133.1', '10.65.133.3']}]
    >>> [{'prefix_length': None, 'ip_address': None}]
    """
    if isinstance(item, list) and len(item) > 0:
        if item[0]["prefix_length"] and item[0]["ip_address"]:
            result = []
            for i in range(len(item[0]["ip_address"])):
                prefix = item[0]["prefix_length"][i].split("/")[-1]
                result.append(
                    {
                        "prefix_length": prefix,
                        "ip_address": item[0]["ip_address"][i],
                    }
                )
            return result
        if not item[0]["prefix_length"] and item[0]["ip_address"]:
            result = []
            for i in range(len(item[0]["ip_address"])):
                if is_ip(item[0]["ip_address"][i]):
                    result.append(
                        {
                            "prefix_length": 128 if ":" in item[0]["ip_address"][i] else 32,
                            "ip_address": item[0]["ip_address"][i],
                        }
                    )
            return result
    return []


@library.filter
def parse_speed_to_kbps(speed_value):
    """Convert a device-reported speed string (e.g. '10000 Mb/s') into Kbps as required by Nautobot.

    Returns None when the value is empty/unparseable (e.g. VLAN SVIs on Aruba AOS-CX report an
    empty speed string) so the attribute is simply left unset instead of raising or storing 0.
    """
    if not speed_value or not speed_value.strip():
        return None
    try:
        return name_to_bits(speed_value.strip()) // 1000
    except ValueError:
        logger.warning("Unable to parse interface speed value %r into Kbps.", speed_value)
        return None


@library.filter
def remove_fqdn(hostname):
    """Remove the FQDN from the hostname."""
    return hostname.split(".")[0]


@library.filter
def junos_get_valid_interfaces(interfaces):
    """Get valid interfaces from Junos."""
    result = {}
    for interface in interfaces:
        result[interface["name"]] = {}
        if interface["units"]:
            for unit in interface["units"]:
                result[f"{interface['name']}.{unit}"] = {}
    return result


def _junos_switching_config(interface_config, interface_name):
    """Get the ethernet-switching settings of a Junos logical interface.

    Junos configures switching on the logical unit (`ge-0/0/1.0`), so a physical interface name returns `None`.

    Args:
        interface_config: The physical interface entry from `show configuration interfaces | display json`,
            as a dict or a list holding one dict.
        interface_name: The interface being processed, e.g. `ge-0/0/1.0`.

    Returns:
        A `(mode, members, native_vlan)` tuple, or `None` when the unit is not an ethernet-switching port.
    """
    if isinstance(interface_config, list):
        interface_config = interface_config[0] if interface_config else {}
    if not interface_config or "." not in interface_name:
        return None
    unit_name = interface_name.split(".", 1)[1]
    unit = next((unit for unit in interface_config.get("unit", []) if str(unit.get("name")) == unit_name), {})
    family = unit.get("family", {})
    if "ethernet-switching" not in family:
        return None
    switching = family["ethernet-switching"] if isinstance(family["ethernet-switching"], dict) else {}
    # ELS uses `interface-mode`, older EX releases use `port-mode`; Junos defaults to access when neither is set.
    mode = switching.get("interface-mode") or switching.get("port-mode") or "access"
    members = switching.get("vlan", {}).get("members", [])
    if not isinstance(members, list):
        members = [members]
    native_vlan = switching.get("native-vlan-id") or interface_config.get("native-vlan-id")
    return mode, [str(member) for member in members], native_vlan


@library.filter
def junos_interface_mode(interface_config, interface_name):
    """Get the Nautobot 802.1Q mode of a Junos logical interface.

    Args:
        interface_config: The physical interface entry from `show configuration interfaces | display json`.
        interface_name: The interface being processed, e.g. `ge-0/0/1.0`.
    """
    switching_config = _junos_switching_config(interface_config, interface_name)
    if not switching_config:
        return ""
    mode, members, _ = switching_config
    if mode == "access":
        return InterfaceModeChoices.MODE_ACCESS
    if any(member.lower() == "all" for member in members):
        return InterfaceModeChoices.MODE_TAGGED_ALL
    return InterfaceModeChoices.MODE_TAGGED


@library.filter
def junos_get_vlan_data(interface_config, interface_name, vlan_mapping, tag_type):
    """Get the tagged or untagged VLANs of a Junos logical interface.

    Junos lists VLAN members by name, by ID, or as a range of IDs, so names are resolved through `vlan_mapping`.
    A trunk's native VLAN is returned as its untagged VLAN and left out of its tagged VLANs.

    Args:
        interface_config: The physical interface entry from `show configuration interfaces | display json`.
        interface_name: The interface being processed, e.g. `ge-0/0/1.0`.
        vlan_mapping: VLAN names keyed by VLAN ID, from `show vlans | display json`.
        tag_type: `tagged` to return a list of VLANs, `untagged` to return a single VLAN or `{}`.
    """
    empty_result = [] if tag_type == "tagged" else {}
    switching_config = _junos_switching_config(interface_config, interface_name)
    if not switching_config:
        return empty_result
    mode, members, native_vlan = switching_config
    if not isinstance(vlan_mapping, dict):
        vlan_mapping = {}
    vlan_ids_by_name = {name: vlan_id for vlan_id, name in vlan_mapping.items()}

    def vlan_entry(vlan_id):
        return {"id": str(vlan_id), "name": vlan_mapping.get(str(vlan_id), f"VLAN{str(vlan_id).zfill(4)}")}

    vlan_ids = []
    for member in members:
        if member.lower() == "all":
            continue
        if member in vlan_ids_by_name:
            vlan_ids.append(vlan_ids_by_name[member])
        elif member.replace("-", "").isdigit():
            vlan_ids.extend(str(vlan_id) for vlan_id in vlanconfig_to_list(member))
        else:
            logger.debug("Unable to resolve VLAN %s on %s to a VLAN ID", member, interface_name)

    if tag_type == "untagged":
        if mode == "access":
            return vlan_entry(vlan_ids[0]) if vlan_ids else empty_result
        return vlan_entry(native_vlan) if native_vlan else empty_result
    if mode == "access" or any(member.lower() == "all" for member in members):
        return empty_result
    return [vlan_entry(vlan_id) for vlan_id in vlan_ids if vlan_id != str(native_vlan)]
