"""Test for nornir plays in command_getter."""

import json
import os
import unittest
from unittest.mock import patch

import jmespath
import yaml
from jdiff.utils.jmespath_parsers import jmespath_value_parser
from nautobot.extras.models import GitRepository
from nornir.core.inventory import ConnectionOptions, Defaults, Host

from nautobot_device_onboarding.nornir_plays.formatter import (
    extract_and_post_process,
    get_django_env,
    normalize_processed_data,
    perform_data_extraction,
)
from nautobot_device_onboarding.nornir_plays.transform import add_platform_parsing_info

MOCK_DIR = os.path.join("nautobot_device_onboarding", "tests", "mock")
SYNC_DEVICES_ONLY = ["cisco_wlc", "hp_comware"]


def find_files_by_prefix(directory, prefix):
    """Finds all files within a directory whose names start with the given prefix.

    Args:
        directory: The directory path to search.
        prefix: The prefix string to match in filenames.

    Returns:
        A list of filenames that start with the prefix.
    """
    matching_files = []
    for filename in os.listdir(directory):
        if filename.startswith(prefix):
            matching_files.append(filename)
    return matching_files


class TestFormatterNormalizeProccessedData(unittest.TestCase):
    """Tests to ensure normalize_processed_data is working."""

    def test_normalize_processed_data_str_stringified_integer(self):
        self.assertEqual(normalize_processed_data("7201", "str"), "7201")

    def test_normalize_processed_data_str__list_index_string(self):
        self.assertEqual(normalize_processed_data(["IOS-SW-1"], "str"), "IOS-SW-1")

    def test_normalize_processed_data_str__string(self):
        self.assertEqual(normalize_processed_data("Vlan10", "str"), "Vlan10")

    def test_normalize_processed_data_none_stringified_integer(self):
        self.assertEqual(normalize_processed_data("7201", None), "7201")

    def test_normalize_processed_data_none_list_index_string(self):
        self.assertEqual(normalize_processed_data(["IOS-SW-1"], None), "IOS-SW-1")

    def test_normalize_processed_data_none_string(self):
        self.assertEqual(normalize_processed_data("Vlan10", None), "Vlan10")

    def test_normalize_processed_data_none_int(self):
        self.assertEqual(normalize_processed_data(10, None), 10)

    def test_normalize_processed_data_empty_none(self):
        self.assertEqual(normalize_processed_data([], None), [])

    def test_normalize_processed_data_empty_str(self):
        self.assertEqual(normalize_processed_data([], "str"), "")

    def test_normalize_processed_data_empty_dict(self):
        self.assertEqual(normalize_processed_data([], "dict"), {})

    def test_normalize_processed_data_empty_int(self):
        self.assertEqual(normalize_processed_data([], "int"), [])

    def test_normalize_processed_data_str_int(self):
        self.assertEqual(normalize_processed_data(10, "str"), "10")

    def test_normalize_processed_data_int_str(self):
        self.assertEqual(normalize_processed_data("10", "int"), 10)

    def test_normalize_processed_data_int_int(self):
        self.assertEqual(normalize_processed_data(10, "int"), 10)

    def test_normalize_processed_data_int_list_index_int(self):
        self.assertEqual(normalize_processed_data([881], "int"), 881)


class TestFormatterExtractAndProcess(unittest.TestCase):
    """Tests Basic Operations of formatter."""

    def setUp(self):
        with open(f"{MOCK_DIR}/command_mappers/mock_cisco_ios.yml", "r", encoding="utf-8") as parsing_info:
            self.platform_parsing_info = yaml.safe_load(parsing_info)
        with open(f"{MOCK_DIR}/cisco_ios/command_getter_result_1.json", "r", encoding="utf-8") as command_info:
            self.command_outputs = json.loads(command_info.read())
        self.host = Host(
            name="198.51.100.1",
            hostname="198.51.100.1",
            port=22,
            username="username",
            password="password",  # nosec
            platform="cisco_ios",
            connection_options={
                "netmiko": ConnectionOptions(
                    hostname="198.51.100.1",
                    port=22,
                    username="username",
                    password="password",  # nosec
                    platform="platform",
                )
            },
            defaults=Defaults(data={"sync_vlans": False, "sync_vrfs": False, "sync_cables": False}),
        )

    def test_perform_data_extraction_simple_host_values(self):
        self.assertEqual("198.51.100.1", self.host.name)
        self.assertFalse(self.host.defaults.data.get("sync_vlans"))
        self.assertFalse(self.host.defaults.data.get("sync_vrfs"))
        self.assertFalse(self.host.defaults.data.get("sync_cables"))

    def test_extract_and_post_process_empty_command_result_str(self):
        parsed_command_output = ""
        actual_result = extract_and_post_process(
            parsed_command_output,
            self.platform_parsing_info["sync_devices"]["serial"],
            {"obj": "1.1.1.1", "original_host": "1.1.1.1"},
            None,
            False,
        )
        expected_parsed_result = ("", [])
        self.assertEqual(expected_parsed_result, actual_result)

    def test_extract_and_post_process_empty_command_result_list(self):
        parsed_command_output = []
        actual_result = extract_and_post_process(
            parsed_command_output,
            self.platform_parsing_info["sync_devices"]["serial"],
            {"obj": "1.1.1.1", "original_host": "1.1.1.1"},
            None,
            False,
        )
        expected_parsed_result = ([], [])
        self.assertEqual(expected_parsed_result, actual_result)

    def test_extract_and_post_process_empty_command_result_dict(self):
        parsed_command_output = {}
        actual_result = extract_and_post_process(
            parsed_command_output,
            self.platform_parsing_info["sync_devices"]["serial"],
            {"obj": "1.1.1.1", "original_host": "1.1.1.1"},
            None,
            False,
        )
        expected_parsed_result = ({}, [])
        self.assertEqual(expected_parsed_result, actual_result)

    def test_extract_and_post_process_empty_command_result_str_with_iterable(self):
        parsed_command_output = ""
        actual_result = extract_and_post_process(
            parsed_command_output,
            self.platform_parsing_info["sync_devices"]["serial"],
            {"obj": "1.1.1.1", "original_host": "1.1.1.1"},
            "str",
            False,
        )
        expected_parsed_result = ("", "")
        self.assertEqual(expected_parsed_result, actual_result)

    def test_extract_and_post_process_empty_command_result_list_with_iterable(self):
        parsed_command_output = []
        actual_result = extract_and_post_process(
            parsed_command_output,
            self.platform_parsing_info["sync_devices"]["serial"],
            {"obj": "1.1.1.1", "original_host": "1.1.1.1"},
            "dict",
            False,
        )
        expected_parsed_result = ([], {})
        self.assertEqual(expected_parsed_result, actual_result)

    def test_extract_and_post_process_empty_command_result_dict_with_iterable(self):
        parsed_command_output = {}
        actual_result = extract_and_post_process(
            parsed_command_output,
            self.platform_parsing_info["sync_devices"]["serial"],
            {"obj": "1.1.1.1", "original_host": "1.1.1.1"},
            "dict",
            False,
        )
        expected_parsed_result = ({}, {})
        self.assertEqual(expected_parsed_result, actual_result)

    def test_extract_and_post_process_result_dict_with_iterable(self):
        parsed_command_output = self.command_outputs["show version"]
        actual_result = extract_and_post_process(
            parsed_command_output,
            self.platform_parsing_info["sync_devices"]["serial"]["commands"][0],
            {"obj": "1.1.1.1", "original_host": "1.1.1.1"},
            None,
            False,
        )
        expected_parsed_result = (["FOC2341Y2CQ"], "FOC2341Y2CQ")
        self.assertEqual(expected_parsed_result, actual_result)

    def test_extract_and_post_process_result_json_string(self):
        parsed_command_output = '{"foo": "bar"}'
        actual_result = extract_and_post_process(
            parsed_command_output,
            {
                "command": "show version",
                "parser": "textfsm",
                "jpath": "foo",
            },
            {"obj": "1.1.1.1", "original_host": "1.1.1.1"},
            None,
            False,
        )
        expected_parsed_result = ("bar", "bar")
        self.assertEqual(expected_parsed_result, actual_result)

    def test_extract_and_post_process_result_python_dict(self):
        parsed_command_output = {"foo": "bar"}
        actual_result = extract_and_post_process(
            parsed_command_output,
            {
                "command": "show version",
                "parser": "textfsm",
                "jpath": "foo",
            },
            {"obj": "1.1.1.1", "original_host": "1.1.1.1"},
            None,
            False,
        )
        expected_parsed_result = ("bar", "bar")
        self.assertEqual(expected_parsed_result, actual_result)

    def test_extract_and_post_process_result_non_json_string(self):
        parsed_command_output = "baz"
        actual_result = extract_and_post_process(
            parsed_command_output,
            {
                "command": "show version",
                "parser": "textfsm",
                "jpath": "foo",
            },
            {"obj": "1.1.1.1", "original_host": "1.1.1.1"},
            None,
            False,
        )
        expected_parsed_result = ([], [])
        self.assertEqual(expected_parsed_result, actual_result)

    def test_extract_and_post_process_result_non_json_string_with_iterable(self):
        parsed_command_output = "bar"
        actual_result = extract_and_post_process(
            parsed_command_output,
            {
                "command": "show version",
                "parser": "textfsm",
                "jpath": "foo",
            },
            {"obj": "1.1.1.1", "original_host": "1.1.1.1"},
            "dict",
            False,
        )
        expected_parsed_result = ([], {})
        self.assertEqual(expected_parsed_result, actual_result)

    def test_extract_and_post_process_result_list_to_dict(self):
        parsed_command_output = [{"foo": {"bar": "moo"}}]
        actual_result = extract_and_post_process(
            parsed_command_output,
            {
                "command": "show version",
                "parser": "textfsm",
                "jpath": "[*].foo",
            },
            {"obj": "1.1.1.1", "original_host": "1.1.1.1"},
            "dict",
            False,
        )
        expected_parsed_result = ([{"bar": "moo"}], {"bar": "moo"})
        self.assertEqual(expected_parsed_result, actual_result)

    def test_extract_and_post_process_result_list_to_string(self):
        parsed_command_output = ["foo"]
        actual_result = extract_and_post_process(
            parsed_command_output,
            {
                "command": "show version",
                "parser": "textfsm",
                "jpath": "[*]",
            },
            {"obj": "1.1.1.1", "original_host": "1.1.1.1"},
            "str",
            False,
        )
        expected_parsed_result = (["foo"], "foo")
        self.assertEqual(expected_parsed_result, actual_result)

    def test_extract_and_post_process_result_default_iterable(self):
        parsed_command_output = [{"foo": {"bar": "moo"}}]
        actual_result = extract_and_post_process(
            parsed_command_output,
            {
                "command": "show version",
                "parser": "textfsm",
                "jpath": "[*].foo",
            },
            {"obj": "1.1.1.1", "original_host": "1.1.1.1"},
            None,
            False,
        )
        expected_parsed_result = ([{"bar": "moo"}], [{"bar": "moo"}])
        self.assertEqual(expected_parsed_result, actual_result)

    def test_extract_and_post_process_result_pre_processor(self):
        parsed_command_output = [
            {
                "access_vlan": "10",
                "admin_mode": "trunk",
                "interface": "Gi1/8",
                "mode": "down (suspended member of bundle Po8)",
                "native_vlan": "10",
                "switchport": "Enabled",
                "switchport_monitor": "",
                "switchport_negotiation": "Off",
                "trunking_vlans": ["10"],
                "voice_vlan": "none",
            }
        ]
        vlan_map_post_processed = {"1": "default", "10": "10.39.110.0/25.LAN"}
        actual_result = extract_and_post_process(
            parsed_command_output,
            {
                "command": "show interfaces switchport",
                "parser": "textfsm",
                "jpath": "[?interface=='{{ current_key | abbreviated_interface_name }}'].{admin_mode: admin_mode, mode: mode, access_vlan: access_vlan, trunking_vlans: trunking_vlans, native_vlan: native_vlan}",
                "post_processor": "{{ obj | get_vlan_data(vlan_map, 'tagged') | tojson }}",
            },
            {
                "obj": "1.1.1.1",
                "original_host": "1.1.1.1",
                "vlan_map": vlan_map_post_processed,
                "current_key": "GigabitEthernet1/8",
            },
            None,
            False,
        )
        expected_parsed_result = (
            [
                {
                    "access_vlan": "10",
                    "admin_mode": "trunk",
                    "mode": "down (suspended member of bundle Po8)",
                    "native_vlan": "10",
                    "trunking_vlans": ["10"],
                }
            ],
            [{"id": "10", "name": "10.39.110.0/25.LAN"}],
        )
        self.assertEqual(expected_parsed_result, actual_result)

    def test_extract_and_post_process_result_list_to_string_vios(self):
        parsed_command_output = [
            {
                "software_image": "VIOS-ADVENTERPRISEK9-M",
                "version": "15.8(3)M2",
                "release": "fc2",
                "rommon": "Bootstrap",
                "hostname": "rtr-01",
                "uptime": "1 week, 3 days, 16 hours, 11 minutes",
                "uptime_years": "",
                "uptime_weeks": "1",
                "uptime_days": "3",
                "uptime_hours": "16",
                "uptime_minutes": "11",
                "reload_reason": "Unknown reason",
                "running_image": "/vios-adventerprisek9-m",
                "hardware": ["IOSv"],
                "serial": ["991UCMIHG4UAJ1J010CQG"],
                "config_register": "0x0",
                "mac_address": [],
                "restarted": "",
            }
        ]
        actual_result = extract_and_post_process(
            parsed_command_output,
            {
                "command": "show version",
                "parser": "textfsm",
                "jpath": "[*].serial[]",
            },
            {"obj": "1.1.1.1", "original_host": "1.1.1.1"},
            "str",
            False,
        )
        expected_parsed_result = (["991UCMIHG4UAJ1J010CQG"], "991UCMIHG4UAJ1J010CQG")
        self.assertEqual(expected_parsed_result, actual_result)


class TestFormatterSyncDevices(unittest.TestCase):
    """Tests to ensure formatter is working for sync devices 'ssot job'."""

    @patch("nautobot_device_onboarding.nornir_plays.transform.GitRepository.objects.get")
    def setUp(self, mock_repo_get):
        # Load the application command_mapper files
        mock_repo_get.side_effect = GitRepository.DoesNotExist
        self.platform_parsing_info = add_platform_parsing_info()
        self.host = Host(
            name="198.51.100.1",
            hostname="198.51.100.1",
            port=22,
            username="username",
            password="password",  # nosec
            platform="",  # Purposedly setting as None since we will loop through a single host instance for other tests.
            connection_options={
                "netmiko": ConnectionOptions(
                    hostname="198.51.100.1",
                    port=22,
                    username="username",
                    password="password",  # nosec
                    platform="platform",
                )
            },
            defaults=Defaults(data={"sync_vlans": False, "sync_vrfs": False}),
        )

    def test_add_platform_parsing_info_sane_defaults(self):
        # Note: This is also officially tested in test_transform, but secondary check here as well.
        default_mappers = [
            "cisco_ios",
            "arista_eos",
            "cisco_wlc",
            "cisco_xe",
            "cisco_xr",
            "juniper_junos",
            "cisco_nxos",
            "hp_comware",
            "paloalto_panos",
            "f5_tmsh",
            "aruba_aoscx",
            "aruba_os",
            "brocade_fastiron",
            "hp_procurve",
        ]
        self.assertEqual(sorted(default_mappers), list(sorted(self.platform_parsing_info.keys())))

    def test_create_inventory_host_per_platform(self):
        for platform in list(self.platform_parsing_info.keys()):
            self.host.platform = platform
            with self.subTest(msg=f"Testing host with platform {platform}"):
                self.assertEqual(platform, self.host.platform)

    def test_perform_data_extraction_simple_host_values(self):
        for platform in list(self.platform_parsing_info.keys()):
            self.host.platform = platform
            with self.subTest(msg=f"Testing host with platform {platform}"):
                self.assertEqual("198.51.100.1", self.host.name)
                self.assertFalse(self.host.defaults.data.get("sync_vlans"))
                self.assertFalse(self.host.defaults.data.get("sync_vrfs"))

    def test_perform_data_extraction_sync_devices(self):
        for platform in list(self.platform_parsing_info.keys()):
            self.host.platform = platform
            current_test_dir = f"{MOCK_DIR}/{platform}/"
            getters = find_files_by_prefix(current_test_dir, "command_getter")
            # NOTE: Cleanup later, should always require tests to be present
            if len(getters) > 0:
                with self.subTest(msg=f"test_perform_data_extraction_sync_devices with platform {platform}"):
                    for command_getter_file in getters:
                        with open(
                            f"{MOCK_DIR}/{platform}/sync_devices/expected_result_{command_getter_file.split('_')[-1]}",
                            "r",
                            encoding="utf-8",
                        ) as expected_parsed:
                            expected_parsed_result = json.loads(expected_parsed.read())
                        with open(
                            f"{MOCK_DIR}/{platform}/{command_getter_file}", "r", encoding="utf-8"
                        ) as command_info:
                            command_outputs = json.loads(command_info.read())
                            actual_result = perform_data_extraction(
                                self.host,
                                self.platform_parsing_info[platform]["sync_devices"],
                                command_outputs,
                                job_debug=False,
                            )
                            self.assertEqual(expected_parsed_result, actual_result)


class TestFormatterSyncNetworkDataNoOptions(unittest.TestCase):
    """Tests to ensure formatter is working for sync devices 'ssot job'."""

    maxDiff = None

    @patch("nautobot_device_onboarding.nornir_plays.transform.GitRepository.objects.get")
    def setUp(self, mock_repo_get):
        # Load the application command_mapper files
        mock_repo_get.side_effect = GitRepository.DoesNotExist
        self.platform_parsing_info = add_platform_parsing_info()
        self.host = Host(
            name="198.51.100.1",
            hostname="198.51.100.1",
            port=22,
            username="username",
            password="password",  # nosec
            platform="",  # Purposedly setting as None since we will loop through a single host instance for other tests.
            connection_options={
                "netmiko": ConnectionOptions(
                    hostname="198.51.100.1",
                    port=22,
                    username="username",
                    password="password",  # nosec
                    platform="platform",
                )
            },
            defaults=Defaults(data={"sync_vlans": False, "sync_vrfs": False}),
        )

    def test_perform_data_extraction_simple_host_values(self):
        for platform in list(self.platform_parsing_info.keys()):
            self.host.platform = platform
            with self.subTest(msg=f"Testing host with platform {platform}"):
                self.assertEqual("198.51.100.1", self.host.name)
                self.assertFalse(self.host.defaults.data.get("sync_vlans"))
                self.assertFalse(self.host.defaults.data.get("sync_vrfs"))

    def test_perform_data_extraction_sync_network_data_no_options(self):
        supported_platforms = list(self.platform_parsing_info.keys())
        for sync_only in SYNC_DEVICES_ONLY:
            supported_platforms.remove(sync_only)
        for platform in supported_platforms:
            self.host.platform = platform
            current_test_dir = f"{MOCK_DIR}/{platform}/"
            getters = find_files_by_prefix(current_test_dir, "command_getter")
            # NOTE: Cleanup later, should always require tests to be present
            if len(getters) > 0:
                with self.subTest(
                    msg=f"test_perform_data_extraction_sync_network_data_no_options with platform {platform}"
                ):
                    for command_getter_file in getters:
                        try:
                            with open(
                                f"{MOCK_DIR}/{platform}/sync_network_data_no_options/expected_result_{command_getter_file.split('_')[-1]}",
                                "r",
                                encoding="utf-8",
                            ) as expected_parsed:
                                expected_parsed_result = json.loads(expected_parsed.read())
                        except FileNotFoundError:
                            continue
                        with open(
                            f"{MOCK_DIR}/{platform}/{command_getter_file}", "r", encoding="utf-8"
                        ) as command_info:
                            command_outputs = json.loads(command_info.read())
                            actual_result = perform_data_extraction(
                                self.host,
                                self.platform_parsing_info[platform]["sync_network_data"],
                                command_outputs,
                                job_debug=False,
                            )
                            self.assertEqual(expected_parsed_result, actual_result)


class TestFormatterSyncNetworkDataWithVrfs(unittest.TestCase):
    """Tests to ensure formatter is working for sync devices 'ssot job'."""

    maxDiff = None

    @patch("nautobot_device_onboarding.nornir_plays.transform.GitRepository.objects.get")
    def setUp(self, mock_repo_get):
        # Load the application command_mapper files
        mock_repo_get.side_effect = GitRepository.DoesNotExist
        self.platform_parsing_info = add_platform_parsing_info()
        self.host = Host(
            name="198.51.100.1",
            hostname="198.51.100.1",
            port=22,
            username="username",
            password="password",  # nosec
            platform="",  # Purposedly setting as None since we will loop through a single host instance for other tests.
            connection_options={
                "netmiko": ConnectionOptions(
                    hostname="198.51.100.1",
                    port=22,
                    username="username",
                    password="password",  # nosec
                    platform="platform",
                )
            },
            defaults=Defaults(data={"sync_vlans": False, "sync_vrfs": True}),
        )

    def test_perform_data_extraction_simple_host_values(self):
        for platform in list(self.platform_parsing_info.keys()):
            self.host.platform = platform
            with self.subTest(msg=f"Testing host with platform {platform}"):
                self.assertEqual("198.51.100.1", self.host.name)
                self.assertFalse(self.host.defaults.data.get("sync_vlans"))
                self.assertTrue(self.host.defaults.data.get("sync_vrfs"))

    def test_perform_data_extraction_sync_network_data_with_vrfs(self):
        supported_platforms = list(self.platform_parsing_info.keys())
        for sync_only in SYNC_DEVICES_ONLY:
            supported_platforms.remove(sync_only)
        for platform in supported_platforms:
            self.host.platform = platform
            current_test_dir = f"{MOCK_DIR}/{platform}/"
            getters = find_files_by_prefix(current_test_dir, "command_getter")
            # NOTE: Cleanup later, should always require tests to be present
            if len(getters) > 0:
                with self.subTest(
                    msg=f"test_perform_data_extraction_sync_network_data_with_vrfs with platform {platform}"
                ):
                    for command_getter_file in getters:
                        try:
                            with open(
                                f"{MOCK_DIR}/{platform}/sync_network_data_with_vrfs/expected_result_{command_getter_file.split('_')[-1]}",
                                "r",
                                encoding="utf-8",
                            ) as expected_parsed:
                                expected_parsed_result = json.loads(expected_parsed.read())
                        except FileNotFoundError:
                            continue
                        with open(
                            f"{MOCK_DIR}/{platform}/{command_getter_file}", "r", encoding="utf-8"
                        ) as command_info:
                            command_outputs = json.loads(command_info.read())
                            actual_result = perform_data_extraction(
                                self.host,
                                self.platform_parsing_info[platform]["sync_network_data"],
                                command_outputs,
                                job_debug=False,
                            )
                            self.assertEqual(expected_parsed_result, actual_result)


class TestFormatterSyncNetworkDataWithVlans(unittest.TestCase):
    """Tests to ensure formatter is working for sync devices 'ssot job'."""

    maxDiff = None

    @patch("nautobot_device_onboarding.nornir_plays.transform.GitRepository.objects.get")
    def setUp(self, mock_repo_get):
        # Load the application command_mapper files
        mock_repo_get.side_effect = GitRepository.DoesNotExist
        self.platform_parsing_info = add_platform_parsing_info()
        self.host = Host(
            name="198.51.100.1",
            hostname="198.51.100.1",
            port=22,
            username="username",
            password="password",  # nosec
            platform="",  # Purposedly setting as None since we will loop through a single host instance for other tests.
            connection_options={
                "netmiko": ConnectionOptions(
                    hostname="198.51.100.1",
                    port=22,
                    username="username",
                    password="password",  # nosec
                    platform="platform",
                )
            },
            defaults=Defaults(data={"sync_vlans": True, "sync_vrfs": False}),
        )

    def test_perform_data_extraction_simple_host_values(self):
        for platform in list(self.platform_parsing_info.keys()):
            self.host.platform = platform
            with self.subTest(msg=f"Testing host with platform {platform}"):
                self.assertEqual("198.51.100.1", self.host.name)
                self.assertTrue(self.host.defaults.data.get("sync_vlans"))
                self.assertFalse(self.host.defaults.data.get("sync_vrfs"))

    def test_perform_data_extraction_sync_network_data_with_vlans(self):
        supported_platforms = list(self.platform_parsing_info.keys())
        for sync_only in SYNC_DEVICES_ONLY:
            supported_platforms.remove(sync_only)
        for platform in supported_platforms:
            self.host.platform = platform
            current_test_dir = f"{MOCK_DIR}/{platform}/"
            getters = find_files_by_prefix(current_test_dir, "command_getter")
            # NOTE: Cleanup later, should always require tests to be present
            if len(getters) > 0:
                with self.subTest(
                    msg=f"test_perform_data_extraction_sync_network_data_with_vlans with platform {platform}"
                ):
                    for command_getter_file in getters:
                        try:
                            with open(
                                f"{MOCK_DIR}/{platform}/sync_network_data_with_vlans/expected_result_{command_getter_file.split('_')[-1]}",
                                "r",
                                encoding="utf-8",
                            ) as expected_parsed:
                                expected_parsed_result = json.loads(expected_parsed.read())
                        except FileNotFoundError:
                            continue
                        with open(
                            f"{MOCK_DIR}/{platform}/{command_getter_file}", "r", encoding="utf-8"
                        ) as command_info:
                            command_outputs = json.loads(command_info.read())
                            actual_result = perform_data_extraction(
                                self.host,
                                self.platform_parsing_info[platform]["sync_network_data"],
                                command_outputs,
                                job_debug=False,
                            )
                            self.assertEqual(expected_parsed_result, actual_result)

    def test_perform_data_extraction_juniper_junos_vlans(self):
        """Junos VLANs are parsed from the device output, not left empty."""
        self.host.platform = "juniper_junos"
        with open(f"{MOCK_DIR}/juniper_junos/command_getter_result_7.json", "r", encoding="utf-8") as command_info:
            command_outputs = json.loads(command_info.read())
        self.assertTrue(command_outputs["show vlans | display json"], "fixture must exercise `show vlans` parsing")

        interfaces = perform_data_extraction(
            self.host,
            self.platform_parsing_info["juniper_junos"]["sync_network_data"],
            command_outputs,
            job_debug=False,
        )["interfaces"]

        access_port = interfaces["ge-0/0/27.0"]
        self.assertEqual("access", access_port["802.1Q_mode"])
        self.assertEqual({"id": "10", "name": "DESKTOPS"}, access_port["untagged_vlan"])
        self.assertEqual([], access_port["tagged_vlans"])
        trunk_port = interfaces["ge-0/0/34.0"]
        self.assertEqual("tagged", trunk_port["802.1Q_mode"])
        self.assertEqual({"id": "16", "name": "IT_MANAGEMENT"}, trunk_port["untagged_vlan"])
        self.assertEqual(
            [{"id": "20", "name": "STAFF_WIFI"}, {"id": "30", "name": "GUEST_WIFI"}], trunk_port["tagged_vlans"]
        )


class TestJunosVlanMap(unittest.TestCase):
    """The Junos `vlan_map` pre-processor against real `show vlans | display json` output."""

    @patch("nautobot_device_onboarding.nornir_plays.transform.GitRepository.objects.get")
    def setUp(self, mock_repo_get):
        mock_repo_get.side_effect = GitRepository.DoesNotExist
        pre_processor = add_platform_parsing_info()["juniper_junos"]["sync_network_data"]["pre_processor"]
        self.vlan_map_command = pre_processor["vlan_map"]["commands"][0]

    def _extract_vlan_map(self, command_output):
        _, vlan_map = extract_and_post_process(
            command_output,
            self.vlan_map_command,
            {"obj": "198.51.100.1", "original_host": "198.51.100.1"},
            self.vlan_map_command.get("iterable_type"),
            False,
        )
        return vlan_map

    def test_vlan_map_from_els_brief_output(self):
        """Anonymized capture from an EX virtual chassis on Junos 21.4 (issue #521)."""
        with open(
            f"{MOCK_DIR}/juniper_junos/show_vlans/command_output_els_brief.json", "r", encoding="utf-8"
        ) as command_info:
            command_output = json.loads(command_info.read())["show vlans | display json"]
        groups = command_output["l2ng-l2ald-vlan-instance-information"][0]["l2ng-l2ald-vlan-instance-group"]
        expected = {
            group["l2ng-l2rtb-vlan-tag"][0]["data"]: group["l2ng-l2rtb-vlan-name"][0]["data"] for group in groups
        }

        vlan_map = self._extract_vlan_map(command_output)

        self.assertEqual(58, len(vlan_map))
        self.assertEqual(expected, vlan_map)
        self.assertEqual("default", vlan_map["1"])

    def test_vlan_map_from_unsupported_output(self):
        """Output the jpath cannot parse produces an empty map instead of an error."""
        cases = {
            "legacy EX format": {"vlan-information": [{"vlan": [{"vlan-name": [{"data": "default"}]}]}]},
            "command not supported": "error: syntax error, expecting <command>: vlans",
        }
        for name, command_output in cases.items():
            with self.subTest(name):
                self.assertEqual({}, self._extract_vlan_map(command_output))


class TestCommandMapperJpaths(unittest.TestCase):
    """Every jpath in the bundled command mappers must be valid JMESPath."""

    @patch("nautobot_device_onboarding.nornir_plays.transform.GitRepository.objects.get")
    def test_all_jpaths_compile(self, mock_repo_get):
        """An invalid jpath is only reported when a device returns output, so check them all up front."""
        mock_repo_get.side_effect = GitRepository.DoesNotExist
        j2_env = get_django_env()
        context = {"current_key": "GigabitEthernet0/1.100", "obj": "198.51.100.1", "original_host": "198.51.100.1"}
        for platform, platform_info in add_platform_parsing_info().items():
            for job_type, fields in platform_info.items():
                command_entries = []
                for field_name, field_data in fields.items():
                    nested = field_data.items() if field_name == "pre_processor" else [(field_name, field_data)]
                    for name, data in nested:
                        commands = data["commands"] if isinstance(data["commands"], list) else [data["commands"]]
                        command_entries.extend((name, command) for command in commands)
                for name, command in command_entries:
                    with self.subTest(platform=platform, job_type=job_type, field=name, command=command["command"]):
                        rendered = j2_env.from_string(command["jpath"]).render(**context)
                        # jdiff strips its `$reference_key$` anchors before handing the path to jmespath.
                        jmespath.compile(jmespath_value_parser(rendered).replace("$", ""))


@unittest.skip(reason="Todo test sync network data with all options.")
class TestFormatterSyncNetworkDataAll(unittest.TestCase):
    """Tests to ensure formatter is working for sync devices 'ssot job'."""

    @patch("nautobot_device_onboarding.nornir_plays.transform.GitRepository.objects.get")
    def setUp(self, mock_repo_get):
        # Load the application command_mapper files
        mock_repo_get.side_effect = GitRepository.DoesNotExist
        self.platform_parsing_info = add_platform_parsing_info()
        self.host = Host(
            name="198.51.100.1",
            hostname="198.51.100.1",
            port=22,
            username="username",
            password="password",  # nosec
            platform="",  # Purposedly setting as None since we will loop through a single host instance for other tests.
            connection_options={
                "netmiko": ConnectionOptions(
                    hostname="198.51.100.1",
                    port=22,
                    username="username",
                    password="password",  # nosec
                    platform="platform",
                )
            },
            defaults=Defaults(data={"sync_vlans": True, "sync_vrfs": True}),
        )

    def test_perform_data_extraction_simple_host_values(self):
        for platform in list(self.platform_parsing_info.keys()):
            self.host.platform = platform
            with self.subTest(msg=f"Testing host with platform {platform}"):
                self.assertEqual("198.51.100.1", self.host.name)
                self.assertTrue(self.host.defaults.data.get("sync_vlans"))
                self.assertTrue(self.host.defaults.data.get("sync_vrfs"))

    def test_perform_data_extraction_sync_network_data_all(self):
        supported_platforms = list(self.platform_parsing_info.keys())
        for sync_only in SYNC_DEVICES_ONLY:
            supported_platforms.remove(sync_only)
        for platform in supported_platforms:
            self.host.platform = platform
            current_test_dir = f"{MOCK_DIR}/{platform}/"
            getters = find_files_by_prefix(current_test_dir, "command_getter")
            # NOTE: Cleanup later, should always require tests to be present
            if len(getters) > 0:
                with self.subTest(msg=f"test_perform_data_extraction_sync_network_data_all with platform {platform}"):
                    for command_getter_file in getters:
                        with open(
                            f"{MOCK_DIR}/{platform}/sync_network_data_all/expected_result_{command_getter_file.split('_')[-1]}",
                            "r",
                            encoding="utf-8",
                        ) as expected_parsed:
                            expected_parsed_result = json.loads(expected_parsed.read())
                        with open(
                            f"{MOCK_DIR}/{platform}/{command_getter_file}", "r", encoding="utf-8"
                        ) as command_info:
                            command_outputs = json.loads(command_info.read())
                            actual_result = perform_data_extraction(
                                self.host,
                                self.platform_parsing_info[platform]["sync_network_data"],
                                command_outputs,
                                job_debug=False,
                            )
                            self.assertEqual(expected_parsed_result, actual_result)


class TestFormatterSyncNetworkDataWithSoftware(unittest.TestCase):
    """Tests to ensure formatter is working for sync devices 'ssot job'."""

    @patch("nautobot_device_onboarding.nornir_plays.transform.GitRepository.objects.get")
    def setUp(self, mock_repo_get):
        # Load the application command_mapper files
        mock_repo_get.side_effect = GitRepository.DoesNotExist
        self.platform_parsing_info = add_platform_parsing_info()
        self.host = Host(
            name="198.51.100.1",
            hostname="198.51.100.1",
            port=22,
            username="username",
            password="password",  # nosec
            platform="",  # Purposedly setting as None since we will loop through a single host instance for other tests.
            connection_options={
                "netmiko": ConnectionOptions(
                    hostname="198.51.100.1",
                    port=22,
                    username="username",
                    password="password",  # nosec
                    platform="platform",
                )
            },
            defaults=Defaults(data={"sync_vlans": False, "sync_vrfs": False, "sync_software_version": True}),
        )

    def test_perform_data_extraction_simple_host_values(self):
        for platform in list(self.platform_parsing_info.keys()):
            self.host.platform = platform
            with self.subTest(msg=f"Testing host with platform {platform}"):
                self.assertEqual("198.51.100.1", self.host.name)
                self.assertFalse(self.host.defaults.data.get("sync_vlans"))
                self.assertFalse(self.host.defaults.data.get("sync_vrfs"))
                self.assertTrue(self.host.defaults.data.get("sync_software_version"))

    def test_perform_data_extraction_sync_network_data_with_software(self):
        supported_platforms = list(self.platform_parsing_info.keys())
        for sync_only in SYNC_DEVICES_ONLY:
            supported_platforms.remove(sync_only)
        for platform in supported_platforms:
            self.host.platform = platform
            current_test_dir = f"{MOCK_DIR}/{platform}/"
            getters = find_files_by_prefix(current_test_dir, "command_getter")
            # NOTE: Cleanup later, should always require tests to be present
            if len(getters) > 0:
                with self.subTest(
                    msg=f"test_perform_data_extraction_sync_network_data_with_software with platform {platform}"
                ):
                    for command_getter_file in getters:
                        try:
                            with open(
                                f"{MOCK_DIR}/{platform}/sync_network_data_with_software/expected_result_{command_getter_file.split('_')[-1]}",
                                "r",
                                encoding="utf-8",
                            ) as expected_parsed:
                                expected_parsed_result = json.loads(expected_parsed.read())
                        except FileNotFoundError:
                            continue
                        with open(
                            f"{MOCK_DIR}/{platform}/{command_getter_file}", "r", encoding="utf-8"
                        ) as command_info:
                            command_outputs = json.loads(command_info.read())
                            actual_result = perform_data_extraction(
                                self.host,
                                self.platform_parsing_info[platform]["sync_network_data"],
                                command_outputs,
                                job_debug=False,
                            )
                            self.assertEqual(expected_parsed_result, actual_result)


class TestFormatterSyncNetworkDataConfigContext(unittest.TestCase):
    """Tests for the config_context reserved-key extraction in perform_data_extraction."""

    def setUp(self):
        # Only the config_context section is exercised. The shipped mappers intentionally do not
        # include a config_context block, so source it from the mock cisco_ios mapper fixture.
        with open(
            os.path.join(MOCK_DIR, "command_mappers", "mock_cisco_ios.yml"), "r", encoding="utf-8"
        ) as mapper_file:
            mock_mapper = yaml.safe_load(mapper_file)
        self.config_context_mapper = {"config_context": mock_mapper["sync_network_data"]["config_context"]}
        self.command_outputs = {
            "show ip ospf neighbor": [
                {
                    "neighbor_id": "2.2.2.2",
                    "priority": "1",
                    "state": "FULL/DR",
                    "dead_time": "00:00:39",
                    "ip_address": "10.0.0.2",
                    "interface": "GigabitEthernet0/1",
                },
                {
                    "neighbor_id": "1.1.1.1",
                    "priority": "1",
                    "state": "FULL/BDR",
                    "dead_time": "00:00:38",
                    "ip_address": "10.0.0.1",
                    "interface": "GigabitEthernet0/0",
                },
            ],
            # parser: raw stores the output under a "raw" key.
            "show running-config | include snmp-server community": {
                "raw": "snmp-server community public RO\nsnmp-server community private RW\n"
            },
        }

    def _make_host(self, sync_config_context):
        return Host(
            name="198.51.100.1",
            hostname="198.51.100.1",
            port=22,
            username="username",
            password="password",  # nosec
            platform="cisco_ios",
            defaults=Defaults(data={"sync_config_context": sync_config_context}),
        )

    def test_config_context_extracted_when_enabled(self):
        host = self._make_host(sync_config_context=True)
        result = perform_data_extraction(host, self.config_context_mapper, self.command_outputs, job_debug=False)
        expected = {
            "config_context": {
                "ip_ospf_neighbors": [
                    {
                        "neighbor_id": "1.1.1.1",
                        "ip_address": "10.0.0.1",
                        "interface": "GigabitEthernet0/0",
                        "state": "FULL/BDR",
                    },
                    {
                        "neighbor_id": "2.2.2.2",
                        "ip_address": "10.0.0.2",
                        "interface": "GigabitEthernet0/1",
                        "state": "FULL/DR",
                    },
                ],
                "snmp_communities": [
                    {"community": "snmp-server community private RW"},
                    {"community": "snmp-server community public RO"},
                ],
            }
        }
        self.assertEqual(expected, result)

    def test_config_context_omitted_when_disabled(self):
        host = self._make_host(sync_config_context=False)
        result = perform_data_extraction(host, self.config_context_mapper, self.command_outputs, job_debug=False)
        self.assertNotIn("config_context", result)

    def test_config_context_is_json_round_trippable(self):
        host = self._make_host(sync_config_context=True)
        result = perform_data_extraction(host, self.config_context_mapper, self.command_outputs, job_debug=False)
        self.assertEqual(json.loads(json.dumps(result)), result)

    def test_config_context_empty_when_device_has_no_data(self):
        """A device with no OSPF neighbors / no SNMP communities yields stable empty subfields."""
        host = self._make_host(sync_config_context=True)
        empty_outputs = {
            "show ip ospf neighbor": [],
            "show running-config | include snmp-server community": {"raw": ""},
        }
        result = perform_data_extraction(host, self.config_context_mapper, empty_outputs, job_debug=False)
        self.assertEqual(result, {"config_context": {"ip_ospf_neighbors": [], "snmp_communities": []}})
        # The empty shape must round-trip so the next sync diffs clean instead of perpetually updating.
        self.assertEqual(json.loads(json.dumps(result)), result)

    def test_config_context_missing_command_output_does_not_raise(self):
        """A subfield whose command failed/was not returned is skipped to an empty result, not a KeyError."""
        host = self._make_host(sync_config_context=True)
        # The SNMP command output is absent entirely (command failed or unsupported on the device).
        partial_outputs = {"show ip ospf neighbor": self.command_outputs["show ip ospf neighbor"]}
        result = perform_data_extraction(host, self.config_context_mapper, partial_outputs, job_debug=False)
        # The missing subfield normalizes to an empty list...
        self.assertEqual(result["config_context"]["snmp_communities"], [])
        # ...while the subfield that did return data is still populated.
        self.assertEqual(len(result["config_context"]["ip_ospf_neighbors"]), 2)
