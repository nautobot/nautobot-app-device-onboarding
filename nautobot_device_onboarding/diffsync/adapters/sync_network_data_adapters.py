"""DiffSync adapters."""

import copy
import datetime
import ipaddress

import diffsync
from diffsync.enum import DiffSyncModelFlags
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db.models import Q
from nautobot.dcim.models import Device, Interface, SoftwareVersion
from nautobot.ipam.models import VLAN, VRF, IPAddress
from nautobot_ssot.contrib import NautobotAdapter
from netaddr import EUI, mac_unix_expanded
from netutils.interface import canonical_interface_name

from nautobot_device_onboarding.constants import MANAGED_OWNER_KEY
from nautobot_device_onboarding.diffsync.models import sync_network_data_models
from nautobot_device_onboarding.nornir_plays.command_getter import (
    sync_network_data_command_getter,
)
from nautobot_device_onboarding.utils import diffsync_utils

app_settings = settings.PLUGINS_CONFIG["nautobot_device_onboarding"]


class FilteredNautobotAdapter(NautobotAdapter):
    """
    Allow Nautobot data to be filtered by the Job form inputs.

    Must be used with FilteredNautobotModel.
    """

    def _load_objects(self, diffsync_model):  # pylint: disable=protected-access
        """Given a diffsync model class, load a list of models from the database and return them."""
        parameter_names = self._get_parameter_names(diffsync_model)
        for database_object in diffsync_model._get_queryset(  # pylint: disable=protected-access
            adapter=self
        ):
            self._load_single_object(database_object, diffsync_model, parameter_names)


class SyncNetworkDataNautobotAdapter(FilteredNautobotAdapter):
    """Adapter for loading Nautobot data."""

    device = sync_network_data_models.SyncNetworkDataDevice
    interface = sync_network_data_models.SyncNetworkDataInterface
    ip_address = sync_network_data_models.SyncNetworkDataIPAddress
    ipaddress_to_interface = sync_network_data_models.SyncNetworkDataIPAddressToInterface
    vlan = sync_network_data_models.SyncNetworkDataVLAN
    vrf = sync_network_data_models.SyncNetworkDataVRF
    tagged_vlans_to_interface = sync_network_data_models.SyncNetworkDataTaggedVlansToInterface
    untagged_vlan_to_interface = sync_network_data_models.SyncNetworkDataUnTaggedVlanToInterface
    lag_to_interface = sync_network_data_models.SyncNetworkDataLagToInterface
    vrf_to_interface = sync_network_data_models.SyncNetworkDataVrfToInterface
    prefix_to_vrf = sync_network_data_models.SyncNetworkDataPrefixToVrf
    cable = sync_network_data_models.SyncNetworkDataCable
    software_version = sync_network_data_models.SyncNetworkSoftwareVersion
    software_version_to_device = sync_network_data_models.SyncNetworkSoftwareVersionToDevice
    config_context = sync_network_data_models.SyncNetworkDataConfigContext

    primary_ips = None

    top_level = [
        "ip_address",
        "vlan",
        "vrf",
        "device",
        "ipaddress_to_interface",
        "untagged_vlan_to_interface",
        "tagged_vlans_to_interface",
        "lag_to_interface",
        "vrf_to_interface",
        "prefix_to_vrf",
        "cable",
        "software_version",
        "software_version_to_device",
        "config_context",
    ]

    def _cache_primary_ips(self, device_queryset):
        """
        Create a cache of primary ip address for devices.

        If the primary ip address of a device is unset due to the deletion
        of an interface, this cache is used to reset it in sync_complete().
        """
        self.primary_ips = {}
        for device in device_queryset.filter(Q(primary_ip4__isnull=False) | Q(primary_ip6__isnull=False)):
            self.primary_ips[device.id] = device.primary_ip.id

    def load_param_mac_address(self, parameter_name, database_object):
        """Convert interface mac_address to string."""
        if database_object.mac_address:
            return str(database_object.mac_address)
        return ""

    def load_param_mtu(self, parameter_name, database_object):
        """Convert interface mtu to string."""
        if database_object.mtu:
            return str(database_object.mtu)
        return ""

    def load_ip_addresses(self):
        """Load IP addresses into the DiffSync store.

        Only IP Addresses that were returned by the CommandGetter job should be loaded.
        """
        ip_address_hosts = set()
        for _, device_data in self.job.command_getter_result.items():
            # for interface in device_data["interfaces"]:
            for _, interface_data in device_data["interfaces"].items():
                for ip_address in interface_data["ip_addresses"]:
                    if ip_address:
                        ip_address_hosts.add(ip_address["ip_address"])
        if "" in ip_address_hosts:
            ip_address_hosts.remove("")  # do not attempt to filter ip addresses with empty strings
        for ip_address in IPAddress.objects.filter(
            host__in=ip_address_hosts,
            parent__namespace__name=self.job.namespace.name,
        ):
            network_ip_address = self.ip_address(
                adapter=self,
                host=ip_address.host,
                namespace=ip_address.parent.namespace.name,
                mask_length=ip_address.mask_length,
                type=ip_address.type,
                ip_version=ip_address.ip_version,
                status__name=ip_address.status.name,
            )
            try:
                network_ip_address.model_flags = DiffSyncModelFlags.SKIP_UNMATCHED_DST
                self.add(network_ip_address)
            except diffsync.exceptions.ObjectAlreadyExists:
                self.job.logger.warning(
                    f"{network_ip_address} is already loaded to the DiffSync store. This is a duplicate IP Address."
                )
        return ip_address_hosts

    def load_vlans(self):
        """
        Load Vlans into the Diffsync store.

        Only Vlans that share locations with devices included in the sync should be loaded.
        """
        # TODO: update this to support multiple locations per VLAN after the setting for this feature has been added.
        location_ids = list(self.job.devices_to_load.values_list("location__id", flat=True))
        for vlan in VLAN.objects.filter(locations__in=location_ids):
            if (
                vlan.locations.count() > 1
            ):  # TODO: A conditional check will be needed here to support multiple locations per VLAN
                if self.job.debug:
                    self.job.logger.debug(
                        f"Vlan {vlan.name} has multiple locations. Skipping Vlan load for {vlan.name}."
                    )
                continue
            network_vlan = self.vlan(
                adapter=self,
                name=vlan.name,
                vid=vlan.vid,
                location_natural_key=vlan.location.natural_key(),
            )
            try:
                network_vlan.model_flags = DiffSyncModelFlags.SKIP_UNMATCHED_DST
                self.add(network_vlan)
            except diffsync.exceptions.ObjectAlreadyExists:
                pass

    def load_tagged_vlans_to_interface(self):
        """
        Load Tagged VLAN interface assignments into the Diffsync store.

        Only Vlan assignments that were returned by the CommandGetter job should be loaded.
        """
        for device in self.job.devices_to_load:
            for interface in device.all_interfaces:
                tagged_vlans = []
                for vlan in interface.tagged_vlans.all():
                    vlan_dict = {}
                    vlan_dict["name"] = vlan.name
                    vlan_dict["id"] = str(vlan.vid)
                    tagged_vlans.append(vlan_dict)
                sorted_tagged_vlans = sorted(tagged_vlans, key=lambda x: x["id"])

                network_tagged_vlans_to_interface = self.tagged_vlans_to_interface(
                    adapter=self,
                    device__name=device.name,
                    name=interface.name,
                    tagged_vlans=sorted_tagged_vlans,
                )
                network_tagged_vlans_to_interface.model_flags = DiffSyncModelFlags.SKIP_UNMATCHED_DST
                self.add(network_tagged_vlans_to_interface)

    def load_untagged_vlan_to_interface(self):
        """
        Load UnTagged VLAN interface assignments into the Diffsync store.

        Only UnTagged Vlan assignments that were returned by the CommandGetter job should be synced.
        """
        for device in self.job.devices_to_load:
            for interface in device.all_interfaces:
                untagged_vlan = {}
                if interface.untagged_vlan:
                    untagged_vlan["name"] = interface.untagged_vlan.name
                    untagged_vlan["id"] = str(interface.untagged_vlan.vid)

                network_untagged_vlan_to_interface = self.untagged_vlan_to_interface(
                    adapter=self,
                    device__name=device.name,
                    name=interface.name,
                    untagged_vlan=untagged_vlan,
                )
                network_untagged_vlan_to_interface.model_flags = DiffSyncModelFlags.SKIP_UNMATCHED_DST
                self.add(network_untagged_vlan_to_interface)

    def load_lag_to_interface(self):
        """
        Load Lag interface assignments into the Diffsync store.

        Only Lag assignments that were returned by the CommandGetter job should be synced.
        """
        for device in self.job.devices_to_load:
            for interface in device.all_interfaces:
                network_lag_to_interface = self.lag_to_interface(
                    adapter=self,
                    device__name=device.name,
                    name=interface.name,
                    lag__interface__name=interface.lag.name if interface.lag else "",
                )
                network_lag_to_interface.model_flags = DiffSyncModelFlags.SKIP_UNMATCHED_DST
                self.add(network_lag_to_interface)

    def load_vrfs(self):
        """
        Load Vrfs into the Diffsync store.

        Only Vrfs that were returned by the CommandGetter job should be synced.
        """
        for vrf in VRF.objects.all():
            network_vrf = self.vrf(
                adapter=self,
                name=vrf.name,
                namespace__name=vrf.namespace.name,
            )
            try:
                network_vrf.model_flags = DiffSyncModelFlags.SKIP_UNMATCHED_DST
                self.add(network_vrf)
            except diffsync.exceptions.ObjectAlreadyExists:
                continue

    def load_vrf_to_interface(self):
        """
        Load Vrf to  interface assignments into the Diffsync store.

        Only Vrf assignments that were returned by the CommandGetter job should be synced.
        """
        for device in self.job.devices_to_load:
            for interface in device.all_interfaces:
                vrf = {}
                if interface.vrf:
                    vrf["name"] = interface.vrf.name

                network_vrf_to_interface = self.vrf_to_interface(
                    adapter=self,
                    device__name=device.name,
                    name=interface.name,
                    vrf=vrf,
                )
                network_vrf_to_interface.model_flags = DiffSyncModelFlags.SKIP_UNMATCHED_DST
                self.add(network_vrf_to_interface)

    def load_prefix_to_vrf(self):
        """Load existing Prefix-to-VRF associations reachable via synced devices' IPs.

        Scope: prefixes that are parents of IP addresses on synced devices' interfaces,
        within the job namespace. SKIP_UNMATCHED_DST keeps the diff additive — pre-existing
        associations not seen by this sync are not deleted.
        """
        namespace = self.job.namespace
        seen = set()
        for device in self.job.devices_to_load:
            for interface in device.all_interfaces:
                for ip_address in interface.ip_addresses.all():
                    parent = ip_address.parent
                    if parent is None or parent.namespace_id != namespace.id:
                        continue
                    for vrf in parent.vrfs.filter(namespace=namespace):
                        key = (parent.pk, vrf.pk)
                        if key in seen:
                            continue
                        seen.add(key)
                        record = self.prefix_to_vrf(
                            adapter=self,
                            namespace__name=namespace.name,
                            prefix=str(parent.prefix),
                            vrf__name=vrf.name,
                        )
                        record.model_flags = DiffSyncModelFlags.SKIP_UNMATCHED_DST
                        try:
                            self.add(record)
                        except diffsync.exceptions.ObjectAlreadyExists:
                            continue

    def load_cables(self):
        """
        Load Cables into diffsync store.

        Only cables returned by the CommandGetter job should be synced.
        """
        dcim_interface_content_type = ContentType.objects.get_for_model(Interface)
        for device in self.job.devices_to_load:
            for cable in device.get_cables():
                if (
                    cable.termination_a_type != dcim_interface_content_type
                    or cable.termination_b_type != dcim_interface_content_type
                ):
                    self.job.logger.warning(
                        f"Skipping Cable: {cable}. Only cables with interface terminations are supported."
                    )
                    continue
                if not cable.termination_a.device or not cable.termination_b.device:
                    self.job.logger.warning(
                        f"Skipping Cable: {cable}. Only cables connected to device interfaces are supported."
                    )
                if cable.termination_b.device.name == "" or cable.termination_a.device.name == "":
                    self.job.logger.warning(
                        f"Device attached to a cable is missing a name. Devices must have a name to utilize cable onboarding."
                        f"Skipping Cable: {cable}"
                    )
                    continue
                if cable.termination_a.device.name < cable.termination_b.device.name:
                    termination_a_device = cable.termination_a.device.name
                    termination_a_interface = cable.termination_a.name
                    termination_b_device = cable.termination_b.device.name
                    termination_b_interface = cable.termination_b.name
                else:
                    termination_a_device = cable.termination_b.device.name
                    termination_a_interface = cable.termination_b.name
                    termination_b_device = cable.termination_a.device.name
                    termination_b_interface = cable.termination_a.name

                network_cable = self.cable(
                    adapter=self,
                    status__name=cable.status.name,
                    termination_a__app_label="dcim",
                    termination_a__model="interface",
                    termination_a__device__name=termination_a_device,
                    termination_a__name=termination_a_interface,
                    termination_b__app_label="dcim",
                    termination_b__model="interface",
                    termination_b__device__name=termination_b_device,
                    termination_b__name=termination_b_interface,
                )

                try:
                    self.add(network_cable)
                    network_cable.pk = cable.pk
                    if self.job.debug:
                        self.job.logger.debug(f"Loaded Cable: {network_cable}")
                except diffsync.exceptions.ObjectAlreadyExists:
                    continue

    def load_software_versions(self):
        """Load Software Versions into the Diffsync store."""
        for software_version in SoftwareVersion.objects.all():
            network_software_version = self.software_version(
                adapter=self,
                version=software_version.version,
                platform__name=software_version.platform.name,
            )
            try:
                network_software_version.model_flags = DiffSyncModelFlags.SKIP_UNMATCHED_DST
                self.add(network_software_version)
            except diffsync.exceptions.ObjectAlreadyExists:
                continue

    def load_software_version_to_device(self):
        """Load Software Version to Device assignments into the Diffsync store."""
        for device in self.job.devices_to_load:
            network_software_version_to_device = self.software_version_to_device(
                adapter=self,
                name=device.name,
                software_version__version=device.software_version.version if device.software_version else "",
            )
            network_software_version_to_device.model_flags = DiffSyncModelFlags.SKIP_UNMATCHED_DST
            self.add(network_software_version_to_device)

    def load_config_context(self):
        """Load the device-onboarding-managed config context slice from each device.

        Reads ONLY local_config_context_data[MANAGED_OWNER_KEY] so the diff is bounded to this
        app's namespace — other config-context sources (Git data sources, manual entry, scoped
        ConfigContext objects) never enter the comparison. Scoped to devices_to_load.
        """
        for device in self.job.devices_to_load:
            managed = (device.local_config_context_data or {}).get(MANAGED_OWNER_KEY, {})
            config_context = self.config_context(
                adapter=self,
                device__name=device.name,
                data=managed or {},
            )
            config_context.model_flags = DiffSyncModelFlags.SKIP_UNMATCHED_DST
            self.add(config_context)

    def _handle_single_parameter(self, parameters, parameter_name, database_object, diffsync_model):
        """Overload parameter handling to add special handling for modular interfaces."""
        if parameter_name == "device__name":
            if database_object.parent:
                parameters["device__name"] = database_object.parent.name
            else:
                parameters["device__name"] = ""
        elif parameter_name == "interface__device__name":
            if database_object.interface.parent:
                parameters["interface__device__name"] = database_object.interface.parent.name
            else:
                parameters["interface__device__name"] = ""
        else:
            super()._handle_single_parameter(parameters, parameter_name, database_object, diffsync_model)

    def load(self):
        """Generic implementation of the load function."""
        if not hasattr(self, "top_level") or not self.top_level:
            raise ValueError("'top_level' needs to be set on the class.")

        self._cache_primary_ips(device_queryset=self.job.devices_to_load)
        for model_name in self.top_level:
            if model_name == "ip_address":
                self.load_ip_addresses()
            elif model_name == "vlan":
                if self.job.sync_vlans:
                    self.load_vlans()
            elif model_name == "vrf":
                if self.job.sync_vrfs:
                    self.load_vrfs()
            elif model_name == "tagged_vlans_to_interface":
                if self.job.sync_vlans:
                    self.load_tagged_vlans_to_interface()
            elif model_name == "untagged_vlan_to_interface":
                if self.job.sync_vlans:
                    self.load_untagged_vlan_to_interface()
            elif model_name == "lag_to_interface":
                self.load_lag_to_interface()
            elif model_name == "vrf_to_interface":
                if self.job.sync_vrfs:
                    self.load_vrf_to_interface()
            elif model_name == "prefix_to_vrf":
                if self.job.sync_vrfs and self.job.sync_vrf_to_prefix:
                    self.load_prefix_to_vrf()
            elif model_name == "cable":
                if self.job.sync_cables:
                    self.load_cables()
            elif model_name == "software_version":
                if self.job.sync_software_version:
                    self.load_software_versions()
            elif model_name == "software_version_to_device":
                if self.job.sync_software_version:
                    self.load_software_version_to_device()
            elif model_name == "config_context":
                if self.job.sync_config_context:
                    self.load_config_context()
            else:
                diffsync_model = self._get_diffsync_class(model_name)
                self._load_objects(diffsync_model)

    def sync_complete(self, source, diff, *args, **kwargs):
        """
        Assign the primary ip address to a device and update the management interface setting.

        Syncing interfaces may result in the deletion of the original management interface. If
        this happens, the primary IP Address for the device should be set and the management only
        option on the appropriate interface should be set to True.

        This method only runs if data was changed.
        """
        if self.job.debug:
            self.job.logger.debug("Sync Complete method called, checking for missing primary ip addresses...")
        for device in self.job.devices_to_load.all():  # refresh queryset after sync is complete
            if not device.primary_ip:
                ip_address = ""
                if not self.primary_ips.get(device.id):
                    self.job.logger.info(f"No primary IP Address was previously assigned for Device: {device.name}.")
                    continue
                try:
                    ip_address = IPAddress.objects.get(id=self.primary_ips[device.id])
                    device.primary_ip4 = ip_address
                    device.validated_save()
                    self.job.logger.info(f"Assigning {ip_address} as primary IP Address for Device: {device.name}")
                except Exception as err:  # pylint: disable=broad-exception-caught
                    self.job.logger.error(
                        f"Unable to set Primary IP for {device.name}, {err.args}. "
                        "Please check the primary IP Address assignment for this device."
                    )
                if ip_address:
                    try:
                        interface = device.all_interfaces.get(ip_addresses__in=[ip_address])
                        interface.mgmt_only = True
                        interface.validated_save()
                        self.job.logger.info(
                            f"Management only set for interface: {interface.name} on device: {device.name}"
                        )
                    except Exception as err:  # pylint: disable=broad-exception-caught
                        self.job.logger.error(
                            "Failed to set management only on the "
                            f"management interface for {device.name}, {err}, {err.args}"
                        )
                else:
                    self.job.logger.error(
                        f"Failed to set management only on the managmeent interface for {device.name}"
                    )
        return super().sync_complete(source, diff, *args, **kwargs)


class MacUnixExpandedUppercase(mac_unix_expanded):
    """Mac Unix Expanded Uppercase."""

    word_fmt = "%.2X"


class SyncNetworkDataNetworkAdapter(diffsync.Adapter):
    """Adapter for loading Network data."""

    def __init__(self, *args, job, sync=None, **kwargs):
        """Instantiate this class, but do not load data immediately from the local system."""
        super().__init__(*args, **kwargs)
        self.job = job
        self.sync = sync

    device = sync_network_data_models.SyncNetworkDataDevice
    interface = sync_network_data_models.SyncNetworkDataInterface
    ip_address = sync_network_data_models.SyncNetworkDataIPAddress
    ipaddress_to_interface = sync_network_data_models.SyncNetworkDataIPAddressToInterface
    vlan = sync_network_data_models.SyncNetworkDataVLAN
    vrf = sync_network_data_models.SyncNetworkDataVRF
    tagged_vlans_to_interface = sync_network_data_models.SyncNetworkDataTaggedVlansToInterface
    untagged_vlan_to_interface = sync_network_data_models.SyncNetworkDataUnTaggedVlanToInterface
    lag_to_interface = sync_network_data_models.SyncNetworkDataLagToInterface
    vrf_to_interface = sync_network_data_models.SyncNetworkDataVrfToInterface
    prefix_to_vrf = sync_network_data_models.SyncNetworkDataPrefixToVrf
    cable = sync_network_data_models.SyncNetworkDataCable
    software_version = sync_network_data_models.SyncNetworkSoftwareVersion
    software_version_to_device = sync_network_data_models.SyncNetworkSoftwareVersionToDevice
    config_context = sync_network_data_models.SyncNetworkDataConfigContext

    top_level = [
        "ip_address",
        "vlan",
        "vrf",
        "device",
        "ipaddress_to_interface",
        "untagged_vlan_to_interface",
        "tagged_vlans_to_interface",
        "lag_to_interface",
        "vrf_to_interface",
        "prefix_to_vrf",
        "cable",
        "software_version",
        "software_version_to_device",
        "config_context",
    ]

    def _handle_failed_devices(self, device_data):
        """
        Handle result data from failed devices.

        If a device fails to return expected data, log the result
        and remove it from the data to be loaded into the diffsync store.
        """
        failed_devices = []

        # Iterate over a copy of device_data to avoid modifying the dictionary while iterating
        for hostname in list(device_data.keys()):
            if device_data[hostname].get("failed"):
                self.job.logger.error(
                    f"{hostname}: Connection or data error, this device will not be synced. "
                    f"{device_data[hostname].get('failed_reason')}"
                )
                failed_devices.append(hostname)
        # remove devices that failed from the command getter results
        for hostname in failed_devices:
            del device_data[hostname]

        device_queryset, devices_with_errors = diffsync_utils.generate_device_queryset_from_command_getter_result(
            job=self.job, command_getter_result=device_data
        )

        # remove devices that have errors found while creating the queryset from the command getter results
        # Iterate over a copy of devices_with_errors to avoid modifying the list while iterating
        for hostname in list(devices_with_errors):
            if hostname in device_data:
                del device_data[hostname]

        failed_devices = failed_devices + devices_with_errors
        if failed_devices:
            self.job.logger.warning(f"Failed devices: {failed_devices}")

        self.job.command_getter_result = copy.deepcopy(device_data)
        self.job.devices_to_load = device_queryset

    def _handle_general_load_exception(self, error, hostname, data, model_type):
        """If a diffsync model fails to load, log the error."""
        self.job.logger.error(f"Failed to load {model_type} model for {hostname}. {error}, {error.args}")
        if self.job.debug:
            self.job.logger.debug(f"HOSTNAME: {hostname}, DATA: {data}")

    def execute_command_getter(self):
        """Query devices for data."""
        result = sync_network_data_command_getter(
            self.job,
            self.job.logger.getEffectiveLevel(),
        )
        # verify data returned is a dict
        data_type_check = diffsync_utils.check_data_type(result)
        if self.job.debug:
            self.job.logger.debug(f"CommandGetter data type check result: {data_type_check}")
        if data_type_check:
            self._handle_failed_devices(device_data=result)
        else:
            self.job.logger.error(
                "Data returned from CommandGetter is not the correct type. No devices will be onboarded"
            )
            raise ValidationError("Unexpected data returned from CommandGetter.")

    def _exclude_filtered_out_devices(self):
        """Drop discovery entries for hostnames that didn't pass the queryset filter.

        Without this, every load_*() method in this adapter iterates over
        self.job.command_getter_result for ALL discovered hostnames — including those
        excluded from devices_to_load by the (name, serial) filter when
        update_devices_with_changed_serial is OFF. The result was silent writes of
        interfaces, cables, IPs, VLANs, etc. for devices the user explicitly opted out
        of via the filter. Mutating the shared dict here also propagates the filter to
        the Nautobot adapter's load_ip_addresses (which iterates the same dict), since
        that adapter runs after this one in the SSOT base flow.
        """
        if self.job.devices_to_load is None:
            return
        valid_names = set(self.job.devices_to_load.values_list("name", flat=True))
        excluded = sorted(h for h in self.job.command_getter_result if h not in valid_names)
        if not excluded:
            return
        self.job.logger.warning(
            "Excluded %d device(s) from network data sync — name/serial mismatch with "
            "Nautobot and update_devices_with_changed_serial is OFF: %s",
            len(excluded),
            ", ".join(excluded),
        )
        self.job.command_getter_result = {h: d for h, d in self.job.command_getter_result.items() if h in valid_names}

    def _process_mac_address(self, mac_address):
        """Convert a mac address to match the value stored by Nautobot."""
        if mac_address:
            return str(EUI(mac_address, version=48, dialect=MacUnixExpandedUppercase))
        return ""

    def load_devices(self):
        """Load devices into the DiffSync store."""
        for hostname, device_data in self.job.command_getter_result.items():
            try:
                network_device = self.device(
                    adapter=self,
                    name=hostname,
                    serial=device_data["serial"],
                    last_network_data_sync=datetime.datetime.now().date().isoformat(),
                )
                self.add(network_device)
            except Exception as err:  # pylint: disable=broad-exception-caught
                self._handle_general_load_exception(error=err, hostname=hostname, data=device_data, model_type="device")
                continue
            for interface_name, interface_data in device_data["interfaces"].items():
                try:
                    network_interface = self.load_interface(hostname, interface_name, interface_data)
                    network_device.add_child(network_interface)
                except Exception as err:  # pylint: disable=broad-exception-caught
                    self._handle_general_load_exception(
                        error=err,
                        hostname=hostname,
                        data=device_data,
                        model_type="interface",
                    )
                    continue

    # def _get_vlan_name(self, interface_data):
    #     """Given interface data returned from a device, process and return the vlan name."""
    #     vlan_name = ""
    #     if self.job.sync_vlans:
    #         vlan_name = interface_data["untagged_vlan"]["name"] if interface_data["untagged_vlan"] else ""
    #     return vlan_name

    def load_interface(self, hostname, interface_name, interface_data):
        """Load an interface into the DiffSync store."""
        # Nautobot does not allow a speed to be set on LAG or virtual interfaces.
        # An empty/unparseable speed is normalized to an empty list by the formatter.
        speed = interface_data.get("speed")
        if not isinstance(speed, int) or interface_data["type"] in ("lag", "virtual"):
            speed = None
        network_interface = self.interface(
            adapter=self,
            name=interface_name,
            device__name=hostname,
            status__name=self.job.interface_status.name,
            type=interface_data["type"],
            mac_address=self._process_mac_address(mac_address=interface_data["mac_address"]),
            mtu=interface_data["mtu"] if interface_data["mtu"] else "1500",
            description=interface_data["description"],
            enabled=interface_data["link_status"],
            mode=interface_data["802.1Q_mode"],
            speed=speed,
            parent_interface__name=None,
            lag__name=None,
            # untagged_vlan__name=self._get_vlan_name(interface_data=interface_data),
        )
        self.add(network_interface)
        return network_interface

    def load_ip_addresses(self):
        """Load IP addresses into the DiffSync store."""
        for (  # pylint: disable=too-many-nested-blocks
            hostname,
            device_data,
        ) in self.job.command_getter_result.items():
            if self.job.debug:
                self.job.logger.debug(f"Loading IP Addresses from {hostname}")
            # for interface in device_data["interfaces"]:
            for interface_name, interface_data in device_data["interfaces"].items():
                if interface_data["ip_addresses"]:
                    for ip_address in interface_data["ip_addresses"]:
                        if ip_address.get("ip_address"):  # the ip_address and mask_length may be empty, skip these
                            if self.job.debug:
                                self.job.logger.debug(f"Loading {ip_address} from {interface_name} on {hostname}")
                            try:
                                network_ip_address = self.ip_address(
                                    adapter=self,
                                    host=ip_address["ip_address"],
                                    namespace=self.job.namespace.name,
                                    mask_length=int(ip_address["prefix_length"]),
                                    type="host",
                                    ip_version=4,
                                    status__name=self.job.ip_address_status.name,
                                )
                                self.add(network_ip_address)
                            except diffsync.exceptions.ObjectAlreadyExists:
                                self.job.logger.warning(
                                    f"{network_ip_address} is already loaded to the "
                                    "DiffSync store. This is a duplicate IP Address."
                                )
                                continue
                            except (
                                Exception  # pylint: disable=broad-exception-caught
                            ) as err:
                                self._handle_general_load_exception(
                                    error=err,
                                    hostname=hostname,
                                    data=device_data,
                                    model_type="ip_address",
                                )
                                continue

    def load_vlans(self):
        """Load vlans into the Diffsync store."""
        location_natural_keys = {}
        for device in self.job.devices_to_load:
            location_natural_keys[device.name] = device.location.natural_key()

        for (
            hostname,
            device_data,
        ) in self.job.command_getter_result.items():  # pylint: disable=too-many-nested-blocks
            if self.job.debug:
                self.job.logger.debug(f"Loading Vlans from {hostname}")
            for _, interface_data in device_data["interfaces"].items():
                # add tagged vlans
                for tagged_vlan in interface_data["tagged_vlans"]:
                    try:
                        network_vlan = self.vlan(
                            adapter=self,
                            name=tagged_vlan["name"],
                            vid=tagged_vlan["id"],
                            location_natural_key=location_natural_keys[hostname],
                        )
                        self.add(network_vlan)
                    except diffsync.exceptions.ObjectAlreadyExists:
                        continue
                    except Exception as err:  # pylint: disable=broad-exception-caught
                        self._handle_general_load_exception(
                            error=err,
                            hostname=hostname,
                            data=device_data,
                            model_type="vlan",
                        )
                        continue
                # check for untagged vlan and add if necessary, skip VLAN 0
                if interface_data["untagged_vlan"] and interface_data["untagged_vlan"].get("id") == "0":
                    self.job.logger.warning("Interface with untagged vlan 0 found. Skipping untagged vlan load.")
                    continue

                if interface_data["untagged_vlan"]:
                    try:
                        network_vlan = self.vlan(
                            adapter=self,
                            name=interface_data["untagged_vlan"]["name"],
                            vid=interface_data["untagged_vlan"]["id"],
                            location_natural_key=location_natural_keys[hostname],
                        )
                        self.add(network_vlan)
                    except diffsync.exceptions.ObjectAlreadyExists:
                        continue
                    except Exception as err:  # pylint: disable=broad-exception-caught
                        self._handle_general_load_exception(
                            error=err,
                            hostname=hostname,
                            data=device_data,
                            model_type="vlan",
                        )
                        continue

    def load_vrfs(self):
        """Load vrfs into the Diffsync store."""
        for (
            hostname,
            device_data,
        ) in self.job.command_getter_result.items():  # pylint: disable=too-many-nested-blocks
            if self.job.debug:
                self.job.logger.debug(f"Loading Vrfs from {hostname}")
            # for interface in device_data["interfaces"]:
            for _, interface_data in device_data["interfaces"].items():
                if interface_data["vrf"]:
                    try:
                        network_vrf = self.vrf(
                            adapter=self,
                            name=interface_data["vrf"]["name"],
                            namespace__name=self.job.namespace.name,
                        )
                        self.add(network_vrf)
                    except diffsync.exceptions.ObjectAlreadyExists:
                        continue
                    except Exception as err:  # pylint: disable=broad-exception-caught
                        self._handle_general_load_exception(
                            error=err,
                            hostname=hostname,
                            data=device_data,
                            model_type="vrf",
                        )
                        continue

    def load_ip_address_to_interfaces(self):
        """Load ip address interface assignments into the Diffsync store."""
        for (
            hostname,
            device_data,
        ) in self.job.command_getter_result.items():  # pylint: disable=too-many-nested-blocks
            for interface_name, interface_data in device_data["interfaces"].items():
                for ip_address in interface_data["ip_addresses"]:
                    if ip_address["ip_address"]:  # the ip_address and mask_length may be empty, skip these
                        try:
                            network_ip_address_to_interface = self.ipaddress_to_interface(
                                adapter=self,
                                interface__device__name=hostname,
                                interface__name=interface_name,
                                ip_address__host=ip_address["ip_address"],
                                ip_address__parent__namespace__name=self.job.namespace.name,
                                ip_address__mask_length=(
                                    int(ip_address["prefix_length"]) if ip_address["prefix_length"] else None
                                ),
                            )
                            self.add(network_ip_address_to_interface)
                        except (
                            Exception  # pylint: disable=broad-exception-caught
                        ) as err:
                            self._handle_general_load_exception(
                                error=err,
                                hostname=hostname,
                                data=device_data,
                                model_type="ip_address to interface",
                            )
                            continue

    def load_tagged_vlans_to_interface(self):
        """Load tagged vlan to interface assignments into the Diffsync store."""
        for hostname, device_data in self.job.command_getter_result.items():
            # for interface in device_data["interfaces"]:
            for interface_name, interface_data in device_data["interfaces"].items():
                try:
                    sorted_tagged_vlans = sorted(interface_data["tagged_vlans"], key=lambda x: x["id"])
                    network_tagged_vlans_to_interface = self.tagged_vlans_to_interface(
                        adapter=self,
                        device__name=hostname,
                        name=interface_name,
                        tagged_vlans=sorted_tagged_vlans,
                    )
                    self.add(network_tagged_vlans_to_interface)
                except Exception as err:  # pylint: disable=broad-exception-caught
                    self._handle_general_load_exception(
                        error=err,
                        hostname=hostname,
                        data=device_data,
                        model_type="tagged vlan to interface",
                    )
                    continue

    def load_untagged_vlan_to_interface(self):
        """Load untagged vlan to interface assignments into the Diffsync store."""
        for hostname, device_data in self.job.command_getter_result.items():
            for interface_name, interface_data in device_data["interfaces"].items():
                try:
                    if interface_data["untagged_vlan"] and interface_data["untagged_vlan"].get("id") == "0":
                        self.job.logger.warning("Interface with untagged vlan 0 found. Skipping untagged vlan load.")
                        continue
                    network_untagged_vlan_to_interface = self.untagged_vlan_to_interface(
                        adapter=self,
                        device__name=hostname,
                        name=interface_name,
                        # A command mapper without `iterable_type: dict` returns [] when there is no untagged VLAN.
                        untagged_vlan=interface_data["untagged_vlan"] or {},
                    )
                    self.add(network_untagged_vlan_to_interface)

                except Exception as err:  # pylint: disable=broad-exception-caught
                    self._handle_general_load_exception(
                        error=err,
                        hostname=hostname,
                        data=device_data,
                        model_type="untagged vlan to interface",
                    )
                    continue

    def load_lag_to_interface(self):
        """Load lag interface assignments into the Diffsync store."""
        for hostname, device_data in self.job.command_getter_result.items():
            # for interface in device_data["interfaces"]:
            for interface_name, interface_data in device_data["interfaces"].items():
                try:
                    network_lag_to_interface = self.lag_to_interface(
                        adapter=self,
                        device__name=hostname,
                        name=interface_name,
                        lag__interface__name=(interface_data["lag"] if interface_data["lag"] else ""),
                    )
                    self.add(network_lag_to_interface)
                except Exception as err:  # pylint: disable=broad-exception-caught
                    self._handle_general_load_exception(
                        error=err,
                        hostname=hostname,
                        data=device_data,
                        model_type="lag to interface",
                    )
                    continue

    def load_vrf_to_interface(self):
        """Load Vrf to interface assignments into the Diffsync store."""
        for hostname, device_data in self.job.command_getter_result.items():
            for interface_name, interface_data in device_data["interfaces"].items():
                try:
                    network_vrf_to_interface = self.vrf_to_interface(
                        adapter=self,
                        device__name=hostname,
                        name=interface_name,
                        vrf=interface_data["vrf"],
                    )
                    self.add(network_vrf_to_interface)
                except Exception as err:  # pylint: disable=broad-exception-caught
                    self._handle_general_load_exception(
                        error=err,
                        hostname=hostname,
                        data=device_data,
                        model_type="vrf to interface",
                    )
                    continue

    def load_prefix_to_vrf(self):
        """Load Prefix-to-VRF associations from CommandGetter results.

        For each interface's reported VRF + IP, resolves the parent prefix the same
        way the destination does: by reading the IP's actual `parent` in Nautobot.
        Falls back to computing the network arithmetically when the IP isn't in
        Nautobot yet (a new IP will be created by `SyncNetworkDataIPAddress`, which
        also creates the parent prefix at the IP's mask length, so arithmetic agrees).
        """
        namespace = self.job.namespace
        seen = set()
        for hostname, device_data in self.job.command_getter_result.items():
            for interface_name, interface_data in device_data.get("interfaces", {}).items():
                vrf_data = interface_data.get("vrf") or {}
                vrf_name = vrf_data.get("name")
                if not vrf_name:
                    continue
                for ip_address_data in interface_data.get("ip_addresses", []) or []:
                    host = ip_address_data.get("ip_address")
                    prefix_length = ip_address_data.get("prefix_length")
                    if not host or not prefix_length:
                        continue

                    prefix_str = None
                    existing_ip = (
                        IPAddress.objects.filter(host=host, parent__namespace=namespace)
                        .select_related("parent")
                        .first()
                    )
                    if existing_ip is not None and existing_ip.parent is not None:
                        prefix_str = str(existing_ip.parent.prefix)
                    else:
                        try:
                            prefix_str = str(ipaddress.ip_interface(f"{host}/{prefix_length}").network)
                        except (ValueError, TypeError):
                            if self.job.debug:
                                self.job.logger.debug(
                                    f"Could not compute parent prefix from {host}/{prefix_length} "
                                    f"on {interface_name}@{hostname}; skipping prefix-to-vrf load."
                                )
                            continue

                    key = (prefix_str, vrf_name)
                    if key in seen:
                        continue
                    seen.add(key)
                    try:
                        record = self.prefix_to_vrf(
                            adapter=self,
                            namespace__name=namespace.name,
                            prefix=prefix_str,
                            vrf__name=vrf_name,
                        )
                        self.add(record)
                    except diffsync.exceptions.ObjectAlreadyExists:
                        continue
                    except Exception as err:  # pylint: disable=broad-exception-caught
                        self._handle_general_load_exception(
                            error=err,
                            hostname=hostname,
                            data=device_data,
                            model_type="prefix to vrf",
                        )
                        continue

    def load_cables(self):  # pylint: disable=inconsistent-return-statements
        """Load cables into the Diffsync store."""
        for hostname, device_data in self.job.command_getter_result.items():
            if "cables" not in device_data:
                self.job.logger.warning(f"No cable data found for {hostname}. Skipping cable load.")
                return
            if self.job.debug:
                self.job.logger.debug(f"Loading Cables from {hostname}")
                self.job.logger.debug(f"Cable Data: {device_data['cables']}")

            # last case check to make sure cable data is returned and returned in the correct format (list of dict)

            try:
                for neighbor_data in device_data["cables"]:
                    try:
                        local_interface = canonical_interface_name(neighbor_data["local_interface"])
                    except KeyError as error:
                        error.args = error.args + "Local interface is missing a name."
                        self._handle_general_load_exception(
                            error=error,
                            hostname=hostname,
                            data=neighbor_data,
                            model_type="cable",
                        )
                        continue

                    try:
                        remote_interface = canonical_interface_name(neighbor_data["remote_interface"])
                    except KeyError as error:
                        error.args = error.args + "Remote interface is missing a name."
                        self._handle_general_load_exception(
                            error=error,
                            hostname=hostname,
                            data=neighbor_data,
                            model_type="cable",
                        )
                        continue

                    try:
                        remote_device = neighbor_data["remote_device"]
                    except KeyError as error:
                        error.args = error.args + "Remote device is missing a name."
                        self._handle_general_load_exception(
                            error=error,
                            hostname=hostname,
                            data=neighbor_data,
                            model_type="cable",
                        )
                        continue

                    if self.job.debug:
                        self.job.logger.debug(f"Neighbor Data: {neighbor_data}")

                    # always put the alphabetically first device as termination a
                    if hostname < remote_device:
                        termination_a_device = hostname
                        termination_a_interface = local_interface
                        termination_b_device = remote_device
                        termination_b_interface = remote_interface
                    else:
                        termination_a_device = remote_device
                        termination_a_interface = remote_interface
                        termination_b_device = hostname
                        termination_b_interface = local_interface

                    network_cable = self.cable(
                        adapter=self,
                        status__name="Connected",  # ask for default status in the job form
                        termination_a__app_label="dcim",
                        termination_a__model="interface",
                        termination_a__device__name=termination_a_device,
                        termination_a__name=termination_a_interface,
                        termination_b__app_label="dcim",
                        termination_b__model="interface",
                        termination_b__device__name=termination_b_device,
                        termination_b__name=termination_b_interface,
                    )
                    try:
                        self.add(network_cable)
                        if self.job.debug:
                            self.job.logger.debug(f"Loaded Cable: {network_cable}")
                    except diffsync.exceptions.ObjectAlreadyExists:
                        # object already in the diffsync store.
                        pass
            except KeyError as error:
                error.args = (
                    error.args
                    + "Cable data/cable key is missing from the returned device data or returned data is not a list."
                )
                self._handle_general_load_exception(
                    error=error,
                    hostname=hostname,
                    data=device_data,
                    model_type="cable",
                )

    def load_software_versions(self):
        """Load software versions into the Diffsync store."""
        for (  # pylint: disable=too-many-nested-blocks
            hostname,
            device_data,
        ) in self.job.command_getter_result.items():
            if self.job.debug:
                self.job.logger.debug(f"Loading Software Versions from {hostname}")
            if not device_data["software_version"]:
                continue
            # Look up by hostname against the job's pre-filtered devices, not by discovered
            # serial. Serial may legitimately differ between Nautobot and discovery (stack
            # master flip, RMA, standalone→stack), and a serial-coupled lookup would crash
            # the entire load() chain with Device.DoesNotExist.
            try:
                device = self.job.devices_to_load.get(name=hostname)
            except Device.DoesNotExist:
                self.job.logger.warning("%s: device not in filter set, skipping software version load.", hostname)
                continue
            try:
                network_software_version = self.software_version(
                    adapter=self,
                    platform__name=device.platform.name,
                    version=device_data["software_version"],
                )
                self.add(network_software_version)
            except diffsync.exceptions.ObjectAlreadyExists:
                continue

    def load_software_version_to_device(self):
        """Load software version to device assignments into the Diffsync store."""
        for (  # pylint: disable=too-many-nested-blocks
            hostname,
            device_data,
        ) in self.job.command_getter_result.items():
            if self.job.debug:
                self.job.logger.debug(f"Loading Software Version to Device assignments from {hostname}")
            if device_data["software_version"]:
                try:
                    network_software_version_to_device = self.software_version_to_device(
                        adapter=self,
                        name=hostname,
                        software_version__version=device_data["software_version"],
                    )
                    self.add(network_software_version_to_device)
                except diffsync.exceptions.ObjectAlreadyExists:
                    continue

    def load_config_context(self):
        """Load supplemental config-context data collected from each device.

        Iterates the pruned command_getter_result (after _exclude_filtered_out_devices), so
        excluded/serial-drifted devices never contribute config context.
        """
        for hostname, device_data in self.job.command_getter_result.items():
            if self.job.debug:
                self.job.logger.debug(f"Loading config context from {hostname}")
            try:
                config_context = self.config_context(
                    adapter=self,
                    device__name=hostname,
                    data=device_data.get("config_context", {}),
                )
                self.add(config_context)
            except diffsync.exceptions.ObjectAlreadyExists:
                continue

    def load(self):
        """Load network data."""
        self.execute_command_getter()
        self._exclude_filtered_out_devices()
        self.load_ip_addresses()
        if self.job.sync_vlans:
            self.load_vlans()
        if self.job.sync_vrfs:
            self.load_vrfs()
        self.load_devices()
        self.load_ip_address_to_interfaces()
        if self.job.sync_vlans:
            self.load_tagged_vlans_to_interface()
            self.load_untagged_vlan_to_interface()
        self.load_lag_to_interface()
        if self.job.sync_vrfs:
            self.load_vrf_to_interface()
        if self.job.sync_vrfs and self.job.sync_vrf_to_prefix:
            self.load_prefix_to_vrf()
        if self.job.sync_cables:
            self.load_cables()
        if self.job.sync_software_version:
            self.load_software_versions()
        if self.job.sync_software_version:
            self.load_software_version_to_device()
        if self.job.sync_config_context:
            self.load_config_context()
