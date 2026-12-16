"""Test for nornir plays in command_getter."""

import os
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import yaml
from django.conf import settings
from django.test import override_settings
from nautobot.apps.testing import TransactionTestCase
from nautobot.extras.choices import SecretsGroupAccessTypeChoices, SecretsGroupSecretTypeChoices
from nautobot.extras.models import Secret, SecretsGroup, SecretsGroupAssociation
from netmiko.exceptions import NetmikoAuthenticationException, NetmikoTimeoutException
from nornir.core.exceptions import NornirSubTaskError
from nornir.core.task import Result

from nautobot_device_onboarding import NautobotDeviceOnboardingConfig
from nautobot_device_onboarding.nornir_plays.command_getter import (
    _get_commands_to_run,
    _parse_credentials,
    netmiko_send_commands,
)
from nautobot_device_onboarding.nornir_plays.logger import NornirLogger

MOCK_DIR = os.path.join("nautobot_device_onboarding", "tests", "mock")


class TestNetmikoEnableModeConfiguration(unittest.TestCase):
    """Test the Netmiko enable mode configuration defaults."""

    def test_enable_mode_platforms_default_to_empty_list(self):
        """Ensure enable mode remains opt-in by default."""
        self.assertEqual(NautobotDeviceOnboardingConfig.default_settings["netmiko_enable_mode_platforms"], [])

    def _run_single_raw_command(self, platform, enabled_platforms, host_data=None):
        task = MagicMock()
        task.host.name = "test-host"
        task.host.hostname = "198.51.100.1"
        task.host.port = 22
        task.host.platform = platform
        task.host.data = host_data or {}
        task.host.data["platform_parsing_info"] = {}
        task.results = [MagicMock()]
        task.run.return_value.result = "show version output"
        job = SimpleNamespace(connectivity_test=False, debug=False, fail_job_on_task_failure=False)
        yaml_data = {
            platform: {"sync_devices": {"hostname": {"commands": {"command": "show version", "parser": "raw"}}}}
        }
        logger = MagicMock(name="logger")

        with override_settings(
            PLUGINS_CONFIG={
                **settings.PLUGINS_CONFIG,
                "nautobot_device_onboarding": {"netmiko_enable_mode_platforms": enabled_platforms},
            }
        ):
            with patch(
                "nautobot_device_onboarding.nornir_plays.command_getter.get_all_network_driver_mappings",
                return_value={platform: {}},
            ):
                with patch(
                    "nautobot_device_onboarding.nornir_plays.command_getter._get_commands_to_run",
                    return_value=[{"command": "show version", "parser": "raw"}],
                ):
                    netmiko_send_commands(task, yaml_data, "sync_devices", logger, job)
        return task.run.call_args.kwargs["enable"], logger

    def test_empty_allow_list_disables_enable_mode(self):
        enable, _ = self._run_single_raw_command("cisco_ios", [])
        self.assertFalse(enable)

    def test_listed_nautobot_platform_name_enables_enable_mode(self):
        enable, logger = self._run_single_raw_command(
            "cisco_ios", ["cisco_c2960"], {"nautobot_platform_name": "cisco_c2960"}
        )
        self.assertTrue(enable)
        logger.info.assert_called_once_with("test-host: Nautobot Platform 'cisco_c2960' enable mode: enabled")

    def test_unlisted_nautobot_platform_name_sharing_transport_disables_enable_mode(self):
        enable, logger = self._run_single_raw_command(
            "cisco_ios", ["cisco_c2960"], {"nautobot_platform_name": "cisco_c3850"}
        )
        self.assertFalse(enable)
        logger.info.assert_not_called()
        logger.debug.assert_any_call("test-host: Nautobot Platform 'cisco_c3850' enable mode: disabled")

    def test_orm_inventory_platform_name_enables_enable_mode(self):
        device = SimpleNamespace(platform=SimpleNamespace(name="cisco_c2960"))
        enable, logger = self._run_single_raw_command("cisco_ios", ["cisco_c2960"], {"obj": device})
        self.assertTrue(enable)
        logger.info.assert_called_once_with("test-host: Nautobot Platform 'cisco_c2960' enable mode: enabled")

    def test_missing_nautobot_platform_name_disables_enable_mode(self):
        enable, logger = self._run_single_raw_command("cisco_ios", ["cisco_c2960"], {})
        self.assertFalse(enable)
        logger.info.assert_not_called()
        logger.debug.assert_any_call("test-host: Nautobot Platform unavailable; enable mode: disabled")

    def test_string_configured_platform_enables_exact_match(self):
        enable, logger = self._run_single_raw_command(
            "cisco_ios", "cisco_c2960", {"nautobot_platform_name": "cisco_c2960"}
        )
        self.assertTrue(enable)
        logger.info.assert_called_once_with("test-host: Nautobot Platform 'cisco_c2960' enable mode: enabled")

    def test_string_configured_platform_does_not_substring_match(self):
        enable, logger = self._run_single_raw_command("cisco_ios", "cisco_c2960", {"nautobot_platform_name": "cisco"})
        self.assertFalse(enable)
        logger.info.assert_not_called()
        logger.debug.assert_any_call("test-host: Nautobot Platform 'cisco' enable mode: disabled")

    def test_none_configured_platforms_disables_enable_mode(self):
        enable, logger = self._run_single_raw_command("cisco_ios", None, {"nautobot_platform_name": "cisco_c2960"})
        self.assertFalse(enable)
        logger.info.assert_not_called()
        logger.debug.assert_any_call("test-host: Nautobot Platform 'cisco_c2960' enable mode: disabled")


class TestGetCommandsToRun(unittest.TestCase):
    """Test the ability to get the proper commands to run."""

    def setUp(self):
        with open(f"{MOCK_DIR}/command_mappers/mock_cisco_ios.yml", "r", encoding="utf-8") as mock_file_data:
            self.expected_data = yaml.safe_load(mock_file_data)

    def test_deduplicate_command_list_sync_devices(self):
        """Test dedup on sync_devices ssot job."""
        get_commands_to_run = _get_commands_to_run(
            self.expected_data["sync_devices"],
            sync_vlans=False,
            sync_vrfs=False,
            sync_cables=False,
            sync_software_version=False,
        )
        expected_commands_to_run = [
            {"command": "show version", "jpath": "[*].hostname", "parser": "textfsm"},
            {
                "command": "show interfaces",
                "jpath": "[?ip_address=='{{ obj }}'].{name: interface, enabled: link_status}",
                "parser": "textfsm",
                "post_processor": "{{ (obj | selectattr('enabled', 'eq', 'up') | list | first ).name }}",
            },
        ]
        self.assertEqual(get_commands_to_run, expected_commands_to_run)

    def test_deduplicate_command_list_sync_data_no_vrfs_no_vlans(self):
        """Test dedup on sync_network_data ssot job."""
        get_commands_to_run = _get_commands_to_run(
            self.expected_data["sync_network_data"],
            sync_vlans=False,
            sync_vrfs=False,
            sync_cables=False,
            sync_software_version=False,
        )
        expected_commands_to_run = [
            {"command": "show version", "parser": "textfsm", "jpath": "[*].serial[]"},
            {
                "command": "show interfaces",
                "parser": "textfsm",
                "jpath": "[*].interface",
                "post_processor": "{% set result={} %}{% for interface in obj %}{{ result.update({interface: {}}) or '' }}{% endfor %}{{ result | tojson }}",
            },
            {
                "command": "show interfaces switchport",
                "parser": "textfsm",
                "jpath": "[?interface=='{{ current_key | abbreviated_interface_name }}'].{admin_mode: admin_mode, mode: mode, trunking_vlans: trunking_vlans}",
                "post_processor": "{{ obj | interface_mode_logic }}",
                "iterable_type": "str",
            },
            {
                "command": "show etherchannel summary",
                "parser": "textfsm",
                "jpath": "[?contains(@.member_interface, `{{ current_key | abbreviated_interface_name }}`)].bundle_name",
                "post_processor": "{% if obj | length > 0 %}{{ obj[0] | canonical_interface_name }}{% else %}{{ obj }}{% endif %}",
                "iterable_type": "str",
            },
        ]
        self.assertEqual(get_commands_to_run, expected_commands_to_run)

    def test_deduplicate_command_list_sync_data_with_vrfs_no_vlans(self):
        """Test dedup on sync_network_data ssot job."""
        get_commands_to_run = _get_commands_to_run(
            self.expected_data["sync_network_data"],
            sync_vlans=False,
            sync_vrfs=True,
            sync_cables=False,
            sync_software_version=False,
        )
        expected_commands_to_run = [
            {"command": "show version", "parser": "textfsm", "jpath": "[*].serial[]"},
            {
                "command": "show interfaces",
                "parser": "textfsm",
                "jpath": "[*].interface",
                "post_processor": "{% set result={} %}{% for interface in obj %}{{ result.update({interface: {}}) or '' }}{% endfor %}{{ result | tojson }}",
            },
            {
                "command": "show interfaces switchport",
                "parser": "textfsm",
                "jpath": "[?interface=='{{ current_key | abbreviated_interface_name }}'].{admin_mode: admin_mode, mode: mode, trunking_vlans: trunking_vlans}",
                "post_processor": "{{ obj | interface_mode_logic }}",
                "iterable_type": "str",
            },
            {
                "command": "show etherchannel summary",
                "parser": "textfsm",
                "jpath": "[?contains(@.member_interface, `{{ current_key | abbreviated_interface_name }}`)].bundle_name",
                "post_processor": "{% if obj | length > 0 %}{{ obj[0] | canonical_interface_name }}{% else %}{{ obj }}{% endif %}",
                "iterable_type": "str",
            },
            {
                "command": "show ip interface",
                "parser": "textfsm",
                "jpath": "[?interface=='{{ current_key }}'].{name:vrf}",
                "post_processor": "{% if obj | length > 0 %}{{ obj[0] | key_exist_or_default('name') | tojson }}{% else %}{{ obj }}{% endif %}",
                "iterable_type": "dict",
            },
        ]
        self.assertEqual(get_commands_to_run, expected_commands_to_run)

    def test_deduplicate_command_list_sync_data_no_vrfs_with_vlans(self):
        """Test dedup on sync_network_data ssot job."""
        get_commands_to_run = _get_commands_to_run(
            self.expected_data["sync_network_data"],
            sync_vlans=True,
            sync_vrfs=False,
            sync_cables=False,
            sync_software_version=False,
        )
        expected_commands_to_run = [
            {"command": "show vlan", "parser": "textfsm", "jpath": "[*].{id: vlan_id, name: vlan_name}"},
            {"command": "show version", "parser": "textfsm", "jpath": "[*].serial[]"},
            {
                "command": "show interfaces",
                "parser": "textfsm",
                "jpath": "[*].interface",
                "post_processor": "{% set result={} %}{% for interface in obj %}{{ result.update({interface: {}}) or '' }}{% endfor %}{{ result | tojson }}",
            },
            {
                "command": "show interfaces switchport",
                "parser": "textfsm",
                "jpath": "[?interface=='{{ current_key | abbreviated_interface_name }}'].{admin_mode: admin_mode, mode: mode, trunking_vlans: trunking_vlans}",
                "post_processor": "{{ obj | interface_mode_logic }}",
                "iterable_type": "str",
            },
            {
                "command": "show etherchannel summary",
                "parser": "textfsm",
                "jpath": "[?contains(@.member_interface, `{{ current_key | abbreviated_interface_name }}`)].bundle_name",
                "post_processor": "{% if obj | length > 0 %}{{ obj[0] | canonical_interface_name }}{% else %}{{ obj }}{% endif %}",
                "iterable_type": "str",
            },
        ]
        self.assertEqual(get_commands_to_run, expected_commands_to_run)

    def test_deduplicate_command_list_sync_data_with_vrfs_and_vlans(self):
        """Test dedup on sync_network_data ssot job."""
        get_commands_to_run = _get_commands_to_run(
            self.expected_data["sync_network_data"],
            sync_vlans=True,
            sync_vrfs=True,
            sync_cables=False,
            sync_software_version=False,
        )
        expected_commands_to_run = [
            {"command": "show vlan", "parser": "textfsm", "jpath": "[*].{id: vlan_id, name: vlan_name}"},
            {"command": "show version", "parser": "textfsm", "jpath": "[*].serial[]"},
            {
                "command": "show interfaces",
                "parser": "textfsm",
                "jpath": "[*].interface",
                "post_processor": "{% set result={} %}{% for interface in obj %}{{ result.update({interface: {}}) or '' }}{% endfor %}{{ result | tojson }}",
            },
            {
                "command": "show interfaces switchport",
                "parser": "textfsm",
                "jpath": "[?interface=='{{ current_key | abbreviated_interface_name }}'].{admin_mode: admin_mode, mode: mode, trunking_vlans: trunking_vlans}",
                "post_processor": "{{ obj | interface_mode_logic }}",
                "iterable_type": "str",
            },
            {
                "command": "show etherchannel summary",
                "parser": "textfsm",
                "jpath": "[?contains(@.member_interface, `{{ current_key | abbreviated_interface_name }}`)].bundle_name",
                "post_processor": "{% if obj | length > 0 %}{{ obj[0] | canonical_interface_name }}{% else %}{{ obj }}{% endif %}",
                "iterable_type": "str",
            },
            {
                "command": "show ip interface",
                "parser": "textfsm",
                "jpath": "[?interface=='{{ current_key }}'].{name:vrf}",
                "post_processor": "{% if obj | length > 0 %}{{ obj[0] | key_exist_or_default('name') | tojson }}{% else %}{{ obj }}{% endif %}",
                "iterable_type": "dict",
            },
        ]
        self.assertEqual(get_commands_to_run, expected_commands_to_run)

    def test_deduplicate_command_list_sync_data_cables(self):
        get_commands_to_run = _get_commands_to_run(
            self.expected_data["sync_network_data"],
            sync_vlans=False,
            sync_vrfs=False,
            sync_cables=True,
            sync_software_version=False,
        )
        expected_commands_to_run = [
            {"command": "show version", "parser": "textfsm", "jpath": "[*].serial[]"},
            {
                "command": "show interfaces",
                "parser": "textfsm",
                "jpath": "[*].interface",
                "post_processor": "{% set result={} %}{% for interface in obj %}{{ result.update({interface: {}}) or '' }}{% endfor %}{{ result | tojson }}",
            },
            {
                "command": "show interfaces switchport",
                "parser": "textfsm",
                "jpath": "[?interface=='{{ current_key | abbreviated_interface_name }}'].{admin_mode: admin_mode, mode: mode, trunking_vlans: trunking_vlans}",
                "post_processor": "{{ obj | interface_mode_logic }}",
                "iterable_type": "str",
            },
            {
                "command": "show etherchannel summary",
                "parser": "textfsm",
                "jpath": "[?contains(@.member_interface, `{{ current_key | abbreviated_interface_name }}`)].bundle_name",
                "post_processor": "{% if obj | length > 0 %}{{ obj[0] | canonical_interface_name }}{% else %}{{ obj }}{% endif %}",
                "iterable_type": "str",
            },
            {
                "command": "show cdp neighbors detail",
                "parser": "textfsm",
                "jpath": "[*].{local_interface:local_interface, remote_interface:neighbor_interface, remote_device:neighbor_name}",
            },
        ]
        self.assertEqual(get_commands_to_run, expected_commands_to_run)


@patch("nautobot_device_onboarding.nornir_plays.command_getter.NornirLogger", MagicMock())
class TestSSHCredParsing(TransactionTestCase):
    """Tests against the _parse_credentials helper function."""

    databases = ("default", "job_logs")

    def setUp(self):  # pylint: disable=invalid-name
        """Initialize test case."""
        _parse_credentials.cache_clear()
        username_secret, _ = Secret.objects.get_or_create(
            name="username", provider="environment-variable", parameters={"variable": "DEVICE_USER"}
        )
        password_secret, _ = Secret.objects.get_or_create(
            name="password", provider="environment-variable", parameters={"variable": "DEVICE_PASS"}
        )
        enable_secret, _ = Secret.objects.get_or_create(
            name="enable_secret", provider="environment-variable", parameters={"variable": "DEVICE_SECRET"}
        )
        self.secrets_group, _ = SecretsGroup.objects.get_or_create(name="test secrets group")
        SecretsGroupAssociation.objects.get_or_create(
            secrets_group=self.secrets_group,
            secret=username_secret,
            access_type=SecretsGroupAccessTypeChoices.TYPE_GENERIC,
            secret_type=SecretsGroupSecretTypeChoices.TYPE_USERNAME,
        )
        SecretsGroupAssociation.objects.get_or_create(
            secrets_group=self.secrets_group,
            secret=password_secret,
            access_type=SecretsGroupAccessTypeChoices.TYPE_GENERIC,
            secret_type=SecretsGroupSecretTypeChoices.TYPE_PASSWORD,
        )
        # Create a separate secrets group with enable secret for testing
        self.secrets_group_with_secret, _ = SecretsGroup.objects.get_or_create(name="test secrets group with enable")
        SecretsGroupAssociation.objects.get_or_create(
            secrets_group=self.secrets_group_with_secret,
            secret=username_secret,
            access_type=SecretsGroupAccessTypeChoices.TYPE_GENERIC,
            secret_type=SecretsGroupSecretTypeChoices.TYPE_USERNAME,
        )
        SecretsGroupAssociation.objects.get_or_create(
            secrets_group=self.secrets_group_with_secret,
            secret=password_secret,
            access_type=SecretsGroupAccessTypeChoices.TYPE_GENERIC,
            secret_type=SecretsGroupSecretTypeChoices.TYPE_PASSWORD,
        )
        SecretsGroupAssociation.objects.get_or_create(
            secrets_group=self.secrets_group_with_secret,
            secret=enable_secret,
            access_type=SecretsGroupAccessTypeChoices.TYPE_GENERIC,
            secret_type=SecretsGroupSecretTypeChoices.TYPE_SECRET,
        )

    @patch.dict(os.environ, {"DEVICE_USER": "admin", "DEVICE_PASS": "worstP$$w0rd"})
    def test_parse_user_and_pass(self):
        """Extract correct user and password from secretgroup env-vars, enable secret is None when not defined."""
        assert _parse_credentials(
            secrets_group=self.secrets_group, logger=NornirLogger(job_result=MagicMock(), log_level=1)
        ) == (
            "admin",
            "worstP$$w0rd",
            None,
        )

    @patch.dict(os.environ, {"DEVICE_USER": "admin", "DEVICE_PASS": "worstP$$w0rd", "DEVICE_SECRET": "enableP$$w0rd"})
    def test_parse_user_pass_and_secret(self):
        """Extract correct user, password, and enable secret from secretgroup env-vars"""
        assert _parse_credentials(
            secrets_group=self.secrets_group_with_secret, logger=NornirLogger(job_result=MagicMock(), log_level=1)
        ) == (
            "admin",
            "worstP$$w0rd",
            "enableP$$w0rd",
        )

    @patch.dict(os.environ, {"DEVICE_USER": "admin"})
    def test_parse_user_missing_pass(self):
        """Extract just the username without bailing out if password is missing"""
        mock_job_result = MagicMock()
        assert _parse_credentials(
            secrets_group=self.secrets_group, logger=NornirLogger(job_result=mock_job_result, log_level=1)
        ) == ("admin", None, None)
        mock_job_result.log.assert_called_with("Missing credentials for ['password']", level_choice="debug")

    def test_parse_credentials_logs_warnings_on_errors(self):
        """Log warnings when secret retrieval raises unexpected exceptions for credentials or enable secret."""
        mock_secrets_group = MagicMock()
        mock_secrets_group.name = "failing secrets group"
        mock_secrets_group.get_secret_value.side_effect = [
            RuntimeError("username lookup error"),
            RuntimeError("secret lookup error"),
        ]
        mock_logger = MagicMock()

        result = _parse_credentials(secrets_group=mock_secrets_group, logger=mock_logger)

        self.assertEqual(result, (None, None, None))
        mock_logger.warning.assert_any_call(
            "Error processing credentials from secrets group failing secrets group: username lookup error"
        )
        mock_logger.warning.assert_any_call(
            "Error processing enable secret from secrets group failing secrets group: secret lookup error"
        )

    @patch(
        "nautobot_device_onboarding.nornir_plays.command_getter.settings",
        MagicMock(NAPALM_USERNAME="napalm_admin", NAPALM_PASSWORD="napalmP$$w0rd"),
    )
    def test_parse_napalm_creds(self):
        """When no secrets group is provided, fallback to napalm creds and return None for enable secret."""
        assert _parse_credentials(secrets_group=None, logger=NornirLogger(job_result=None, log_level=1)) == (
            "napalm_admin",
            "napalmP$$w0rd",
            None,
        )


class TestNetmikoSendCommandsEarlyReturns(unittest.TestCase):
    """Pin the failure messages emitted by `netmiko_send_commands` early-return paths.

    These were silently dropped before `close_threaded_db_connections` was fixed to
    return the wrapped function's value; without that fix every assertion below sees
    `None` instead of a `Result`.
    """

    def test_no_platform_returns_failed_result(self):
        task = MagicMock()
        task.host.name = "test-host"
        task.host.platform = None

        result = netmiko_send_commands(task, {}, "sync_devices", MagicMock(), MagicMock())

        self.assertIsInstance(result, Result)
        self.assertTrue(result.failed)
        self.assertEqual(result.result, "test-host has no platform set.")

    def test_unsupported_platform_returns_failed_result(self):
        task = MagicMock()
        task.host.name = "test-host"
        task.host.platform = "made_up_platform"

        result = netmiko_send_commands(task, {}, "sync_devices", MagicMock(), MagicMock())

        self.assertIsInstance(result, Result)
        self.assertTrue(result.failed)
        self.assertEqual(result.result, "test-host has a unsupported platform set.")

    def test_missing_yaml_definitions_returns_failed_result(self):
        # paloalto_panos ships with `sync_devices` but no `sync_network_data` definitions,
        # so requesting the latter should hit the missing-definitions branch.
        task = MagicMock()
        task.host.name = "test-host"
        task.host.platform = "paloalto_panos"
        yaml_data = {"paloalto_panos": {"sync_devices": {"hostname": {"commands": []}}}}

        result = netmiko_send_commands(task, yaml_data, "sync_network_data", MagicMock(), MagicMock())

        self.assertIsInstance(result, Result)
        self.assertTrue(result.failed)
        self.assertEqual(result.result, "test-host has missing definitions in command_mapper YAML file.")

    @patch("nautobot_device_onboarding.nornir_plays.command_getter.tcp_ping", MagicMock(return_value=False))
    def test_tcp_ping_failure_returns_failed_result(self):
        task = MagicMock()
        task.host.name = "test-host"
        task.host.hostname = "198.51.100.1"
        task.host.port = 22
        task.host.platform = "cisco_ios"
        nautobot_job = MagicMock()
        nautobot_job.connectivity_test = True
        yaml_data = {"cisco_ios": {"sync_devices": {"command": "show version", "parser": "raw"}}}

        result = netmiko_send_commands(task, yaml_data, "sync_devices", MagicMock(), nautobot_job)

        self.assertIsInstance(result, Result)
        self.assertTrue(result.failed)
        self.assertEqual(result.result, "test-host failed connectivity check via tcp_ping.")

    @patch(
        "nautobot_device_onboarding.nornir_plays.command_getter._get_commands_to_run",
        MagicMock(return_value=[{"command": "show version", "parser": "raw"}]),
    )
    def test_netmiko_authentication_exception_returns_failed_result(self):
        task = MagicMock()
        task.host.name = "test-host"
        task.host.platform = "cisco_ios"
        task.host.data = {}
        sub_result = MagicMock()
        sub_result.exception = NetmikoAuthenticationException()
        task.results = [sub_result]
        task.run.side_effect = NornirSubTaskError(task=task, result=MagicMock())
        nautobot_job = MagicMock()
        nautobot_job.connectivity_test = False
        nautobot_job.fail_job_on_task_failure = False
        yaml_data = {"cisco_ios": {"sync_devices": {"command": "show version", "parser": "raw"}}}

        result = netmiko_send_commands(task, yaml_data, "sync_devices", MagicMock(), nautobot_job)

        self.assertIsInstance(result, Result)
        self.assertTrue(result.failed)
        self.assertEqual(result.result, "test-host failed authentication.")

    @patch(
        "nautobot_device_onboarding.nornir_plays.command_getter._get_commands_to_run",
        MagicMock(return_value=[{"command": "show version", "parser": "raw"}]),
    )
    def test_netmiko_timeout_exception_returns_failed_result(self):
        task = MagicMock()
        task.host.name = "test-host"
        task.host.platform = "cisco_ios"
        task.host.data = {}
        sub_result = MagicMock()
        sub_result.exception = NetmikoTimeoutException()
        task.results = [sub_result]
        task.run.side_effect = NornirSubTaskError(task=task, result=MagicMock())
        nautobot_job = MagicMock()
        nautobot_job.connectivity_test = False
        nautobot_job.fail_job_on_task_failure = False
        yaml_data = {"cisco_ios": {"sync_devices": {"command": "show version", "parser": "raw"}}}

        result = netmiko_send_commands(task, yaml_data, "sync_devices", MagicMock(), nautobot_job)

        self.assertIsInstance(result, Result)
        self.assertTrue(result.failed)
        self.assertEqual(result.result, "test-host SSH Timeout Occured.")

    @patch(
        "nautobot_device_onboarding.nornir_plays.command_getter._get_commands_to_run",
        MagicMock(
            return_value=[
                {"command": "show version", "parser": "raw"},
                {"command": "show interfaces", "parser": "raw"},
            ]
        ),
    )
    def test_enable_mode_failure_returns_failed_result_and_stops_remaining_commands(self):
        task = MagicMock()
        task.host.name = "test-host"
        task.host.platform = "cisco_ios"
        task.host.data = {"nautobot_platform_name": "cisco_c2960"}
        sub_result = MagicMock()
        sub_result.exception = ValueError(
            "Failed to enter enable mode. Please ensure you pass the 'secret' argument to ConnectHandler."
        )
        task.results = [sub_result]
        task.run.side_effect = NornirSubTaskError(task=task, result=MagicMock())
        nautobot_job = MagicMock()
        nautobot_job.connectivity_test = False
        nautobot_job.fail_job_on_task_failure = False
        yaml_data = {"cisco_ios": {"sync_devices": {"command": "show version", "parser": "raw"}}}

        with override_settings(
            PLUGINS_CONFIG={
                **settings.PLUGINS_CONFIG,
                "nautobot_device_onboarding": {"netmiko_enable_mode_platforms": ["cisco_c2960"]},
            }
        ):
            result = netmiko_send_commands(task, yaml_data, "sync_devices", MagicMock(), nautobot_job)

        self.assertIsInstance(result, Result)
        self.assertTrue(result.failed)
        self.assertEqual(result.result, "test-host failed to enter enable mode. Verify the enable secret.")
        self.assertEqual(task.run.call_count, 1)

    @patch(
        "nautobot_device_onboarding.nornir_plays.command_getter._get_commands_to_run",
        MagicMock(
            return_value=[
                {"command": "show version", "parser": "raw"},
                {"command": "show interfaces", "parser": "raw"},
            ]
        ),
    )
    def test_value_error_without_enable_mode_does_not_fail_early(self):
        task = MagicMock()
        task.host.name = "test-host"
        task.host.platform = "cisco_ios"
        task.host.data = {}
        sub_result_1 = MagicMock()
        sub_result_1.exception = ValueError("Failed to enter enable mode.")
        sub_result_2 = MagicMock()
        sub_result_2.exception = ValueError("Failed to enter enable mode.")
        task.results = [sub_result_1, sub_result_2]
        task.run.side_effect = NornirSubTaskError(task=task, result=MagicMock())
        nautobot_job = MagicMock()
        nautobot_job.connectivity_test = False
        nautobot_job.fail_job_on_task_failure = False
        yaml_data = {"cisco_ios": {"sync_devices": {"command": "show version", "parser": "raw"}}}

        result = netmiko_send_commands(task, yaml_data, "sync_devices", MagicMock(), nautobot_job)

        self.assertIsNone(result)
        self.assertEqual(task.run.call_count, 2)
        self.assertEqual(task.results[0].result, [])
        self.assertFalse(task.results[0].failed)
        self.assertEqual(task.results[1].result, [])
        self.assertFalse(task.results[1].failed)
