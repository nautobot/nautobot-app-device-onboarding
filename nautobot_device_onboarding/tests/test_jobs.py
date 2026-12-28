"""Test Jobs."""

import os
from pathlib import Path
from unittest.mock import ANY, patch

from django.contrib.contenttypes.models import ContentType
from django.core.files.base import ContentFile
from django.test import override_settings
from fakenos import FakeNOS
from fakenos.core.host import Host
from nautobot.apps.choices import InterfaceModeChoices
from nautobot.apps.jobs import Job as JobClass
from nautobot.apps.testing import create_job_result_and_run_job
from nautobot.core.testing import TransactionTestCase
from nautobot.dcim.choices import InterfaceTypeChoices
from nautobot.dcim.models import Cable, Device, Interface, Location, Manufacturer, Platform
from nautobot.extras.choices import JobResultStatusChoices
from nautobot.extras.models import FileProxy, Status
from nautobot.ipam.models import VLAN, VRF

from nautobot_device_onboarding import jobs
from nautobot_device_onboarding.tests import utils
from nautobot_device_onboarding.tests.fixtures import sync_devices_fixture, sync_network_data_fixture


class SSOTSyncDevicesTestCase(TransactionTestCase):
    """Test SSOTSyncDevices class."""

    databases = ("default", "job_logs")

    def setUp(self):  # pylint: disable=invalid-name
        """Initialize test case."""
        # Setup Nautobot Objects
        self.testing_objects = utils.sync_devices_ensure_required_nautobot_objects__jobs_testing()

    @patch("nautobot_device_onboarding.diffsync.adapters.sync_devices_adapters.sync_devices_command_getter")
    def test_sync_devices__success(self, device_data):
        """Test a successful run of the 'Sync Devices From Network' job"""
        device_data.return_value = sync_devices_fixture.sync_devices_mock_data_valid

        job_form_inputs = {
            "debug": True,
            "connectivity_test": False,
            "dryrun": False,
            "csv_file": None,
            "location": self.testing_objects["location_1"].pk,
            "namespace": self.testing_objects["namespace"].pk,
            "ip_addresses": "10.1.1.10,10.1.1.11",
            "port": 22,
            "timeout": 30,
            "set_mgmt_only": True,
            "update_devices_without_primary_ip": True,
            "device_role": self.testing_objects["device_role"].pk,
            "device_status": self.testing_objects["status"].pk,
            "device_tenant": self.testing_objects["device_tenant_1"].pk,
            "interface_status": self.testing_objects["status"].pk,
            "ip_address_status": self.testing_objects["status"].pk,
            "secrets_group": self.testing_objects["secrets_group"].pk,
            "platform": None,
            "memory_profiling": False,
            "fail_job_on_task_failure": False,
        }
        job_result = create_job_result_and_run_job(
            module="nautobot_device_onboarding.jobs", name="SSOTSyncDevices", **job_form_inputs
        )

        self.assertEqual(
            job_result.status,
            JobResultStatusChoices.STATUS_SUCCESS,
            (job_result.traceback, list(job_result.job_log_entries.values_list("message", flat=True))),
        )
        self.assertEqual(2, Device.objects.all().count())
        for returned_device_ip, data in device_data.return_value.items():
            device = Device.objects.get(serial=data["serial"])
            self.assertEqual(device.name, data["hostname"])
            self.assertEqual(device.serial, data["serial"])
            self.assertEqual(device.device_type.model, data["device_type"])
            self.assertEqual(device.device_type.manufacturer.name, data["manufacturer"])
            self.assertEqual(device.platform.name, data["platform"])
            self.assertEqual(device.platform.network_driver, data["network_driver"])
            self.assertEqual(device.primary_ip.host, returned_device_ip)
            self.assertEqual(device.primary_ip.mask_length, data["mask_length"])

            mgmt_interface = Interface.objects.get(device=device, name=data["mgmt_interface"])
            self.assertEqual(mgmt_interface.mgmt_only, True)
            self.assertIn(returned_device_ip, list(mgmt_interface.ip_addresses.all().values_list("host", flat=True)))

    def test_process_csv_data(self):
        """Test processing of CSV file used for onboarding jobs."""

        manufacturer, _ = Manufacturer.objects.get_or_create(name="Cisco")
        platform, _ = Platform.objects.get_or_create(
            name="cisco_ios", network_driver="cisco_ios", manufacturer=manufacturer
        )
        onboarding_job = jobs.SSOTSyncDevices()
        with open("nautobot_device_onboarding/tests/fixtures/onboarding_csv_fixture.csv", "rb") as csv_file:
            processed_csv_data = onboarding_job._process_csv_data(csv_file=csv_file)  # pylint: disable=protected-access
        self.assertEqual(processed_csv_data["10.1.1.10"]["location"], self.testing_objects["location_1"])
        self.assertEqual(processed_csv_data["10.1.1.10"]["namespace"], self.testing_objects["namespace"])
        self.assertEqual(processed_csv_data["10.1.1.10"]["port"], 22)
        self.assertEqual(processed_csv_data["10.1.1.10"]["timeout"], 30)
        self.assertEqual(processed_csv_data["10.1.1.10"]["set_mgmt_only"], True)
        self.assertEqual(processed_csv_data["10.1.1.10"]["update_devices_without_primary_ip"], True)
        self.assertEqual(processed_csv_data["10.1.1.10"]["device_role"], self.testing_objects["device_role"])
        self.assertEqual(processed_csv_data["10.1.1.10"]["device_status"], self.testing_objects["status"])
        self.assertEqual(processed_csv_data["10.1.1.10"]["device_tenant"], self.testing_objects["device_tenant_1"])
        self.assertEqual(processed_csv_data["10.1.1.10"]["interface_status"], self.testing_objects["status"])
        self.assertEqual(processed_csv_data["10.1.1.10"]["ip_address_status"], self.testing_objects["status"])
        self.assertEqual(processed_csv_data["10.1.1.10"]["secrets_group"], self.testing_objects["secrets_group"])
        self.assertEqual(processed_csv_data["10.1.1.10"]["platform"], platform)

        self.assertEqual(processed_csv_data["10.1.1.11"]["location"], self.testing_objects["location_2"])
        self.assertEqual(processed_csv_data["10.1.1.11"]["namespace"], self.testing_objects["namespace"])
        self.assertEqual(processed_csv_data["10.1.1.11"]["port"], 22)
        self.assertEqual(processed_csv_data["10.1.1.11"]["timeout"], 30)
        self.assertEqual(processed_csv_data["10.1.1.11"]["set_mgmt_only"], False)
        self.assertEqual(processed_csv_data["10.1.1.11"]["update_devices_without_primary_ip"], False)
        self.assertEqual(processed_csv_data["10.1.1.11"]["device_role"], self.testing_objects["device_role"])
        self.assertEqual(processed_csv_data["10.1.1.11"]["device_status"], self.testing_objects["status"])
        self.assertEqual(processed_csv_data["10.1.1.11"]["interface_status"], self.testing_objects["status"])
        self.assertEqual(processed_csv_data["10.1.1.11"]["ip_address_status"], self.testing_objects["status"])
        self.assertEqual(processed_csv_data["10.1.1.11"]["secrets_group"], self.testing_objects["secrets_group"])
        self.assertEqual(processed_csv_data["10.1.1.11"]["platform"], platform)

    def test_process_csv_data__bad_file(self):
        """Test error checking of a bad CSV file used for onboarding jobs."""
        manufacturer, _ = Manufacturer.objects.get_or_create(name="Cisco")
        Platform.objects.get_or_create(name="cisco_ios", network_driver="cisco_ios", manufacturer=manufacturer)
        onboarding_job = jobs.SSOTSyncDevices()
        with open("nautobot_device_onboarding/tests/fixtures/onboarding_csv_fixture_bad_data.csv", "rb") as csv_file:
            processed_csv_data = onboarding_job._process_csv_data(csv_file=csv_file)  # pylint: disable=protected-access
        self.assertEqual(processed_csv_data, None)

    def test_process_csv_data__empty_file(self):
        """Test error checking of a bad CSV file used for onboarding jobs."""
        onboarding_job = jobs.SSOTSyncDevices()
        with open("nautobot_device_onboarding/tests/fixtures/onboarding_csv_fixture_empty.csv", "rb") as csv_file:
            processed_csv_data = onboarding_job._process_csv_data(csv_file=csv_file)  # pylint: disable=protected-access
        self.assertEqual(processed_csv_data, None)

    @patch("nautobot_device_onboarding.diffsync.adapters.sync_devices_adapters.sync_devices_command_getter")
    @patch.dict("os.environ", {"DEVICE_USER": "test_user", "DEVICE_PASS": "test_password"})
    def test_csv_process_pass_connectivity_test_flag(self, mock_sync_devices_command_getter):
        """Ensure the 'connectivity_test' option is passed to the command_getter when a CSV is in-play."""
        with open("nautobot_device_onboarding/tests/fixtures/all_required_fields.csv", "rb") as csv_file:
            csv_contents = csv_file.read()

        job_form_inputs = {
            "debug": True,
            "connectivity_test": "AnyWackyValueHere",
            "dryrun": False,
            "csv_file": FileProxy.objects.create(
                name="onboarding.csv", file=ContentFile(csv_contents, name="onboarding.csv")
            ).id,
            "location": None,
            "namespace": None,
            "ip_addresses": None,
            "port": None,
            "timeout": None,
            "set_mgmt_only": None,
            "update_devices_without_primary_ip": None,
            "device_role": None,
            "device_status": None,
            "device_tenant": None,
            "interface_status": None,
            "ip_address_status": None,
            "secrets_group": None,
            "platform": None,
            "memory_profiling": False,
            "fail_job_on_task_failure": False,
        }

        create_job_result_and_run_job(
            module="nautobot_device_onboarding.jobs", name="SSOTSyncDevices", **job_form_inputs
        )
        job = mock_sync_devices_command_getter.mock_calls[0].args[0]
        log_level = mock_sync_devices_command_getter.mock_calls[0].args[1]
        self.assertIsInstance(job, JobClass)
        self.assertEqual(job.connectivity_test, "AnyWackyValueHere")
        self.assertEqual(job.debug, True)
        self.assertSequenceEqual(list(job.ip_address_inventory.keys()), ["172.23.0.8"])
        self.assertEqual(job.ip_address_inventory["172.23.0.8"]["port"], 22)
        self.assertEqual(job.ip_address_inventory["172.23.0.8"]["timeout"], 30)
        self.assertEqual(job.ip_address_inventory["172.23.0.8"]["secrets_group"], ANY)
        self.assertEqual(job.ip_address_inventory["172.23.0.8"]["platform"], None)
        self.assertEqual(log_level, 10)

    def test_add_content_type_during_csv_sync(self):
        """Test successful addition of content type to location type during CSV sync."""
        # Create a location type without Device content type
        location_type_without_device = self.testing_objects["location_2"].location_type
        location_type_without_device.content_types.clear()
        location_type_without_device.validated_save()

        self.assertFalse(location_type_without_device.content_types.filter(app_label="dcim", model="device").exists())

        # Run CSV processing which should add the content type
        onboarding_job = jobs.SSOTSyncDevices()
        with open("nautobot_device_onboarding/tests/fixtures/onboarding_csv_fixture.csv", "rb") as csv_file:
            onboarding_job._process_csv_data(csv_file=csv_file)  # pylint: disable=protected-access

        # Verify content type was added
        location_type_without_device.refresh_from_db()
        self.assertTrue(location_type_without_device.content_types.filter(app_label="dcim", model="device").exists())

    @patch("nautobot_device_onboarding.diffsync.adapters.sync_devices_adapters.sync_devices_command_getter")
    def test_add_content_type_during_manual_sync(self, device_data):
        """Test that content type is added when running manual sync with location."""
        device_data.return_value = sync_devices_fixture.sync_devices_mock_data_valid

        # Create a location type without Device content type
        location_type_without_device = self.testing_objects["location_2"].location_type
        location_type_without_device.content_types.clear()
        location_type_without_device.validated_save()

        self.assertFalse(location_type_without_device.content_types.filter(app_label="dcim", model="device").exists())

        job_form_inputs = {
            "debug": True,
            "connectivity_test": False,
            "dryrun": False,
            "csv_file": None,
            "location": self.testing_objects["location_2"].pk,
            "namespace": self.testing_objects["namespace"].pk,
            "ip_addresses": "10.1.1.10,10.1.1.11",
            "port": 22,
            "timeout": 30,
            "set_mgmt_only": True,
            "update_devices_without_primary_ip": True,
            "device_role": self.testing_objects["device_role"].pk,
            "device_status": self.testing_objects["status"].pk,
            "interface_status": self.testing_objects["status"].pk,
            "ip_address_status": self.testing_objects["status"].pk,
            "secrets_group": self.testing_objects["secrets_group"].pk,
            "platform": None,
            "memory_profiling": False,
        }
        job_result = create_job_result_and_run_job(
            module="nautobot_device_onboarding.jobs", name="SSOTSyncDevices", **job_form_inputs
        )
        self.assertEqual(
            job_result.status,
            JobResultStatusChoices.STATUS_SUCCESS,
            (job_result.traceback, list(job_result.job_log_entries.values_list("message", flat=True))),
        )
        # Verify content type was added
        location_type_without_device.refresh_from_db()
        self.assertTrue(location_type_without_device.content_types.filter(app_label="dcim", model="device").exists())


class SSOTSyncNetworkDataTestCase(TransactionTestCase):
    """Test SSOTSyncNetworkData class."""

    databases = ("default", "job_logs")

    def setUp(self):  # pylint: disable=invalid-name
        """Initialize test case."""
        # Setup Nautobot Objects
        self.testing_objects = utils.sync_network_data_ensure_required_nautobot_objects()

    @patch("nautobot_device_onboarding.diffsync.adapters.sync_network_data_adapters.sync_network_data_command_getter")
    def test_sync_network_data__success(self, device_data):
        """Test a successful run of the 'Sync Network Data From Network' job"""
        device_data.return_value = sync_network_data_fixture.sync_network_mock_data_valid
        devices = ["demo-cisco-1", "demo-cisco-2", "demo-cisco-4"]
        device_ids_to_sync = list(Device.objects.filter(name__in=devices).values_list("id", flat=True))

        job_form_inputs = {
            "debug": True,
            "connectivity_test": False,
            "dryrun": False,
            "sync_vlans": True,
            "sync_vrfs": True,
            "sync_vrf_to_prefix": False,
            "sync_cables": True,
            "sync_software_version": True,
            "update_devices_with_changed_serial": False,
            "namespace": self.testing_objects["namespace"].pk,
            "interface_status": self.testing_objects["status"].pk,
            "ip_address_status": self.testing_objects["status"].pk,
            "default_prefix_status": self.testing_objects["status"].pk,
            "devices": device_ids_to_sync,
            "location": None,
            "device_role": None,
            "platform": None,
            "memory_profiling": False,
            "fail_job_on_task_failure": False,
        }
        job_result = create_job_result_and_run_job(
            module="nautobot_device_onboarding.jobs", name="SSOTSyncNetworkData", **job_form_inputs
        )

        self.assertEqual(
            job_result.status,
            JobResultStatusChoices.STATUS_SUCCESS,
            (job_result.traceback, list(job_result.job_log_entries.values_list("message", flat=True))),
        )
        for returned_device_hostname, data in device_data.return_value.items():
            device = Device.objects.get(serial=data["serial"])
            self.assertEqual(device.name, returned_device_hostname)
            for interface in device.interfaces.all():
                interface_data = data["interfaces"][interface.name]
                self.assertEqual(interface.status, self.testing_objects["status"])
                self.assertEqual(interface.type, interface_data["type"])
                self.assertEqual(interface.mac_address, interface_data["mac_address"])
                self.assertEqual(interface.mtu, int(interface_data["mtu"]))
                self.assertEqual(interface.description, interface_data["description"])
                self.assertEqual(interface.enabled, interface_data["link_status"])
                self.assertEqual(interface.mode, interface_data["802.1Q_mode"])

                for ip_address in interface_data["ip_addresses"]:
                    self.assertIn(
                        ip_address["ip_address"], list(interface.ip_addresses.all().values_list("host", flat=True))
                    )

                for tagged_vlan in interface_data["tagged_vlans"]:
                    self.assertIn(
                        int(tagged_vlan["id"]), list(interface.tagged_vlans.all().values_list("vid", flat=True))
                    )

                if interface_data["untagged_vlan"]:
                    self.assertEqual(interface.untagged_vlan.vid, int(interface_data["untagged_vlan"]["id"]))

                if interface_data["vrf"]:
                    self.assertEqual(interface.vrf.name, interface_data["vrf"]["name"])

    @patch("nautobot_device_onboarding.diffsync.adapters.sync_network_data_adapters.sync_network_data_command_getter")
    def test_update_devices_with_changed_serial_toggle__absorbs_serial_drift(self, device_data):
        """With update_devices_with_changed_serial=True, a serial-drifted device's row gets
        its serial updated and its interfaces enriched in a single SND run.

        Counterpart to test_master_role_flip_excludes_device_from_devices_to_load in
        test_sync_network_data_adapters.py (which pins the toggle=False failure mode at the
        adapter level). This test pins the toggle=True success path end-to-end.

        Mechanism (after the trial-branch Delta 2):
          - utils/diffsync_utils.py loosens the queryset filter when the toggle is on, so
            the serial-drifted device makes it into devices_to_load.
          - SyncNetworkDataDevice identity is now (name,) only, so source (name, NEW_SERIAL)
            and target (name, OLD_SERIAL) match on diffsync identity.
          - Diffsync calls update() — `serial` is in _attributes, so the new serial is
            written to the Device row. Interface children process normally.
        """
        drifted_data = {
            "demo-cisco-1": {
                "serial": "MASTER-FLIPPED-SERIAL",
                "interfaces": {
                    "GigabitEthernet99": {
                        "type": "100base-tx",
                        "ip_addresses": [],
                        "mac_address": "aa:bb:cc:dd:ee:ff",
                        "mtu": "1500",
                        "description": "empirical-test-interface",
                        "link_status": True,
                        "802.1Q_mode": "access",
                        "lag": "",
                        "untagged_vlan": None,
                        "tagged_vlans": [],
                        "vrf": None,
                    },
                },
            },
        }
        device_data.return_value = drifted_data

        device_1 = self.testing_objects["device_1"]
        self.assertEqual("9ABUXU581111", device_1.serial)

        job_form_inputs = {
            "debug": True,
            "connectivity_test": False,
            "dryrun": False,
            "sync_vlans": False,
            "sync_vrfs": False,
            "sync_vrf_to_prefix": False,
            "sync_cables": False,
            "sync_software_version": False,
            "update_devices_with_changed_serial": True,
            "namespace": self.testing_objects["namespace"].pk,
            "interface_status": self.testing_objects["status"].pk,
            "ip_address_status": self.testing_objects["status"].pk,
            "default_prefix_status": self.testing_objects["status"].pk,
            "devices": [device_1.id],
            "location": None,
            "device_role": None,
            "platform": None,
            "memory_profiling": False,
            "fail_job_on_task_failure": False,
        }
        job_result = create_job_result_and_run_job(
            module="nautobot_device_onboarding.jobs", name="SSOTSyncNetworkData", **job_form_inputs
        )

        log_messages = list(job_result.job_log_entries.values_list("message", flat=True))
        self.assertEqual(
            job_result.status,
            JobResultStatusChoices.STATUS_SUCCESS,
            (job_result.traceback, log_messages),
        )

        device_1.refresh_from_db()

        # Serial was absorbed by the sync — the drifted value is now stored in Nautobot.
        self.assertEqual("MASTER-FLIPPED-SERIAL", device_1.serial)

        # Interface enrichment proceeded — the new interface was created on the existing row.
        self.assertTrue(
            device_1.interfaces.filter(name="GigabitEthernet99").exists(),
            "GigabitEthernet99 should have been created on demo-cisco-1",
        )

        # No "not included in Nautobot devices selected for syncing" error — diffsync identity
        # matched on hostname alone, so SyncNetworkDataDevice.create() (the no-op error path)
        # was never reached.
        not_included_logs = [m for m in log_messages if "not included" in m]
        self.assertEqual(0, len(not_included_logs), not_included_logs)

    @override_settings(CELERY_TASK_ALWAYS_EAGER=True)
    @patch.dict("os.environ", {"DEVICE_USER": "admin", "DEVICE_PASS": "admin"})
    def test_sync_network_devices_with_full_ssh(self):
        """Use the fakeNOS library to expand test coverage to cover SSH connectivity."""
        job_form_inputs = {
            "debug": False,
            "connectivity_test": False,
            "dryrun": False,
            "csv_file": None,
            "location": self.testing_objects["location"].pk,
            "namespace": self.testing_objects["namespace"].pk,
            "ip_addresses": "localhost",
            "port": 6222,
            "timeout": 30,
            "set_mgmt_only": True,
            "update_devices_without_primary_ip": True,
            "device_role": self.testing_objects["device_role"].pk,
            "device_status": self.testing_objects["status"].pk,
            "device_tenant": None,
            "interface_status": self.testing_objects["status"].pk,
            "ip_address_status": self.testing_objects["status"].pk,
            "default_prefix_status": self.testing_objects["status"].pk,
            "secrets_group": self.testing_objects["secrets_group"].pk,
            "platform": self.testing_objects["platform_1"].pk,
            "memory_profiling": False,
            "fail_job_on_task_failure": False,
        }
        current_file_path = os.path.dirname(os.path.abspath(__file__))
        fake_ios_inventory = {
            "hosts": {
                "dev1": {
                    "username": "admin",
                    "password": "admin",
                    "platform": "tweaked_cisco_ios",
                    "port": 6222,
                }
            }
        }
        # This is hacky, theres clearly a bug in the fakenos library
        # https://github.com/fakenos/fakenos/issues/19
        with patch.object(Host, "_check_if_platform_is_supported"):
            with FakeNOS(
                inventory=fake_ios_inventory, plugins=[os.path.join(current_file_path, "fakenos/custom_ios.yaml")]
            ):
                job_result = create_job_result_and_run_job(
                    module="nautobot_device_onboarding.jobs", name="SSOTSyncDevices", **job_form_inputs
                )

        self.assertEqual(
            job_result.status,
            JobResultStatusChoices.STATUS_SUCCESS,
            (job_result.traceback, list(job_result.job_log_entries.values_list("message", flat=True))),
        )
        self.assertTrue(job_result.job_log_entries.filter(message=r"[{localhost}] resolved to [{127.0.0.1}]").exists())
        newly_imported_device = Device.objects.get(name="fake-ios-01")
        self.assertEqual(str(newly_imported_device.primary_ip4), "127.0.0.1/32")
        self.assertEqual(newly_imported_device.serial, "991UCMIHG4UAJ1J010CQG")

    # TODO: This should be using override_settings but nautobot-app-nornir isn't accessing the django settings directly
    @patch.dict(
        "nautobot_plugin_nornir.plugins.inventory.nautobot_orm.PLUGIN_CFG",
        connection_options={"netmiko": {"extras": {"fast_cli": False, "read_timeout_override": 30}, "port": 6222}},
    )
    @patch.dict("os.environ", {"DEVICE_USER": "admin", "DEVICE_PASS": "admin"})
    def test_sync_network_data_with_full_ssh_nxos_trunked_vlans(self):
        """Test full nxos device sync and network data sync with VLANs."""
        sync_devices_job_form_inputs = {
            "debug": False,
            "connectivity_test": False,
            "dryrun": False,
            "csv_file": None,
            "location": self.testing_objects["location"].pk,
            "namespace": self.testing_objects["namespace"].pk,
            "ip_addresses": "localhost",
            "port": 6222,
            "timeout": 30,
            "set_mgmt_only": True,
            "update_devices_without_primary_ip": True,
            "device_role": self.testing_objects["device_role"].pk,
            "device_status": self.testing_objects["status"].pk,
            "device_tenant": None,
            "interface_status": self.testing_objects["status"].pk,
            "ip_address_status": self.testing_objects["status"].pk,
            "default_prefix_status": self.testing_objects["status"].pk,
            "secrets_group": self.testing_objects["secrets_group"].pk,
            "platform": self.testing_objects["platform_3"].pk,
            "memory_profiling": False,
            "fail_job_on_task_failure": False,
        }
        sync_network_data_job_form_inputs = {
            "debug": False,
            "connectivity_test": False,
            "dryrun": False,
            "sync_vlans": True,
            "sync_vrfs": True,
            "sync_vrf_to_prefix": False,
            "sync_cables": True,
            "sync_software_version": True,
            "update_devices_with_changed_serial": False,
            "namespace": self.testing_objects["namespace"].pk,
            "interface_status": self.testing_objects["status"].pk,
            "ip_address_status": self.testing_objects["status"].pk,
            "default_prefix_status": self.testing_objects["status"].pk,
            "location": None,
            "device_role": None,
            "platform": None,
            "memory_profiling": False,
            "fail_job_on_task_failure": False,
        }

        initial_vlans = set(VLAN.objects.values_list("vid", flat=True))

        fakenos_inventory = {
            "hosts": {
                "fake-nxos-01": {
                    "username": "admin",
                    "password": "admin",
                    "platform": "nexustest",
                    "port": 6222,
                }
            }
        }

        # This is hacky, theres clearly a bug in the fakenos library
        # https://github.com/fakenos/fakenos/issues/19
        with patch.object(Host, "_check_if_platform_is_supported"):
            with FakeNOS(
                inventory=fakenos_inventory,
                plugins=[str(Path(__file__).parent.joinpath("fakenos/nxos.yaml").resolve())],
            ):
                create_job_result_and_run_job(
                    module="nautobot_device_onboarding.jobs",
                    name="SSOTSyncDevices",
                    **sync_devices_job_form_inputs,
                )
                sync_network_data_job_form_inputs["devices"] = list(
                    Device.objects.filter(name="fake-nxos-01").values_list("pk", flat=True)
                )
                create_job_result_and_run_job(
                    module="nautobot_device_onboarding.jobs",
                    name="SSOTSyncNetworkData",
                    **sync_network_data_job_form_inputs,
                )

        device_obj = Device.objects.filter(name="fake-nxos-01").first()

        # Ethernet1/60 mode should be tagged with no tagged_vlans -- switchport trunk allowed vlan none
        eth1_60 = device_obj.interfaces.filter(name="Ethernet1/60").first()
        self.assertIsNotNone(eth1_60)
        self.assertEqual(eth1_60.mode, InterfaceModeChoices.MODE_TAGGED)
        self.assertFalse(eth1_60.tagged_vlans.exists())
        self.assertEqual(eth1_60.untagged_vlan.vid, 1)

        # Ethernet1/61 mode should be tagged-all  -- switchport trunk allowed vlan all
        eth1_61 = device_obj.interfaces.filter(name="Ethernet1/61").first()
        self.assertIsNotNone(eth1_61)
        self.assertEqual(eth1_61.mode, InterfaceModeChoices.MODE_TAGGED_ALL)
        self.assertFalse(eth1_61.tagged_vlans.exists())
        self.assertEqual(eth1_61.untagged_vlan.vid, 1)

        # VLANS 10 and 20 should be created for Ethernet1/62 -- switchport trunk allowed vlan 10,20
        eth1_62 = device_obj.interfaces.filter(name="Ethernet1/62").first()
        self.assertIsNotNone(eth1_62)
        self.assertEqual(eth1_62.mode, InterfaceModeChoices.MODE_TAGGED)
        self.assertSequenceEqual(eth1_62.tagged_vlans.values_list("vid", flat=True), [10, 20])
        self.assertEqual(eth1_62.untagged_vlan.vid, 1)

        # Only VLANs that exist on the device are created for Ethernet1/63 -- switchport trunk allowed vlan 100-120
        eth1_63 = device_obj.interfaces.filter(name="Ethernet1/63").first()
        self.assertIsNotNone(eth1_63)
        self.assertEqual(eth1_63.mode, InterfaceModeChoices.MODE_TAGGED)
        self.assertSequenceEqual(eth1_63.tagged_vlans.values_list("vid", flat=True), [100, 110, 120])
        self.assertEqual(eth1_63.untagged_vlan.vid, 1)

        self.assertEqual(
            initial_vlans.union({1, 10, 20, 100, 110, 120}),
            set(VLAN.objects.values_list("vid", flat=True)),
        )

    # TODO: This should be using override_settings but nautobot-app-nornir isn't accessing the django settings directly
    @patch.dict(
        "nautobot_plugin_nornir.plugins.inventory.nautobot_orm.PLUGIN_CFG",
        connection_options={"netmiko": {"extras": {"fast_cli": False, "read_timeout_override": 30}, "port": 6222}},
    )
    @patch.dict("os.environ", {"DEVICE_USER": "admin", "DEVICE_PASS": "admin"})
    def test_sync_network_data_with_full_ssh_cisco_xe_vrfs(self):
        """Test full cisco xe device sync and network data sync with VRFs."""
        sync_devices_job_form_inputs = {
            "debug": False,
            "connectivity_test": False,
            "dryrun": False,
            "csv_file": None,
            "location": self.testing_objects["location"].pk,
            "namespace": self.testing_objects["namespace"].pk,
            "ip_addresses": "localhost",
            "port": 6222,
            "timeout": 30,
            "set_mgmt_only": True,
            "update_devices_without_primary_ip": True,
            "device_role": self.testing_objects["device_role"].pk,
            "device_status": self.testing_objects["status"].pk,
            "interface_status": self.testing_objects["status"].pk,
            "device_tenant": None,
            "ip_address_status": self.testing_objects["status"].pk,
            "default_prefix_status": self.testing_objects["status"].pk,
            "secrets_group": self.testing_objects["secrets_group"].pk,
            "platform": self.testing_objects["platform_2"].pk,
            "memory_profiling": False,
            "fail_job_on_task_failure": False,
        }
        sync_network_data_job_form_inputs = {
            "debug": False,
            "connectivity_test": False,
            "dryrun": False,
            "sync_vlans": True,
            "sync_vrfs": True,
            "sync_vrf_to_prefix": False,
            "sync_cables": False,
            "sync_software_version": True,
            "update_devices_with_changed_serial": False,
            "namespace": self.testing_objects["namespace"].pk,
            "interface_status": self.testing_objects["status"].pk,
            "ip_address_status": self.testing_objects["status"].pk,
            "default_prefix_status": self.testing_objects["status"].pk,
            "location": None,
            "device_role": None,
            "platform": None,
            "memory_profiling": False,
            "fail_job_on_task_failure": False,
        }

        initial_vrfs = set(VRF.objects.values_list("name", flat=True))

        fakenos_inventory = {
            "hosts": {
                "fake-xe-01": {
                    "username": "admin",
                    "password": "admin",
                    "platform": "xetest",
                    "port": 6222,
                }
            }
        }

        # This is hacky, theres clearly a bug in the fakenos library
        # https://github.com/fakenos/fakenos/issues/19
        with patch.object(Host, "_check_if_platform_is_supported"):
            with FakeNOS(
                inventory=fakenos_inventory,
                plugins=[str(Path(__file__).parent.joinpath("fakenos/xe_vrfs.yaml").resolve())],
            ):
                create_job_result_and_run_job(
                    module="nautobot_device_onboarding.jobs",
                    name="SSOTSyncDevices",
                    **sync_devices_job_form_inputs,
                )
                sync_network_data_job_form_inputs["devices"] = list(
                    Device.objects.filter(name="fake-xe-01").values_list("pk", flat=True)
                )
                create_job_result_and_run_job(
                    module="nautobot_device_onboarding.jobs",
                    name="SSOTSyncNetworkData",
                    **sync_network_data_job_form_inputs,
                )
        device_obj = Device.objects.filter(name="fake-xe-01").first()

        # GigabitEthernet0/0/0 should have no VRF
        gi0_0_0 = device_obj.interfaces.filter(name="GigabitEthernet0/0/0").first()
        self.assertIsNotNone(gi0_0_0)
        self.assertIsNone(gi0_0_0.vrf)

        # GigabitEthernet0/0/1 should be in VRF "Mgmt-vrf"
        gi0_0_1 = device_obj.interfaces.filter(name="GigabitEthernet0/0/1").first()
        self.assertIsNotNone(gi0_0_1)
        self.assertIsNotNone(gi0_0_1.vrf)
        self.assertEqual(gi0_0_1.vrf.name, "Mgmt-vrf")

        # VirtualPortGroup4 should be in VRF "10" This also validates that the addl_reverse_map for VirtualPortGroup to Vi is working.
        vi4 = device_obj.interfaces.filter(name="VirtualPortGroup4").first()
        self.assertIsNotNone(vi4)
        self.assertIsNotNone(vi4.vrf)
        self.assertEqual(vi4.vrf.name, "10")

        po1 = device_obj.interfaces.filter(name="Port-channel1").first()
        self.assertIsNotNone(po1)

        po1_91 = device_obj.interfaces.filter(name="Port-channel1.91").first()
        self.assertIsNotNone(po1_91)
        self.assertIsNotNone(po1_91.vrf)
        self.assertEqual(po1_91.vrf.name, "91")

        self.assertEqual(initial_vrfs.union({"Mgmt-vrf", "10", "91"}), set(VRF.objects.values_list("name", flat=True)))


class SSOTSyncNetworkDataDuplicateDeviceNameTestCase(TransactionTestCase):
    """Test SSOTSyncNetworkData when devices at different locations have the same name."""

    databases = ("default", "job_logs")

    def setUp(self):  # pylint: disable=invalid-name
        """Initialize test case."""
        self.testing_objects = utils.sync_network_data_ensure_required_nautobot_objects()
        # The job assigns this status to new cables.
        cable_status, _ = Status.objects.get_or_create(name="Connected")
        cable_status.content_types.add(ContentType.objects.get_for_model(Cable))

    def _create_device_at_other_location(self, device):
        """
        Create a device at Site B with the same name as `device`.

        It already has every interface in the synced data, so a lookup that is not limited to the Site A device would
        find a match on the wrong device.
        """
        status = self.testing_objects["status"]
        other_location = Location.objects.create(
            name="Site B", location_type=device.location.location_type, status=status
        )
        other_device = Device.objects.create(
            name=device.name,
            serial="OTHER-SITE-SERIAL",
            device_type=device.device_type,
            status=status,
            location=other_location,
            role=device.role,
            platform=device.platform,
        )
        for name, interface_type in (
            ("GigabitEthernet1", InterfaceTypeChoices.TYPE_1GE_FIXED),
            ("GigabitEthernet5", InterfaceTypeChoices.TYPE_1GE_FIXED),
            ("Po1", InterfaceTypeChoices.TYPE_LAG),
            ("Po2", InterfaceTypeChoices.TYPE_LAG),
        ):
            Interface.objects.create(device=other_device, name=name, type=interface_type, status=status)
        return other_device

    @staticmethod
    def _get_device_data(device, peer, assignments):
        """
        Return the sync source: the data collected from the physical device that `device` represents in Nautobot.

        GigabitEthernet5 is cabled to `peer` and has the VLANs, LAG and VRF in `assignments`.
        """

        def _interface(interface_type="1000base-t", **kwargs):
            """Return the data of one interface. Use `kwargs` to override the defaults."""
            return {
                "type": interface_type,
                "ip_addresses": [],
                "mac_address": "d8b1.905c.5170",
                "mtu": "1500",
                "description": "",
                "link_status": True,
                "802.1Q_mode": "",
                "lag": "",
                "untagged_vlan": {},
                "tagged_vlans": [],
                "vrf": {},
                **kwargs,
            }

        return {
            device.name: {
                "serial": device.serial,
                "interfaces": {
                    "GigabitEthernet1": _interface(ip_addresses=[{"ip_address": "10.1.1.11", "prefix_length": 24}]),
                    "GigabitEthernet5": _interface(
                        ip_addresses=[{"ip_address": "10.1.1.50", "prefix_length": 24}],
                        **{"802.1Q_mode": "tagged"},
                        **assignments,
                    ),
                    "Po1": _interface(interface_type="lag"),
                    "Po2": _interface(interface_type="lag"),
                },
                "cables": [
                    {
                        "remote_device": peer.name,
                        "local_interface": "GigabitEthernet5",
                        "remote_interface": "GigabitEthernet1",
                    }
                ],
                "software_version": "3.12R.4",
            }
        }

    def _run_sync_for_location(self, location, update_devices_with_changed_serial):
        """Run the real job for all the devices at `location` and check that it succeeds."""
        status = self.testing_objects["status"]
        job_result = create_job_result_and_run_job(
            module="nautobot_device_onboarding.jobs",
            name="SSOTSyncNetworkData",
            debug=False,
            connectivity_test=False,
            dryrun=False,
            sync_vlans=True,
            sync_vrfs=True,
            sync_vrf_to_prefix=False,
            sync_cables=True,
            sync_software_version=True,
            update_devices_with_changed_serial=update_devices_with_changed_serial,
            namespace=self.testing_objects["namespace"].pk,
            interface_status=status.pk,
            ip_address_status=status.pk,
            default_prefix_status=status.pk,
            devices=None,
            location=location.pk,
            device_role=None,
            platform=None,
            memory_profiling=False,
            fail_job_on_task_failure=False,
        )
        self.assertEqual(
            job_result.status,
            JobResultStatusChoices.STATUS_SUCCESS,
            (job_result.traceback, list(job_result.job_log_entries.values_list("message", flat=True))),
        )

    def _assert_device_unchanged(self, other_device):
        """Check that the device created by `_create_device_at_other_location()` is unchanged."""
        other_device.refresh_from_db()
        self.assertEqual("OTHER-SITE-SERIAL", other_device.serial)
        self.assertIsNone(other_device.software_version)
        self.assertEqual(
            {"GigabitEthernet1", "GigabitEthernet5", "Po1", "Po2"},
            set(other_device.interfaces.values_list("name", flat=True)),
        )
        for interface in other_device.interfaces.all():
            self.assertFalse(interface.tagged_vlans.exists())
            self.assertFalse(interface.ip_addresses.exists())
            self.assertIsNone(interface.untagged_vlan)
            self.assertIsNone(interface.lag)
            self.assertIsNone(interface.vrf)
            self.assertIsNone(interface.cable)

    @patch("nautobot_device_onboarding.diffsync.adapters.sync_network_data_adapters.sync_network_data_command_getter")
    def test_only_device_at_selected_location_is_synced(self, command_getter):
        """
        Only the device at the selected location is synced when another location has a device with the same name.

        Two devices have the same name, one at Site A and one at Site B, and the job runs for Site A only. It must
        succeed, assign the VLANs, LAG, VRF, IP address and cable to the Site A device, and leave the Site B device
        unchanged. Only the connection to the device is mocked.

        The job runs twice, as different code creates and updates the VLAN, LAG and VRF assignments.
        """
        device = self.testing_objects["device_2"]  # The sync target: the Site A device in Nautobot
        peer = self.testing_objects["device_3"]  # The Site A device at the other end of the cable
        # Has the same name as the target, but is not at the selected location
        other_device = self._create_device_at_other_location(device)

        # Both runs are checked, and the Site A device exists before either of them. "create" and "update" refer to
        # what the job does with the VLAN, LAG and VRF assignments of GigabitEthernet5 on that device:
        # - "create": Nautobot has no assignments yet, so the job calls `create()` on the DiffSync models.
        # - "update": Nautobot has the assignments of the first run, but the physical device now returns different
        #   ones, so the job calls `update()`.
        runs = {
            "create": {
                "tagged_vlans": [{"name": "vlan40", "id": "40"}],
                "untagged_vlan": {"name": "vlan60", "id": "60"},
                "lag": "Po1",
                "vrf": {"name": "mgmt"},
            },
            "update": {
                "tagged_vlans": [{"name": "vlan50", "id": "50"}],
                "untagged_vlan": {"name": "vlan40", "id": "40"},
                "lag": "Po2",
                "vrf": {"name": "vrf2"},
            },
        }
        for action, assignments in runs.items():
            with self.subTest(action=action):
                command_getter.return_value = self._get_device_data(device, peer, assignments)
                self._run_sync_for_location(
                    device.location,
                    # Devices are matched differently depending on this option, so cover both values.
                    update_devices_with_changed_serial=action == "update",
                )

                # The Site A device has the assignments of this run.
                interface = device.interfaces.get(name="GigabitEthernet5")
                self.assertEqual(
                    [int(vlan["id"]) for vlan in assignments["tagged_vlans"]],
                    list(interface.tagged_vlans.values_list("vid", flat=True)),
                )
                self.assertEqual(int(assignments["untagged_vlan"]["id"]), interface.untagged_vlan.vid)
                self.assertEqual(assignments["lag"], interface.lag.name)
                self.assertEqual(device, interface.lag.device)
                self.assertEqual(assignments["vrf"]["name"], interface.vrf.name)
                self.assertEqual(["10.1.1.50"], list(interface.ip_addresses.values_list("host", flat=True)))
                self.assertEqual(peer.interfaces.get(name="GigabitEthernet1"), interface.connected_endpoint)

                # The job can succeed and still change the wrong device, so check that the Site B device is unchanged.
                self._assert_device_unchanged(other_device)
