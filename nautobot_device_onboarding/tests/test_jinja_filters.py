"""Test Filters for Jinja2 PostProcessing."""

import unittest
import unittest.mock

from nautobot.apps.choices import InterfaceModeChoices

from nautobot_device_onboarding.jinja_filters import (
    cisco_interface_status_to_bool,
    extract_prefix,
    flatten_dict_from_value,
    flatten_list_of_dict_from_value,
    get_entry_from_dict,
    get_vlan_data,
    interface_mode_logic,
    interface_status_to_bool,
    junos_get_vlan_data,
    junos_interface_mode,
    key_exist_or_default,
    map_interface_type,
    nxos_switchport_mode_to_nautobot_interface_mode,
    parse_junos_ip_address,
    parse_speed_to_kbps,
    remove_fqdn,
)


class TestJinjaFilters(unittest.TestCase):
    """Test all the jinja filters defined."""

    def test_map_interface_type_default(self):
        """Map interface type to a Nautobot type."""
        self.assertEqual(map_interface_type("foo"), "other")

    def test_map_interface_type_valid_key(self):
        """Map interface type to a Nautobot type."""
        self.assertEqual(map_interface_type("ethernet"), "1000base-t")

    def test_extract_prefix_valid_without_slash(self):
        """Extract the prefix length from the IP/Prefix. E.g 192.168.1.1/24."""
        self.assertEqual(extract_prefix("198.51.100.1"), "198.51.100.1")

    def test_extract_prefix_valid_with_slash(self):
        """Extract the prefix length from the IP/Prefix. E.g 192.168.1.1/24."""
        self.assertEqual(extract_prefix("198.51.100.1/24"), "24")

    def test_interface_status_to_bool_down(self):
        """Take links or admin status and change to boolean."""
        self.assertFalse(interface_status_to_bool("down"))

    def test_interface_status_to_bool_admindown(self):
        """Take links or admin status and change to boolean."""
        self.assertFalse(interface_status_to_bool("Administratively Down"))

    def test_interface_status_to_bool_linkdown(self):
        """Take links or admin status and change to boolean."""
        self.assertFalse(interface_status_to_bool("link status down"))

    def test_interface_status_to_bool_up(self):
        """Take links or admin status and change to boolean."""
        self.assertTrue(interface_status_to_bool("up"))

    def test_interface_status_to_bool_up_upper(self):
        """Take links or admin status and change to boolean."""
        self.assertTrue(interface_status_to_bool("UP"))

    def test_cisco_interface_status_to_bool_linkdown(self):
        """Take links or admin status and change to boolean."""
        self.assertTrue(cisco_interface_status_to_bool("down"))

    def test_cisco_interface_status_to_bool_admindown(self):
        """Take links or admin status and change to boolean."""
        self.assertFalse(cisco_interface_status_to_bool("administratively down"))

    def test_cisco_interface_status_to_bool_linkup(self):
        """Take links or admin status and change to boolean."""
        self.assertTrue(cisco_interface_status_to_bool("up"))

    def test_cisco_interface_status_to_bool_nxos(self):
        """NX-OS embeds the down reason in link_status; only admin down is disabled."""
        subtests = {
            "down (Administratively down)": False,
            "down (Link not connected)": True,
            "down (XCVR not inserted)": True,
            "down (No operational members)": True,
        }
        for status, expected in subtests.items():
            with self.subTest(status=status):
                self.assertEqual(cisco_interface_status_to_bool(status), expected)

    def test_nxos_switchport_mode_to_nautobot_interface_mode(self):
        """Convert the switchport mode from the "show interface switchport" command output to a Nautobot interface mode."""
        subtests = {
            "valid data (trunk)": {
                "input": {"mode": "trunk", "trunking_vlans": "1,2,3,4"},
                "expected": InterfaceModeChoices.MODE_TAGGED,
            },
            "valid data (trunk list)": {
                "input": [{"mode": "trunk"}],
                "expected": InterfaceModeChoices.MODE_TAGGED,
            },
            "valid data (trunk all vlans)": {
                "input": [{"mode": "trunk", "trunking_vlans": "1-4094"}],
                "expected": InterfaceModeChoices.MODE_TAGGED_ALL,
            },
            "valid data (access)": {
                "input": [{"mode": "access"}],
                "expected": InterfaceModeChoices.MODE_ACCESS,
            },
            "not a switchport": {
                "input": [],
                "expected": "",
            },
            "invalid data (list)": {
                "input": [{"mode": "foo"}],
                "expected": "",
            },
            "invalid data": {
                "input": {"mode": "foo"},
                "expected": "",
            },
        }
        for name, value in subtests.items():
            with self.subTest(name):
                self.assertEqual(nxos_switchport_mode_to_nautobot_interface_mode(value["input"]), value["expected"])

    def test_key_exist_or_default_key_valid(self):
        """Take a dict with a key and if its not truthy return a default."""
        self.assertEqual(key_exist_or_default({"foo": "bar"}, "foo"), {"foo": "bar"})

    def test_key_exist_or_default_key_invalid(self):
        """Take a dict with a key and if its not truthy return a default."""
        self.assertEqual(key_exist_or_default({"foo": "bar"}, "baz"), {})

    def test_flatten_list_of_dict_from_value_valid(self):
        """Takes a list of dictionaries with a value and flattens it."""
        sent_data = [{"1": {"name": "name1"}}, {"2": {"name": "name2"}}]
        expected_data = {"1": "name1", "2": "name2"}
        self.assertEqual(flatten_list_of_dict_from_value(sent_data, "name"), expected_data)

    def test_flatten_dict_from_value_valid(self):
        """Takes a dictionary of dictionaries with a value and flattens it."""
        sent_data = {"1": {"name": "name1"}, "2": {"name": "name2"}}
        expected_data = {"1": "name1", "2": "name2"}
        self.assertEqual(flatten_dict_from_value(sent_data, "name"), expected_data)

    def test_get_entry_from_dict_valid(self):
        """Take a dict with a key and return its object."""
        self.assertEqual(get_entry_from_dict({"foo": "bar"}, "foo"), "bar")

    def test_get_entry_from_dict_default(self):
        """Take a dict with a key and return its object."""
        self.assertEqual(get_entry_from_dict({"foo": "bar"}, "baz"), "")

    def test_interface_mode_logic_access(self):
        """Logic to translate network modes to nautobot mode."""
        expected_value = "access"
        actual_value = interface_mode_logic(
            [{"admin_mode": "access", "mode": "access", "access_vlan": "1", "trunking_vlans": "10"}]
        )
        self.assertEqual(expected_value, actual_value)

    def test_interface_mode_logic_trunk_tagged_all_str(self):
        """Logic to translate network modes to nautobot mode."""
        expected_value = "tagged-all"
        actual_value = interface_mode_logic(
            [{"admin_mode": "trunk", "mode": "trunk", "access_vlan": "1", "trunking_vlans": "ALL"}]
        )
        self.assertEqual(expected_value, actual_value)

    def test_interface_mode_logic_trunk_tagged_range_str(self):
        """Logic to translate network modes to nautobot mode."""
        expected_value = "tagged-all"
        actual_value = interface_mode_logic(
            [{"admin_mode": "trunk", "mode": "trunk", "access_vlan": "1", "trunking_vlans": "1-4094"}]
        )
        self.assertEqual(expected_value, actual_value)

    def test_interface_mode_logic_trunk_tagged_all_list(self):
        """Logic to translate network modes to nautobot mode."""
        expected_value = "tagged-all"
        actual_value = interface_mode_logic(
            [{"admin_mode": "trunk", "mode": "trunk", "access_vlan": "1", "trunking_vlans": ["ALL"]}]
        )
        self.assertEqual(expected_value, actual_value)

    def test_interface_mode_logic_trunk_tagged_range_list(self):
        """Logic to translate network modes to nautobot mode."""
        expected_value = "tagged-all"
        actual_value = interface_mode_logic(
            [{"admin_mode": "trunk", "mode": "trunk", "access_vlan": "1", "trunking_vlans": ["1-4094"]}]
        )
        self.assertEqual(expected_value, actual_value)

    def test_interface_mode_logic_trunk_single_tagged(self):
        """Logic to translate network modes to nautobot mode."""
        expected_value = "tagged"
        actual_value = interface_mode_logic(
            [{"admin_mode": "trunk", "mode": "trunk", "access_vlan": "1", "trunking_vlans": ["10"]}]
        )
        self.assertEqual(expected_value, actual_value)

    def test_interface_mode_logic_dynamic_access(self):
        """Logic to translate network modes to nautobot mode."""
        expected_value = "access"
        actual_value = interface_mode_logic(
            [{"admin_mode": "dynamic", "mode": "access", "access_vlan": "1", "trunking_vlans": ["10"]}]
        )
        self.assertEqual(expected_value, actual_value)

    def test_interface_mode_logic_dynamic_trunk_all(self):
        """Logic to translate network modes to nautobot mode."""
        expected_value = "tagged-all"
        actual_value = interface_mode_logic(
            [{"admin_mode": "dynamic", "mode": "trunk", "access_vlan": "1", "trunking_vlans": ["ALL"]}]
        )
        self.assertEqual(expected_value, actual_value)

    def test_interface_mode_logic_dynamic_trunk_single(self):
        """Logic to translate network modes to nautobot mode."""
        expected_value = "tagged"
        actual_value = interface_mode_logic(
            [{"admin_mode": "dynamic", "mode": "trunk", "access_vlan": "1", "trunking_vlans": "10"}]
        )
        self.assertEqual(expected_value, actual_value)

    @unittest.mock.patch("nautobot_device_onboarding.jinja_filters.interface_mode_logic")
    def test_get_vlan_data_empty_item_data(self, mock_mode):
        """Get vlan information from an item."""
        mock_mode.return_value = "access"
        expected_value = []
        actual_value = get_vlan_data([], [], "tagged")
        self.assertEqual(expected_value, actual_value)

    @unittest.mock.patch("nautobot_device_onboarding.jinja_filters.interface_mode_logic")
    def test_get_vlan_data_tagged_all_tagged_all(self, mock_mode):
        """Get vlan information from an item."""
        mock_mode.return_value = "tagged-all"
        expected_value = []
        actual_value = get_vlan_data([{"access_vlan": "10", "trunking_vlans": ["ALL"]}], [{"10": "VLAN0010"}], "tagged")
        self.assertEqual(expected_value, actual_value)

    @unittest.mock.patch("nautobot_device_onboarding.jinja_filters.interface_mode_logic")
    def test_get_vlan_data_tagged_all_tagged_range(self, mock_mode):
        """Get vlan information from an item."""
        mock_mode.return_value = "tagged-all"
        expected_value = []
        actual_value = get_vlan_data(
            [{"access_vlan": "10", "trunking_vlans": ["1-4094"]}], {"10": "VLAN0010"}, "tagged"
        )
        self.assertEqual(expected_value, actual_value)

    @unittest.mock.patch("nautobot_device_onboarding.jinja_filters.interface_mode_logic")
    def test_get_vlan_data_access_create_defined_name(self, mock_mode):
        """Get vlan information from an item."""
        mock_mode.return_value = "access"
        expected_value = [{"id": "10", "name": "DATA"}]
        actual_value = get_vlan_data([{"access_vlan": "10", "trunking_vlans": ["1-4094"]}], {"10": "DATA"}, "untagged")
        self.assertEqual(expected_value, actual_value)

    @unittest.mock.patch("nautobot_device_onboarding.jinja_filters.interface_mode_logic")
    def test_get_vlan_data_access_tagged_vlans_defined_trunking_as_list(self, mock_mode):
        """Get vlan information from an item."""
        mock_mode.return_value = "tagged"
        expected_value = [{"id": "10", "name": "DATA"}]
        actual_value = get_vlan_data([{"access_vlan": "10", "trunking_vlans": ["10"]}], {"10": "DATA"}, "tagged")
        self.assertEqual(expected_value, actual_value)

    @unittest.mock.patch("nautobot_device_onboarding.jinja_filters.interface_mode_logic")
    def test_get_vlan_data_tagged_range_only_existing_vlans(self, mock_mode):
        """Trunk allowed ranges only yield VLANs that exist on the device."""
        mock_mode.return_value = "tagged"
        expected_value = [{"id": "10", "name": "DATA"}, {"id": "20", "name": "VOICE"}, {"id": "999", "name": "MGMT"}]
        actual_value = get_vlan_data(
            [{"access_vlan": "1", "trunking_vlans": ["1-1000"]}],
            {"10": "DATA", "20": "VOICE", "999": "MGMT", "2000": "OUTSIDE"},
            "tagged",
        )
        self.assertEqual(expected_value, actual_value)

    @unittest.mock.patch("nautobot_device_onboarding.jinja_filters.interface_mode_logic")
    def test_get_vlan_data_tagged_range_no_vlan_map(self, mock_mode):
        """Without a VLAN database, fall back to expanding the full trunk range."""
        mock_mode.return_value = "tagged"
        expected_value = [{"id": "10", "name": "VLAN0010"}, {"id": "11", "name": "VLAN0011"}]
        actual_value = get_vlan_data([{"access_vlan": "1", "trunking_vlans": ["10-11"]}], {}, "tagged")
        self.assertEqual(expected_value, actual_value)

    @unittest.mock.patch("nautobot_device_onboarding.jinja_filters.interface_mode_logic")
    def test_get_vlan_data_access_tagged_vlans_defined_trunking_as_str(self, mock_mode):
        """Get vlan information from an item."""
        mock_mode.return_value = "tagged"
        expected_value = [{"id": "10", "name": "DATA"}]
        actual_value = get_vlan_data([{"access_vlan": "10", "trunking_vlans": "10"}], {"10": "DATA"}, "tagged")
        self.assertEqual(expected_value, actual_value)

    @unittest.mock.patch("nautobot_device_onboarding.jinja_filters.interface_mode_logic")
    def test_get_vlan_data_tagged_vlan_missing_from_device_trunking_as_list(self, mock_mode):
        """Trunk VLANs that don't exist in the device's VLAN database are skipped."""
        mock_mode.return_value = "tagged"
        expected_value = []
        actual_value = get_vlan_data([{"access_vlan": "10", "trunking_vlans": ["12"]}], {"10": "DATA"}, "tagged")
        self.assertEqual(expected_value, actual_value)

    @unittest.mock.patch("nautobot_device_onboarding.jinja_filters.interface_mode_logic")
    def test_get_vlan_data_tagged_vlan_missing_from_device_trunking_as_str(self, mock_mode):
        """Trunk VLANs that don't exist in the device's VLAN database are skipped."""
        mock_mode.return_value = "tagged"
        expected_value = []
        actual_value = get_vlan_data([{"access_vlan": "10", "trunking_vlans": "12"}], {"10": "DATA"}, "tagged")
        self.assertEqual(expected_value, actual_value)

    def test_parse_junos_ip_address_values_as_list_single(self):
        """Parse Junos IP and destination prefix."""
        data = [{"prefix_length": ["10.65.229.106/31"], "ip_address": ["10.65.229.106"]}]
        expected = [{"prefix_length": "31", "ip_address": "10.65.229.106"}]
        self.assertEqual(parse_junos_ip_address(data), expected)

    def test_parse_junos_ip_address_values_as_list_multiple(self):
        """Parse Junos IP and destination prefix."""
        data = [{"prefix_length": ["10.65.133.0/29", "10.65.133.0/29"], "ip_address": ["10.65.133.1", "10.65.133.3"]}]
        expected = [
            {"prefix_length": "29", "ip_address": "10.65.133.1"},
            {"prefix_length": "29", "ip_address": "10.65.133.3"},
        ]
        self.assertCountEqual(parse_junos_ip_address(data), expected)

    def test_parse_junos_ip_address_values_as_empty_list(self):
        """Parse Junos IP and destination prefix."""
        data = [{"prefix_length": [], "ip_address": []}]
        self.assertEqual(parse_junos_ip_address(data), [])

    def test_parse_junos_ip_address_values_as_none(self):
        """Parse Junos IP and destination prefix."""
        data = [{"prefix_length": None, "ip_address": None}]
        self.assertEqual(parse_junos_ip_address(data), [])

    def test_remove_fqdn(self):
        """Remove the FQDN from the hostname."""
        self.assertEqual(remove_fqdn("foo.example.com"), "foo")

    def test_parse_speed_to_kbps_mbps(self):
        """Convert a device-reported Mb/s speed string into Kbps."""
        self.assertEqual(parse_speed_to_kbps("1000 Mb/s"), 1000000)

    def test_parse_speed_to_kbps_10gbps(self):
        """Convert a device-reported 10 Gb speed string into Kbps."""
        self.assertEqual(parse_speed_to_kbps("10000 Mb/s"), 10000000)

    def test_parse_speed_to_kbps_zero(self):
        """A reported speed of 0 is still a valid, parsable speed."""
        self.assertEqual(parse_speed_to_kbps("0 Mb/s"), 0)

    def test_parse_speed_to_kbps_empty_string(self):
        """An empty speed string (e.g. VLAN SVIs on AOS-CX) returns None."""
        self.assertIsNone(parse_speed_to_kbps(""))

    def test_parse_speed_to_kbps_whitespace_only(self):
        """A whitespace-only speed string returns None."""
        self.assertIsNone(parse_speed_to_kbps("   "))

    def test_parse_speed_to_kbps_none(self):
        """A None speed value returns None."""
        self.assertIsNone(parse_speed_to_kbps(None))

    @unittest.mock.patch("nautobot_device_onboarding.jinja_filters.logger")
    def test_parse_speed_to_kbps_unparseable_value_logs_warning(self, mock_logger):
        """An unparseable speed value returns None and logs a warning instead of raising."""
        self.assertIsNone(parse_speed_to_kbps("not-a-speed"))
        mock_logger.warning.assert_called_once()


def _junos_interface(switching=None, native_vlan_id=None, unit_name=0):
    """Build a physical interface entry shaped like `show configuration interfaces | display json`."""
    interface = {"name": "ge-0/0/1", "unit": [{"name": unit_name, "family": {}}]}
    if switching is not None:
        interface["unit"][0]["family"]["ethernet-switching"] = switching
    if native_vlan_id is not None:
        interface["native-vlan-id"] = native_vlan_id
    return [interface]


class TestJunosVlanFilters(unittest.TestCase):
    """Test the Junos 802.1Q mode and VLAN filters."""

    vlan_map = {"10": "DESKTOPS", "16": "IT_MANAGEMENT", "20": "STAFF_WIFI", "30": "GUEST_WIFI"}

    def test_junos_interface_mode(self):
        cases = [
            ("access", _junos_interface({"interface-mode": "access"}), "ge-0/0/1.0", InterfaceModeChoices.MODE_ACCESS),
            ("default is access", _junos_interface({"vlan": {"members": ["DESKTOPS"]}}), "ge-0/0/1.0", "access"),
            ("legacy port-mode", _junos_interface({"port-mode": "trunk"}), "ge-0/0/1.0", "tagged"),
            (
                "trunk",
                _junos_interface({"interface-mode": "trunk", "vlan": {"members": ["STAFF_WIFI"]}}),
                "ge-0/0/1.0",
                "tagged",
            ),
            (
                "trunk all",
                _junos_interface({"interface-mode": "trunk", "vlan": {"members": ["all"]}}),
                "ge-0/0/1.0",
                "tagged-all",
            ),
            ("physical interface", _junos_interface({"interface-mode": "access"}), "ge-0/0/1", ""),
            ("other unit", _junos_interface({"interface-mode": "access"}), "ge-0/0/1.100", ""),
            ("not switching", _junos_interface(), "ge-0/0/1.0", ""),
            ("not in config", [], "ge-0/0/1.0", ""),
        ]
        for name, interface_config, interface_name, expected in cases:
            with self.subTest(name):
                self.assertEqual(expected, junos_interface_mode(interface_config, interface_name))

    def test_junos_get_vlan_data(self):
        trunk = {"interface-mode": "trunk", "vlan": {"members": ["STAFF_WIFI", "IT_MANAGEMENT", "GUEST_WIFI"]}}
        cases = [
            (
                "access by name",
                _junos_interface({"interface-mode": "access", "vlan": {"members": ["DESKTOPS"]}}),
                {"id": "10", "name": "DESKTOPS"},
                [],
            ),
            (
                "access by id not in vlan map",
                _junos_interface({"vlan": {"members": ["99"]}}),
                {"id": "99", "name": "VLAN0099"},
                [],
            ),
            (
                "trunk with native vlan",
                _junos_interface(trunk, native_vlan_id=16),
                {"id": "16", "name": "IT_MANAGEMENT"},
                [{"id": "20", "name": "STAFF_WIFI"}, {"id": "30", "name": "GUEST_WIFI"}],
            ),
            (
                "trunk without native vlan",
                _junos_interface(trunk),
                {},
                [
                    {"id": "20", "name": "STAFF_WIFI"},
                    {"id": "16", "name": "IT_MANAGEMENT"},
                    {"id": "30", "name": "GUEST_WIFI"},
                ],
            ),
            (
                "trunk with id range",
                _junos_interface({"interface-mode": "trunk", "vlan": {"members": ["20-22"]}}),
                {},
                [
                    {"id": "20", "name": "STAFF_WIFI"},
                    {"id": "21", "name": "VLAN0021"},
                    {"id": "22", "name": "VLAN0022"},
                ],
            ),
            (
                "trunk all",
                _junos_interface({"interface-mode": "trunk", "vlan": {"members": ["all"]}}, native_vlan_id=16),
                {"id": "16", "name": "IT_MANAGEMENT"},
                [],
            ),
            (
                "unresolvable name",
                _junos_interface({"interface-mode": "access", "vlan": {"members": ["UNKNOWN"]}}),
                {},
                [],
            ),
            ("not switching", _junos_interface(), {}, []),
        ]
        for name, interface_config, expected_untagged, expected_tagged in cases:
            with self.subTest(name):
                self.assertEqual(
                    expected_untagged, junos_get_vlan_data(interface_config, "ge-0/0/1.0", self.vlan_map, "untagged")
                )
                self.assertEqual(
                    expected_tagged, junos_get_vlan_data(interface_config, "ge-0/0/1.0", self.vlan_map, "tagged")
                )

    def test_junos_get_vlan_data_physical_interface(self):
        """VLANs are assigned to the logical unit, never to the physical interface."""
        interface_config = _junos_interface({"interface-mode": "access", "vlan": {"members": ["DESKTOPS"]}})
        self.assertEqual({}, junos_get_vlan_data(interface_config, "ge-0/0/1", self.vlan_map, "untagged"))
        self.assertEqual([], junos_get_vlan_data(interface_config, "ge-0/0/1", self.vlan_map, "tagged"))
