"""Test ability to create an inventory."""

import unittest
from unittest.mock import MagicMock, patch

from nautobot.dcim.models import Platform

from nautobot_device_onboarding.nornir_plays.inventory_creator import _set_inventory, guess_netmiko_device_type


class TestInventoryCreator(unittest.TestCase):
    """Test ability to create an inventory."""

    def setUp(self) -> None:
        self.host_ip = "198.51.100.1"
        self.hostname = "router1.example.com"
        self.username = "admin"
        self.password = "password"  # nosec
        self.port = 22
        self.platform = Platform(name="cisco_c2960", network_driver="cisco_xe")

    @patch("nautobot_device_onboarding.nornir_plays.inventory_creator.SSHDetect")
    def test_guess_device_type_success(self, mock_sshdetect):
        mock_sshdetect.return_value.autodetect.return_value = "cisco_ios"
        device_type, exception = guess_netmiko_device_type(self.hostname, self.username, self.password, self.port)
        self.assertEqual(device_type, "cisco_ios")
        self.assertIsNone(exception)

    @patch("nautobot_device_onboarding.nornir_plays.inventory_creator.SSHDetect")
    def test_guess_device_type_exception(self, mock_sshdetect):
        mock_sshdetect.return_value.autodetect.side_effect = Exception("SSH Connection Failed")
        device_type, exception = guess_netmiko_device_type(self.hostname, self.username, self.password, self.port)
        self.assertIsNone(device_type)
        self.assertIsInstance(exception, Exception)

    @patch("nautobot_device_onboarding.nornir_plays.inventory_creator.SSHDetect")
    def test_set_inventory_no_platform(self, mock_sshdetect):
        mock_sshdetect.return_value.autodetect.return_value = "cisco_ios"
        inv, exception = _set_inventory(self.host_ip, None, self.port, self.username, self.password)

        self.assertEqual(inv["198.51.100.1"].platform, "cisco_ios")
        self.assertNotIn("nautobot_platform_name", inv["198.51.100.1"].data)
        self.assertIsNone(exception)

    def test_set_inventory_specified_platform_preserves_platform_name(self):
        inv, exception = _set_inventory(self.host_ip, self.platform, self.port, self.username, self.password)
        self.assertEqual(inv["198.51.100.1"].platform, "cisco_xe")
        self.assertEqual(inv["198.51.100.1"].data["nautobot_platform_name"], "cisco_c2960")
        self.assertNotIn("nautobot_platform_slug", inv["198.51.100.1"].data)
        self.assertIsNone(exception)

    @patch("nautobot_device_onboarding.nornir_plays.inventory_creator.NETMIKO_EXTRAS", {"custom_setting": "enabled"})
    @patch("nautobot_device_onboarding.nornir_plays.inventory_creator.SSHDetect")
    def test_guess_netmiko_pass_netmiko_extras(self, mock_sshdetect: MagicMock):
        """Ensure that we are passing additional Netmiko extras to the SSHDetect method.
        These would have been fed in via the user in the nautobot configuration file."""
        mock_sshdetect.return_value.autodetect.return_value = "cisco_ios"
        guess_netmiko_device_type(self.hostname, self.username, self.password, self.port)
        mock_sshdetect.mock_calls[0].assert_called_with(
            device_type="autodetect",
            host=self.hostname,
            username=self.username,
            password=self.password,
            port=22,
            custom_setting="enabled",
        )

    @patch("nautobot_device_onboarding.nornir_plays.inventory_creator.NETMIKO_EXTRAS", {"fast_cli": False})
    def test_set_inventory_with_secret(self):
        """Ensure that secret is properly merged with NETMIKO_EXTRAS in connection options."""
        secret = "enable_password"  # nosec
        inv, exception = _set_inventory(
            self.host_ip, self.platform, self.port, self.username, self.password, secret=secret
        )
        # Verify secret is in the netmiko connection options extras
        netmiko_extras = inv["198.51.100.1"].connection_options["netmiko"].extras
        self.assertEqual(netmiko_extras["secret"], secret)
        self.assertEqual(netmiko_extras["fast_cli"], False)
        self.assertIsNone(exception)

    @patch("nautobot_device_onboarding.nornir_plays.inventory_creator.NETMIKO_EXTRAS", {"fast_cli": False})
    def test_set_inventory_without_secret(self):
        """Ensure that when secret is not provided and NETMIKO_EXTRAS has no secret, password is used as fallback."""
        inv, exception = _set_inventory(self.host_ip, self.platform, self.port, self.username, self.password)
        netmiko_extras = inv["198.51.100.1"].connection_options["netmiko"].extras
        self.assertEqual(netmiko_extras["secret"], self.password)
        self.assertEqual(netmiko_extras["fast_cli"], False)
        self.assertIsNone(exception)

    @patch(
        "nautobot_device_onboarding.nornir_plays.inventory_creator.NETMIKO_EXTRAS",
        {"fast_cli": False, "secret": "extras_secret"},
    )
    def test_set_inventory_respects_netmiko_extras_secret(self):
        """Ensure an existing secret in NETMIKO_EXTRAS is preserved when Secrets Group has no secret."""
        inv, exception = _set_inventory(self.host_ip, self.platform, self.port, self.username, self.password)
        netmiko_extras = inv["198.51.100.1"].connection_options["netmiko"].extras
        self.assertEqual(netmiko_extras["secret"], "extras_secret")
        self.assertEqual(netmiko_extras["fast_cli"], False)
        self.assertIsNone(exception)

    @patch(
        "nautobot_device_onboarding.nornir_plays.inventory_creator.NETMIKO_EXTRAS",
        {"fast_cli": False, "secret": "extras_secret"},
    )
    def test_set_inventory_secret_overrides_netmiko_extras_secret(self):
        """Ensure an explicit Secrets Group enable secret overrides NETMIKO_EXTRAS secret."""
        secret = "enable_password"  # nosec
        inv, exception = _set_inventory(
            self.host_ip, self.platform, self.port, self.username, self.password, secret=secret
        )
        netmiko_extras = inv["198.51.100.1"].connection_options["netmiko"].extras
        self.assertEqual(netmiko_extras["secret"], secret)
        self.assertEqual(netmiko_extras["fast_cli"], False)
        self.assertIsNone(exception)

    @patch("nautobot_device_onboarding.nornir_plays.inventory_creator.NETMIKO_EXTRAS", {"fast_cli": False})
    def test_set_inventory_without_secret_or_password(self):
        """Ensure secret is not added to extras when neither secret, NETMIKO_EXTRAS secret, nor password is set."""
        inv, exception = _set_inventory(self.host_ip, self.platform, self.port, self.username, None)
        netmiko_extras = inv["198.51.100.1"].connection_options["netmiko"].extras
        self.assertNotIn("secret", netmiko_extras)
        self.assertEqual(netmiko_extras["fast_cli"], False)
        self.assertIsNone(exception)
