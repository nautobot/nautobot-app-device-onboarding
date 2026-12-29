"""Test the Sync Network Data diffsync models."""

from unittest.mock import MagicMock

from diffsync import Adapter
from diffsync.exceptions import ObjectNotCreated
from django.contrib.contenttypes.models import ContentType
from nautobot.apps.testing import TestCase
from nautobot.dcim.choices import InterfaceTypeChoices
from nautobot.dcim.models import Cable, Device, Interface, Location
from nautobot.extras.models import Status

from nautobot_device_onboarding.diffsync.models.sync_network_data_models import SyncNetworkDataCable
from nautobot_device_onboarding.tests import utils


class SyncNetworkDataCableTestCase(TestCase):
    """
    Test which device a cable is connected to when the name of the neighbor is not unique.

    Cables are created by the "Sync Network Data From Network" job, called "the job" below. These tests do not run it:
    they call the method that it uses to create a cable.

    `device` reports that it is connected to GigabitEthernet9 of a neighbor. Two devices in Nautobot have the name of
    that neighbor:
    - `neighbor`, at the same location as `device`. It does not have GigabitEthernet9, unless a test creates it.
    - `other_neighbor`, at another location. It has GigabitEthernet9, so a search for that interface by device name
      in all of Nautobot would find it, even though it is the wrong device.
    """

    @classmethod
    def setUpTestData(cls):  # pylint: disable=invalid-name
        """Create a neighbor at two locations, where only the one at the other location has the cabled interface."""
        testing_objects = utils.sync_network_data_ensure_required_nautobot_objects()
        cls.status = testing_objects["status"]
        cable_status, _ = Status.objects.get_or_create(name="Connected")
        cable_status.content_types.add(ContentType.objects.get_for_model(Cable))

        cls.device = testing_objects["device_2"]
        cls.neighbor = testing_objects["device_3"]
        other_location = Location.objects.create(
            name="Site B", location_type=testing_objects["location"].location_type, status=cls.status
        )
        cls.other_neighbor = Device.objects.create(
            name=cls.neighbor.name,
            device_type=cls.neighbor.device_type,
            status=cls.status,
            location=other_location,
            role=cls.neighbor.role,
            platform=cls.neighbor.platform,
        )
        cls.create_interface(cls.other_neighbor)

    @classmethod
    def create_interface(cls, device):
        """Create the interface that the cable terminates on."""
        return Interface.objects.create(
            device=device, name="GigabitEthernet9", type=InterfaceTypeChoices.TYPE_1GE_FIXED, status=cls.status
        )

    def create_cable(self, selected_devices):
        """
        Call the real `SyncNetworkDataCable.create()`, which looks up the interface at each end and creates the cable.

        `selected_devices` are the devices selected in the job form. Only `self.device` responded to the job.
        """
        adapter = Adapter()
        adapter.job = MagicMock()
        adapter.job.filtered_devices = Device.objects.filter(pk__in=[device.pk for device in selected_devices])
        adapter.job.devices_to_load = Device.objects.filter(pk=self.device.pk)
        ids = {
            "termination_a__app_label": "dcim",
            "termination_a__model": "interface",
            "termination_a__device__name": self.device.name,
            "termination_a__name": "GigabitEthernet1",
            "termination_b__app_label": "dcim",
            "termination_b__model": "interface",
            "termination_b__device__name": self.neighbor.name,
            "termination_b__name": "GigabitEthernet9",
        }
        SyncNetworkDataCable.create(adapter, ids, {"status__name": "Connected"})

    def test_selected_neighbor_that_did_not_respond_is_used(self):
        """
        The cable is connected to the selected neighbor, even if that neighbor did not respond to the job.

        If the neighbor were ignored because it did not respond, all of Nautobot would be searched, its name would be
        ambiguous, and the cable would be skipped.
        """
        interface = self.create_interface(self.neighbor)
        self.create_cable(selected_devices=[self.device, self.neighbor])
        interface.refresh_from_db()
        self.assertEqual(self.device.interfaces.get(name="GigabitEthernet1").cable, interface.cable)
        self.assertIsNotNone(interface.cable)

    def test_selected_neighbor_without_the_interface_is_not_replaced_by_another_device(self):
        """
        No cable is created when the selected neighbor does not have the interface.

        The device at the other location has the interface, but the cable must not be connected to it instead.
        """
        with self.assertRaises(ObjectNotCreated):
            self.create_cable(selected_devices=[self.device, self.neighbor])
        self.assertIsNone(self.other_neighbor.interfaces.get().cable)

    def test_ambiguous_unselected_neighbor_is_skipped(self):
        """
        No cable is created when several devices have the name of the neighbor and none of them is selected.

        Only one of them has the interface, but that does not prove that it is the real neighbor.
        """
        with self.assertRaises(ObjectNotCreated):
            self.create_cable(selected_devices=[self.device])
        self.assertIsNone(self.other_neighbor.interfaces.get().cable)

    def test_unique_unselected_neighbor_is_used(self):
        """
        The cable is connected to a neighbor that is not selected when no other device has the same name.

        A device can be connected to neighbors outside the selection, and those cables must still be created.
        """
        # Leave only one device with the name of the neighbor.
        self.neighbor.delete()
        self.create_cable(selected_devices=[self.device])
        self.assertIsNotNone(self.other_neighbor.interfaces.get().cable)
