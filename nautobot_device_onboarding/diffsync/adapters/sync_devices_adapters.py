"""DiffSync adapters."""

from collections import defaultdict
from collections.abc import Hashable
from typing import DefaultDict, Dict, FrozenSet, Tuple, Type

import diffsync
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db.models import Model
from nautobot.dcim.models import (
    Device,
    DeviceType,
    Manufacturer,
    Platform,
)

from nautobot_device_onboarding.diffsync.models import sync_devices_models
from nautobot_device_onboarding.nornir_plays.command_getter import (
    sync_devices_command_getter,
)
from nautobot_device_onboarding.utils import diffsync_utils

ParameterSet = FrozenSet[Tuple[str, Hashable]]


class SyncDevicesNautobotAdapter(diffsync.Adapter):
    """Adapter for loading Nautobot data."""

    manufacturer = sync_devices_models.SyncDevicesManufacturer
    platform = sync_devices_models.SyncDevicesPlatform
    device = sync_devices_models.SyncDevicesDevice
    device_type = sync_devices_models.SyncDevicesDeviceType
    virtual_chassis = sync_devices_models.SyncDevicesVirtualChassis

    top_level = ["manufacturer", "platform", "device_type", "virtual_chassis", "device"]

    # This dictionary acts as an ORM cache.
    _cache: DefaultDict[str, Dict[ParameterSet, Model]]
    _cache_hits: DefaultDict[str, int] = defaultdict(int)

    def __init__(self, job, sync, *args, **kwargs):
        """Initialize the SyncDevicesNautobotAdapter."""
        super().__init__(*args, **kwargs)
        self.job = job
        self.sync = sync
        self.invalidate_cache()

    def invalidate_cache(self, zero_out_hits=True):
        """Invalidates all the objects in the ORM cache."""
        self._cache = defaultdict(dict)
        if zero_out_hits:
            self._cache_hits = defaultdict(int)

    def get_from_orm_cache(self, parameters: Dict, model_class: Type[Model]):
        """Retrieve an object from the ORM or the cache."""
        parameter_set = frozenset(parameters.items())
        content_type = ContentType.objects.get_for_model(model_class)
        model_cache_key = f"{content_type.app_label}.{content_type.model}"
        if cached_object := self._cache[model_cache_key].get(parameter_set):
            self._cache_hits[model_cache_key] += 1
            return cached_object
        # As we are using `get` here, this will error if there is not exactly one object that corresponds to the
        # parameter set. We intentionally pass these errors through.
        self._cache[model_cache_key][parameter_set] = model_class.objects.get(**dict(parameter_set))
        return self._cache[model_cache_key][parameter_set]

    def load_manufacturers(self):
        """Load manufacturer data from Nautobot."""
        for manufacturer in Manufacturer.objects.all():
            if self.job.debug:
                self.job.logger.debug("Loading Manufacturer data from Nautobot...")
            onboarding_manufacturer = self.manufacturer(adapter=self, pk=manufacturer.pk, name=manufacturer.name)
            self.add(onboarding_manufacturer)
            if self.job.debug:
                self.job.logger.debug(f"Manufacturer: {manufacturer.name} loaded.")

    def load_platforms(self):
        """Load platform data from Nautobot."""
        if self.job.debug:
            self.job.logger.debug("Loading Platform data from Nautobot...")
        for platform in Platform.objects.all():
            onboarding_platform = self.platform(
                adapter=self,
                pk=platform.pk,
                name=platform.name,
                network_driver=(platform.network_driver if platform.network_driver else ""),
                manufacturer__name=(platform.manufacturer.name if platform.manufacturer else None),
            )
            self.add(onboarding_platform)
            if self.job.debug:
                self.job.logger.debug(f"Platform: {platform.name} loaded.")

    def load_device_types(self):
        """Load device type data from Nautobot."""
        if self.job.debug:
            self.job.logger.debug("Loading DeviceType data from Nautobot...")
        for device_type in DeviceType.objects.all():
            onboarding_device_type = self.device_type(
                adapter=self,
                pk=device_type.pk,
                model=device_type.model,
                part_number=device_type.part_number,
                manufacturer__name=device_type.manufacturer.name,
            )
            self.add(onboarding_device_type)
            if self.job.debug:
                self.job.logger.debug(f"DeviceType: {device_type.model} loaded.")

    def load_virtual_chassis(self, device):
        """Add Nautobot Virtual Chassis objects as DiffSync."""
        onboarding_vc = self.virtual_chassis(
            name=device.virtual_chassis.name,
            master__name=device.virtual_chassis.master.name if device.virtual_chassis.master_id else "",
        )
        for vc_member in device.virtual_chassis.members.all().exclude(
            id=device.id
        ):  # The originating device is loaded in load_devices
            onboarding_device = self.device(
                adapter=self,
                pk=vc_member.pk,
                device_type__model=vc_member.device_type.model,
                location__name=vc_member.location.name,
                name=vc_member.name,
                platform__name=vc_member.platform.name if vc_member.platform_id else "",
                primary_ip4__host=device.primary_ip4.host if device.primary_ip4_id else "",
                role__name=vc_member.role.name,
                status__name=vc_member.status.name,
                mask_length=(device.primary_ip4.mask_length if device.primary_ip4_id else None),
                serial=vc_member.serial,
                virtual_chassis__name=vc_member.virtual_chassis.name,
                vc_position=vc_member.vc_position,
                vc_priority=vc_member.vc_priority,
            )
            self.add(onboarding_device)
            if self.job.debug:
                self.job.logger.debug(f"Device: {vc_member.name} loaded.")
        self.add(onboarding_vc)
        if self.job.debug:
            self.job.logger.debug(f"Virtual Chassis: {onboarding_vc.name} loaded.")

    def load_devices(self):
        """Load device data from Nautobot."""
        if self.job.debug:
            self.job.logger.debug("Loading Device data from Nautobot...")

        for device in Device.objects.filter(primary_ip4__host__in=list(self.job.ip_address_inventory)):
            interfaces = []
            # Only interfaces with the device's primary ip should be considered for diff calculations
            # Ultimately, only the first matching interface is used but this list could support multiple
            # interface syncs in the future.
            for interface in device.all_interfaces.order_by("name"):
                if device.primary_ip4 in interface.ip_addresses.all():
                    interfaces = [interface.name]
                    break
            if device.virtual_chassis_id:
                self.load_virtual_chassis(device)
            onboarding_device = self.device(
                adapter=self,
                pk=device.pk,
                device_type__model=device.device_type.model,
                device_type__manufacturer__name=device.device_type.manufacturer.name,
                location__name=device.location.name,
                name=device.name,
                platform__name=device.platform.name if device.platform_id else "",
                primary_ip4__host=device.primary_ip4.host if device.primary_ip4_id else "",
                primary_ip4__status__name=(device.primary_ip4.status.name if device.primary_ip4_id else ""),
                role__name=device.role.name,
                status__name=device.status.name,
                tenant__name=device.tenant.name if device.tenant else None,
                secrets_group__name=(device.secrets_group.name if device.secrets_group_id else ""),
                interfaces=interfaces,
                mask_length=(device.primary_ip4.mask_length if device.primary_ip4_id else None),
                serial=device.serial,
                virtual_chassis__name=(device.virtual_chassis.name if device.virtual_chassis_id else None),
                vc_position=device.vc_position,
                vc_priority=device.vc_priority,
            )
            self.add(onboarding_device)
            if self.job.debug:
                self.job.logger.debug(f"Device: {device.name} loaded.")

    def load(self):
        """Load nautobot data."""
        self.load_manufacturers()
        self.load_platforms()
        self.load_device_types()
        self.load_devices()


class SyncDevicesNetworkAdapter(diffsync.Adapter):
    """Adapter for loading device data from a network."""

    manufacturer = sync_devices_models.SyncDevicesManufacturer
    platform = sync_devices_models.SyncDevicesPlatform
    device = sync_devices_models.SyncDevicesDevice
    device_type = sync_devices_models.SyncDevicesDeviceType
    virtual_chassis = sync_devices_models.SyncDevicesVirtualChassis

    top_level = ["manufacturer", "platform", "device_type", "device", "virtual_chassis"]

    def __init__(self, job, sync, *args, **kwargs):
        """Initialize the SyncDevicesNetworkAdapter."""
        super().__init__(*args, **kwargs)
        self.job = job
        self.sync = sync
        self.device_data = None
        self.failed_ip_addresses = []
        self.platform_names = set()
        self.platforms_by_network_driver = {}

    def _load_platform_lookups(self):
        """Build in-memory lookups of existing Platforms by name and by network_driver."""
        for platform in Platform.objects.select_related("manufacturer").order_by("name"):
            self.platform_names.add(platform.name)
            if not platform.network_driver:
                continue
            first_platform = self.platforms_by_network_driver.setdefault(platform.network_driver, platform)
            if first_platform != platform:
                self.job.logger.warning(
                    "Platforms '%s' and '%s' share network driver '%s'; using the first.",
                    first_platform.name,
                    platform.name,
                    platform.network_driver,
                )

    def _get_platform(self, ip_address):
        """Return the existing Platform to use for a device, or None if a new Platform should be created.

        A Platform supplied on the job form or CSV is used first. Otherwise, if no Platform is named after the
        discovered network driver, an existing Platform with a matching `network_driver` is used.
        """
        form_platform = self.job.ip_address_inventory[ip_address].get("platform")
        if form_platform:
            return form_platform
        network_driver = self.device_data[ip_address].get("network_driver")
        if network_driver in self.platform_names:
            return None
        return self.platforms_by_network_driver.get(network_driver)

    def _handle_failed_devices(self, device_data):
        """
        Handle result data from failed devices.

        If a device fails to return expected data, log the result
        and remove it from the data to be loaded into the diffsync store.
        """
        self.device_data = None
        self.failed_ip_addresses = []
        for ip_address in device_data:
            if not device_data[ip_address]:
                self.job.logger.error(f"{ip_address}: Connection or data error, this device will not be synced.")
                self.failed_ip_addresses.append(ip_address)
        for ip_address in self.failed_ip_addresses:
            del device_data[ip_address]
        self.device_data = device_data

    def execute_command_getter(self):
        """Start the CommandGetterDO job to query devices for data."""
        result = sync_devices_command_getter(
            self.job,
            self.job.logger.getEffectiveLevel(),
        )
        if self.job.debug:
            self.job.logger.debug(f"Command Getter Result: {result}")
        data_type_check = diffsync_utils.check_data_type(result)
        if self.job.debug:
            self.job.logger.debug(f"CommandGetter data type check result: {data_type_check}")
        if data_type_check:
            self._handle_failed_devices(device_data=result)
        else:
            self.job.logger.error(
                "Data returned from CommandGetter is not the correct type. "
                "No devices will be onboarded, check the CommandGetter job logs."
            )
            raise ValidationError("Unexpected data returned from CommandGetter.")

    def _add_ip_address_to_failed_list(self, ip_address):
        """If an a model fails to load, add the ip address to the failed list for logging."""
        if ip_address not in self.failed_ip_addresses:
            self.failed_ip_addresses.append(ip_address)

    def load_manufacturers(self):
        """Load manufacturers into the DiffSync store."""
        for ip_address in self.device_data:
            if self.job.debug:
                self.job.logger.debug(f"loading manufacturer data for {ip_address}")
            onboarding_manufacturer = None
            try:
                existing_platform = self._get_platform(ip_address)
                manufacturer_name = (
                    existing_platform.manufacturer.name
                    if existing_platform and existing_platform.manufacturer
                    else self.device_data[ip_address]["manufacturer"]
                )
                onboarding_manufacturer = self.manufacturer(adapter=self, name=manufacturer_name)
            except KeyError as err:
                self.job.logger.error(
                    f"{ip_address}: Unable to load Manufacturer due to a missing key in returned data, {err.args}"
                )
            if onboarding_manufacturer:
                try:
                    self.add(onboarding_manufacturer)
                except diffsync.ObjectAlreadyExists:
                    pass

    def load_platforms(self):
        """Load platforms into the DiffSync store."""
        for ip_address in self.device_data:
            if self.job.debug:
                self.job.logger.debug(f"loading platform data for {ip_address}")
            onboarding_platform = None
            try:
                form_platform = self.job.ip_address_inventory[ip_address].get("platform")
                existing_platform = self._get_platform(ip_address)
                if form_platform:
                    name = form_platform.name
                    manufacturer_name = (
                        form_platform.manufacturer.name
                        if form_platform.manufacturer
                        else self.device_data[ip_address]["manufacturer"]
                    )
                    network_driver = form_platform.network_driver or self.device_data[ip_address]["network_driver"]
                elif existing_platform:
                    # Load the matched Platform with its stored values so the sync never updates it.
                    name = existing_platform.name
                    manufacturer_name = existing_platform.manufacturer.name if existing_platform.manufacturer else None
                    network_driver = existing_platform.network_driver
                else:
                    name = self.device_data[ip_address]["platform"]
                    manufacturer_name = self.device_data[ip_address]["manufacturer"]
                    network_driver = self.device_data[ip_address]["network_driver"]
                onboarding_platform = self.platform(
                    adapter=self,
                    name=name,
                    manufacturer__name=manufacturer_name,
                    network_driver=network_driver,
                )
            except KeyError as err:
                self.job.logger.error(
                    f"{ip_address}: Unable to load Platform due to a missing key in returned data, {err.args}"
                )
            if onboarding_platform:
                try:
                    self.add(onboarding_platform)
                except diffsync.ObjectAlreadyExists:
                    pass

    def load_device_types(self):
        """Load device types into the DiffSync store."""
        for ip_address in self.device_data:
            if self.job.debug:
                self.job.logger.debug(f"loading device_type data for {ip_address}")
            onboarding_device_types = []
            try:
                existing_platform = self._get_platform(ip_address)
                manufacturer_name = (
                    existing_platform.manufacturer.name
                    if existing_platform and existing_platform.manufacturer
                    else self.device_data[ip_address]["manufacturer"]
                )
                onboarding_device_types = [
                    self.device_type(
                        adapter=self,
                        model=model,
                        part_number=model,
                        manufacturer__name=manufacturer_name,
                    )
                    for model in self._get_device_type_models(ip_address)
                ]
            except KeyError as err:
                self.job.logger.error(
                    f"{ip_address}: Unable to load DeviceType due to a missing key in returned data, {err.args}"
                )
            for onboarding_device_type in onboarding_device_types:
                try:
                    self.add(onboarding_device_type)
                except diffsync.ObjectAlreadyExists:
                    pass

    def _get_device_type_models(self, ip_address):
        """Return the device type models reported by a virtual chassis.

        Each member of a switch stack is onboarded with the model from its `modules` entry, which can differ
        from the model reported for the stack as a whole, so those models are included as well.
        """
        models = [self.device_data[ip_address]["device_type"]]
        virtual_chassis_data = self.device_data[ip_address].get("virtual_chassis", [])
        modules_data = self.device_data[ip_address].get("modules", [])
        if (
            isinstance(virtual_chassis_data, list)
            and len(virtual_chassis_data) > 1
            and isinstance(modules_data, list)
            and len(modules_data) > 1
        ):
            models.extend(
                module["model"] for module in modules_data if isinstance(module, dict) and module.get("model")
            )
        return models

    def _fields_missing_data(self, device_data, ip_address, platform):
        """Verify that all of the fields returned from a device actually contain data."""
        fields_missing_data = []
        required_fields_from_device = [
            "device_type",
            "hostname",
            "mgmt_interface",
            "mask_length",
            "serial",
        ]
        if platform:  # platform is only returned with device data if not provided on the job form/csv
            required_fields_from_device.append("platform")
        for field in required_fields_from_device:
            data = device_data[ip_address]
            if not data.get(field):
                fields_missing_data.append(field)
        return fields_missing_data

    def load_devices(self):
        """Load devices into the DiffSync store."""
        for ip_address in self.device_data:  # pylint: disable=too-many-nested-blocks
            if self.job.debug:
                self.job.logger.debug(f"loading device data for {ip_address}")
            platform = None  # If an exception is caught below, the platform must still be set.
            onboarding_device = None
            onboarding_members = []
            onboarding_vc = None
            try:
                job_form_attrs = self.job.ip_address_inventory[ip_address]
                location = job_form_attrs["location"]
                platform = job_form_attrs["platform"]
                primary_ip4__status = job_form_attrs["ip_address_status"]
                device_role = job_form_attrs["device_role"]
                device_status = job_form_attrs["device_status"]
                device_tenant = job_form_attrs["device_tenant"]
                secrets_group = job_form_attrs["secrets_group"]
                hostname = self.device_data[ip_address]["hostname"]
                existing_platform = self._get_platform(ip_address)
                platform_name = (
                    existing_platform.name if existing_platform else self.device_data[ip_address]["platform"]
                )
                virtual_chassis_data = self.device_data[ip_address].get("virtual_chassis", [])
                modules_data = self.device_data[ip_address].get("modules", [])
                if isinstance(virtual_chassis_data, list) and len(virtual_chassis_data) > 1:
                    # Virtual Chassis detected. Validate the returned data before indexing into it.
                    if not isinstance(modules_data, list):
                        self.job.logger.error(
                            f"{ip_address}: Virtual chassis detected but 'modules' data is missing or invalid. "
                            "This device will not be synced."
                        )
                        self._add_ip_address_to_failed_list(ip_address=ip_address)
                        continue

                    # Use modules count as the true member count (physically present hardware).
                    # VC data may include provisioned-but-absent slots (e.g. Cisco 2960X stacks).
                    if len(modules_data) < len(virtual_chassis_data):
                        self.job.logger.info(
                            f"{ip_address}: Virtual chassis data contains {len(virtual_chassis_data)} members but "
                            f"only {len(modules_data)} module entries were returned. "
                            "Only physically present members will be onboarded."
                        )

                    # If only 1 module is present, treat as standalone despite multiple VC entries.
                    if len(modules_data) <= 1:
                        onboarding_device = self.device(
                            adapter=self,
                            device_type__model=self.device_data[ip_address]["device_type"],
                            location__name=location.name,
                            name=hostname,
                            platform__name=platform_name,
                            primary_ip4__host=ip_address,
                            primary_ip4__status__name=primary_ip4__status.name,
                            role__name=device_role.name,
                            status__name=device_status.name,
                            tenant__name=device_tenant.name if device_tenant else None,
                            secrets_group__name=secrets_group.name if secrets_group else None,
                            interfaces=[self.device_data[ip_address]["mgmt_interface"]],
                            mask_length=int(self.device_data[ip_address]["mask_length"]),
                            serial=self.device_data[ip_address]["serial"],
                        )
                    else:
                        onboarding_vc = self.virtual_chassis(
                            name=hostname,
                            master__name=hostname,
                        )

                        vc_build_failed = False
                        master_serial = self.device_data[ip_address]["serial"]

                        # Only iterate over modules (physically present members).
                        for index, module_data in enumerate(modules_data):
                            if not isinstance(module_data, dict):
                                self.job.logger.error(
                                    f"{ip_address}: Missing or invalid module data for member index {index}. "
                                    "This device will not be synced."
                                )
                                self._add_ip_address_to_failed_list(ip_address=ip_address)
                                vc_build_failed = True
                                break

                            # Match module to its VC entry by index position.
                            if index >= len(virtual_chassis_data):
                                vc_member = None
                            else:
                                vc_member = virtual_chassis_data[index]
                            if vc_member is None:
                                self.job.logger.error(
                                    f"{ip_address}: No virtual chassis entry for module index {index}. "
                                    "This device will not be synced."
                                )
                                self._add_ip_address_to_failed_list(ip_address=ip_address)
                                vc_build_failed = True
                                break

                            try:
                                member_model = module_data["model"]
                                member_serial = module_data["serial"]
                                member_position = int(vc_member["switch"])
                                member_priority = int(vc_member["priority"])
                            except (KeyError, TypeError, ValueError) as err:
                                self.job.logger.error(
                                    f"{ip_address}: Invalid virtual chassis member data at index {index}, {err}"
                                )
                                self._add_ip_address_to_failed_list(ip_address=ip_address)
                                vc_build_failed = True
                                break

                            is_master = member_serial == master_serial

                            if is_master:
                                onboarding_device = self.device(
                                    adapter=self,
                                    device_type__model=member_model,
                                    location__name=location.name,
                                    name=hostname,
                                    platform__name=platform_name,
                                    primary_ip4__host=ip_address,
                                    primary_ip4__status__name=primary_ip4__status.name,
                                    role__name=device_role.name,
                                    status__name=device_status.name,
                                    tenant__name=device_tenant.name if device_tenant else None,
                                    secrets_group__name=secrets_group.name if secrets_group else None,
                                    interfaces=[self.device_data[ip_address]["mgmt_interface"]],
                                    mask_length=int(self.device_data[ip_address]["mask_length"]),
                                    serial=member_serial,
                                    virtual_chassis__name=hostname,
                                    vc_position=member_position,
                                    vc_priority=member_priority,
                                )
                            else:
                                onboarding_members.append(
                                    self.device(
                                        adapter=self,
                                        device_type__model=member_model,
                                        location__name=location.name,
                                        name=f"{hostname}:{member_position}",
                                        platform__name=platform_name,
                                        primary_ip4__host=ip_address,
                                        role__name=device_role.name,
                                        status__name=device_status.name,
                                        tenant__name=device_tenant.name if device_tenant else None,
                                        serial=member_serial,
                                        virtual_chassis__name=hostname,
                                        vc_position=member_position,
                                        vc_priority=member_priority,
                                    )
                                )

                        if vc_build_failed:
                            continue

                else:
                    # Standalone device
                    onboarding_device = self.device(
                        adapter=self,
                        device_type__model=self.device_data[ip_address]["device_type"],
                        device_type__manufacturer__name=(
                            existing_platform.manufacturer.name
                            if existing_platform and existing_platform.manufacturer
                            else self.device_data[ip_address]["manufacturer"]
                        ),
                        location__name=location.name,
                        name=hostname,
                        platform__name=platform_name,
                        primary_ip4__host=ip_address,
                        primary_ip4__status__name=primary_ip4__status.name,
                        role__name=device_role.name,
                        status__name=device_status.name,
                        tenant__name=device_tenant.name if device_tenant else None,
                        secrets_group__name=secrets_group.name if secrets_group else None,
                        interfaces=[self.device_data[ip_address]["mgmt_interface"]],
                        mask_length=int(self.device_data[ip_address]["mask_length"]),
                        serial=self.device_data[ip_address]["serial"],
                    )

            except KeyError as err:
                self.job.logger.error(
                    f"{ip_address}: Unable to load Device due to a missing key in returned data, {err.args}, {err}"
                )
                self._add_ip_address_to_failed_list(ip_address=ip_address)
                continue

            except ValueError as err:
                self.job.logger.error(
                    f"{ip_address}: Unable to load Device due to invalid data type in returned data, {err}"
                )
                self._add_ip_address_to_failed_list(ip_address=ip_address)
                continue

            except IndexError as err:
                self.job.logger.error(
                    f"{ip_address}: Unable to load Device due to mismatched virtual chassis/modules data, {err}"
                )
                self._add_ip_address_to_failed_list(ip_address=ip_address)
                continue

            fields_missing_data = self._fields_missing_data(
                device_data=self.device_data, ip_address=ip_address, platform=platform
            )
            if fields_missing_data:
                onboarding_device = None
                self.job.logger.error(
                    f"Unable to onboard {ip_address}, returned data missing for {fields_missing_data}"
                )
                self._add_ip_address_to_failed_list(ip_address=ip_address)
                continue

            if onboarding_device:
                try:
                    self.add(onboarding_device)
                    if self.job.debug:
                        self.job.logger.debug(f"Device: {self.device_data[ip_address]['hostname']} loaded.")
                except diffsync.ObjectAlreadyExists:
                    self.job.logger.error(
                        f"Device: {self.device_data[ip_address]['hostname']} has already been loaded! "
                        f"Duplicate devices will not be synced. "
                        f"[Serial Number: {onboarding_device.serial}, IP Address: {ip_address}]"
                    )

                successful_vc_context = onboarding_vc is not None

                if len(onboarding_members) > 0:
                    for member in onboarding_members:
                        try:
                            self.add(member)
                            if self.job.debug:
                                self.job.logger.debug(f"Device: {member.name} loaded.")
                        except diffsync.ObjectAlreadyExists:
                            self.job.logger.error(
                                f"Device: {member.name} has already been loaded! "
                                f"Duplicate devices will not be synced. "
                                f"[Serial Number: {member.serial}]"
                            )

                if successful_vc_context:
                    try:
                        self.add(onboarding_vc)
                        if self.job.debug:
                            self.job.logger.debug(f"Virtual Chassis: {onboarding_vc.name} loaded.")
                    except diffsync.ObjectAlreadyExists:
                        pass
            else:
                self._add_ip_address_to_failed_list(ip_address=ip_address)
                if self.job.debug:
                    self.job.logger.debug(f"{ip_address} was added to the failed ip_address list")

    def load(self):
        """Load network data."""
        self.execute_command_getter()
        self._load_platform_lookups()
        self.load_manufacturers()
        self.load_platforms()
        self.load_device_types()
        self.load_devices()

        if self.failed_ip_addresses:
            self.job.logger.warning(f"Failed IP Addresses: {self.failed_ip_addresses}")
