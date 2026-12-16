"""CommandGetter."""

import json
import os
import pprint
import traceback
from functools import lru_cache
from typing import Dict, Tuple, Union

from django.conf import settings
from nautobot.dcim.utils import get_all_network_driver_mappings
from nautobot.extras.choices import SecretsGroupAccessTypeChoices, SecretsGroupSecretTypeChoices
from nautobot.extras.models import SecretsGroup, SecretsGroupAssociation
from nautobot_plugin_nornir.constants import NORNIR_SETTINGS
from nautobot_plugin_nornir.plugins.inventory.nautobot_orm import NautobotORMInventory
from netutils.ping import tcp_ping
from nornir import InitNornir
from nornir.core.exceptions import NornirSubTaskError
from nornir.core.plugins.inventory import InventoryPluginRegister
from nornir.core.task import Result, Task
from nornir_netmiko.tasks import netmiko_send_command
from ntc_templates.parse import parse_output
from ttp import ttp

from nautobot_device_onboarding.constants import SUPPORTED_COMMAND_PARSERS
from nautobot_device_onboarding.nornir_plays.empty_inventory import EmptyInventory
from nautobot_device_onboarding.nornir_plays.inventory_creator import _set_inventory
from nautobot_device_onboarding.nornir_plays.logger import NornirLogger
from nautobot_device_onboarding.nornir_plays.processor import CommandGetterProcessor
from nautobot_device_onboarding.nornir_plays.transform import (
    add_platform_parsing_info,
    get_git_repo_parser_path,
    load_files_with_precedence,
)
from nautobot_device_onboarding.utils.helper import (
    check_for_required_file,
    close_threaded_db_connections,
    format_log_message,
)

PARSER_DIR = os.path.abspath(os.path.join(os.path.dirname(os.path.dirname(__file__)), "parsers"))

InventoryPluginRegister.register("nautobot-inventory", NautobotORMInventory)
InventoryPluginRegister.register("empty-inventory", EmptyInventory)


def deduplicate_command_list(data):
    """Deduplicates a list of dictionaries based on 'command' and 'parser' keys.

    Args:
        data: A list of dictionaries.

    Returns:
        A new list containing only unique elements based on 'command' and 'parser'.
    """
    seen = set()
    unique_list = []
    for item in data:
        # Create a tuple containing only 'command' and 'parser' for comparison
        key = (item["command"], item["parser"])
        if key not in seen:
            seen.add(key)
            unique_list.append(item)
    return unique_list


def _get_commands_to_run(yaml_parsed_info, sync_vlans, sync_vrfs, sync_cables, sync_software_version):
    """Using merged command mapper info and look up all commands that need to be run."""
    all_commands = []
    for key, value in yaml_parsed_info.items():
        if key == "pre_processor":
            for pre_processor, v in value.items():
                if not sync_vlans and pre_processor == "vlan_map":
                    continue
                current_root_key = v.get("commands")
                if isinstance(current_root_key, list):
                    # Means their is any "nested" structures. e.g multiple commands
                    for command in v["commands"]:
                        all_commands.append(command)
                else:
                    if isinstance(current_root_key, dict):
                        all_commands.append(current_root_key)
        else:
            # Deduplicate commands + parser key
            current_root_key = value.get("commands")
            if isinstance(current_root_key, list):
                # Means there is a "nested" structures. e.g. multiple commands
                for command in value["commands"]:
                    # If syncing vlans isn't in scope don't run the unneeded commands.
                    if not sync_vlans and key in ["interfaces__tagged_vlans", "interfaces__untagged_vlan"]:
                        continue
                    # If syncing vrfs isn't in scope remove the unneeded commands.
                    if not sync_vrfs and key == "interfaces__vrf":
                        continue
                    # If syncing cables isn't in scope remove the unneeded commands.
                    if not sync_cables and key == "cables":
                        continue
                    # If syncing software_versions isn't in scope remove the unneeded commands.
                    if not sync_software_version and key == "software_version":
                        continue
                    all_commands.append(command)
            else:
                if isinstance(current_root_key, dict):
                    # Means there isn't a "nested" structures. e.g. 1 command
                    # If syncing vlans isn't in scope don't run the unneeded commands.
                    if not sync_vlans and key in ["interfaces__tagged_vlans", "interfaces__untagged_vlan"]:
                        continue
                    # If syncing vrfs isn't in scope remove the unneeded commands.
                    if not sync_vrfs and key == "interfaces__vrf":
                        continue
                    # If syncing cables isn't in scope remove the unneeded commands.
                    if not sync_cables and key == "cables":
                        continue
                    # If syncing software_versions isn't in scope remove the unneeded commands.
                    if not sync_software_version and key == "software_version":
                        continue
                    all_commands.append(current_root_key)
    return deduplicate_command_list(all_commands)


def _get_nautobot_platform_name(task: Task) -> str | None:
    """Return the Nautobot Platform name associated with a task host."""
    platform_name = task.host.data.get("nautobot_platform_name")
    if platform_name is not None:
        return platform_name
    return getattr(getattr(task.host.data.get("obj"), "platform", None), "name", None)


def _platform_requires_enable_mode(platform_name: str | None) -> bool:
    """Return whether Netmiko enable mode is configured for a Nautobot Platform name."""
    enabled_platforms = settings.PLUGINS_CONFIG["nautobot_device_onboarding"].get("netmiko_enable_mode_platforms") or []
    if isinstance(enabled_platforms, str):
        enabled_platforms = [enabled_platforms]
    return platform_name is not None and platform_name in enabled_platforms


def _get_early_subtask_failure_result(task: Task, subtask_exc: Exception, enable_mode: bool) -> Result | None:
    """Return a failed Result for terminal Netmiko subtask exceptions, or None to continue."""
    exc_name = type(subtask_exc).__name__
    if exc_name == "NetmikoAuthenticationException":
        return Result(host=task.host, result=f"{task.host.name} failed authentication.", failed=True)
    if exc_name == "NetmikoTimeoutException":
        return Result(host=task.host, result=f"{task.host.name} SSH Timeout Occured.", failed=True)
    if (
        enable_mode
        and isinstance(subtask_exc, ValueError)
        and "failed to enter enable mode" in str(subtask_exc).lower()
    ):
        return Result(
            host=task.host,
            result=f"{task.host.name} failed to enter enable mode. Verify the enable secret.",
            failed=True,
        )
    return None


@close_threaded_db_connections
def netmiko_send_commands(task: Task, command_getter_yaml_data: Dict, command_getter_job: str, logger, nautobot_job):
    """Run commands specified in PLATFORM_COMMAND_MAP."""
    if not task.host.platform:
        return Result(host=task.host, result=f"{task.host.name} has no platform set.", failed=True)
    if task.host.platform not in get_all_network_driver_mappings().keys() or not "cisco_wlc_ssh":
        return Result(host=task.host, result=f"{task.host.name} has a unsupported platform set.", failed=True)
    platform_name = _get_nautobot_platform_name(task)
    enable_mode = _platform_requires_enable_mode(platform_name)
    if enable_mode:
        logger.info(f"{task.host.name}: Nautobot Platform '{platform_name}' enable mode: enabled")
    elif platform_name is not None:
        logger.debug(f"{task.host.name}: Nautobot Platform '{platform_name}' enable mode: disabled")
    else:
        logger.debug(f"{task.host.name}: Nautobot Platform unavailable; enable mode: disabled")
    if not command_getter_yaml_data[task.host.platform].get(command_getter_job):
        return Result(
            host=task.host, result=f"{task.host.name} has missing definitions in command_mapper YAML file.", failed=True
        )
    if nautobot_job.connectivity_test:
        if not tcp_ping(task.host.hostname, task.host.port if task.host.port else 22):
            return Result(
                host=task.host, result=f"{task.host.name} failed connectivity check via tcp_ping.", failed=True
            )
    task.host.data["platform_parsing_info"] = command_getter_yaml_data[task.host.platform]
    commands = _get_commands_to_run(
        command_getter_yaml_data[task.host.platform][command_getter_job],
        getattr(nautobot_job, "sync_vlans", False),
        getattr(nautobot_job, "sync_vrfs", False),
        getattr(nautobot_job, "sync_cables", False),
        getattr(nautobot_job, "sync_software_version", False),
    )
    if (
        getattr(nautobot_job, "sync_cables", False)
        and "cables" not in command_getter_yaml_data[task.host.platform][command_getter_job].keys()
    ):
        logger.error(
            f"{task.host.platform} has missing definitions for cables in command_mapper YAML file. Cables will not be loaded."
        )

    logger.debug(f"Commands to run: {[cmd['command'] for cmd in commands]}")
    # All commands in this for loop are running within 1 device connection.
    for result_idx, command in enumerate(commands):
        send_command_kwargs = {}
        try:
            current_result = task.run(
                task=netmiko_send_command,
                name=command["command"],
                command_string=command["command"],
                read_timeout=60,
                enable=enable_mode,
                **send_command_kwargs,
            )
            if nautobot_job.debug:
                log_message = format_log_message(pprint.pformat(current_result.result))
                logger.debug(f"Result of '{command['command']}' command:<br><br>{log_message}")
            if command.get("parser") in SUPPORTED_COMMAND_PARSERS:
                if isinstance(current_result.result, str):
                    if "Invalid input detected at" in current_result.result:
                        if nautobot_job.fail_job_on_task_failure:
                            task.results[result_idx].result = []
                            task.results[result_idx].failed = True
                        task.results[result_idx].result = []
                        task.results[result_idx].failed = False
                    else:
                        if command["parser"] == "textfsm":
                            try:
                                # Look for custom textfsm templates in the git repo
                                git_template_dir = get_git_repo_parser_path(parser_type="textfsm")
                                if git_template_dir:
                                    if not check_for_required_file(git_template_dir, "index"):
                                        logger.debug(
                                            f"Unable to find required index file in {git_template_dir} for textfsm parsing. Falling back to default templates."
                                        )
                                        git_template_dir = None
                                # Parsing textfsm ourselves instead of using netmikos use_<parser> function to be able to handle exceptions
                                # ourselves. Default for netmiko is if it can't parse to return raw text which is tougher to handle.
                                parsed_output = parse_output(
                                    platform=get_all_network_driver_mappings()[task.host.platform]["ntc_templates"],
                                    template_dir=git_template_dir if git_template_dir else None,
                                    command=command["command"],
                                    data=current_result.result,
                                    try_fallback=bool(git_template_dir),
                                )
                                if nautobot_job.debug:
                                    log_message = format_log_message(pprint.pformat(parsed_output))
                                    logger.debug(
                                        f"Parsed output of '{command['command']}' command:<br><br>{log_message}"
                                    )
                                task.results[result_idx].result = parsed_output
                                task.results[result_idx].failed = False
                            except Exception:  # https://github.com/networktocode/ntc-templates/issues/369
                                if nautobot_job.fail_job_on_task_failure:
                                    task.results[result_idx].result = []
                                    task.results[result_idx].failed = True
                                    raise
                                try:
                                    if nautobot_job.debug:
                                        traceback_str = traceback.format_exc().replace("\n", "<br>")
                                        logger.warning(
                                            f"Parsing failed for '{command['command']}' command:<br><br>{traceback_str}"
                                        )
                                except:  # noqa: E722, S110
                                    pass
                                task.results[result_idx].result = []
                                task.results[result_idx].failed = False
                        if command["parser"] == "ttp":
                            try:
                                # Parsing ttp ourselves instead of using netmikos use_<parser> function to be able to handle exceptions
                                # ourselves.
                                ttp_template_files = load_files_with_precedence(
                                    filesystem_dir=f"{PARSER_DIR}/ttp", parser_type="ttp"
                                )
                                template_name = f"{task.host.platform}_{command['command'].replace(' ', '_')}.ttp"
                                parser = ttp(
                                    data=current_result.result,
                                    template=ttp_template_files[template_name],
                                )
                                parser.parse()
                                parsed_result = parser.result(format="json")[0]
                                # task.results[result_idx].result = json.loads(json.dumps(parsed_result))
                                task.results[result_idx].result = json.loads(parsed_result)
                                task.results[result_idx].failed = False
                            except Exception:
                                if nautobot_job.fail_job_on_task_failure:
                                    task.results[result_idx].result = []
                                    task.results[result_idx].failed = True
                                    raise
                                task.results[result_idx].result = []
                                task.results[result_idx].failed = False
            else:
                if command["parser"] == "raw":
                    raw = {"raw": current_result.result}
                    task.results[result_idx].result = json.loads(json.dumps(raw))
                    task.results[result_idx].failed = False
                if command["parser"] == "none":
                    try:
                        jsonified = json.loads(current_result.result)
                        task.results[result_idx].result = jsonified
                        task.results[result_idx].failed = False
                    except Exception:
                        if nautobot_job.fail_job_on_task_failure:
                            task.results[result_idx].result = []
                            task.results[result_idx].failed = True
                            raise
                        task.result.failed = False
        except NornirSubTaskError:
            if nautobot_job.fail_job_on_task_failure:
                task.results[result_idx].result = []
                task.results[result_idx].failed = True
                raise
            # These exceptions indicate that the device is unreachable or the credentials are incorrect.
            # We should fail the task early to avoid trying all commands on a device that is unreachable.
            early_failure = _get_early_subtask_failure_result(task, task.results[result_idx].exception, enable_mode)
            if early_failure is not None:
                return early_failure
            # We don't want to fail the entire subtask if SubTaskError is hit, set result to empty list and failed to False
            # Handle this type or result latter in the ETL process.
            task.results[result_idx].result = []
            task.results[result_idx].failed = False


@lru_cache(maxsize=None)
def _parse_credentials(
    secrets_group: Union[SecretsGroup, None], logger: NornirLogger = None
) -> Tuple[str | None, str | None, str | None]:
    """Parse creds from either secretsgroup or settings, returning (username, password, secret).

    Returns ``secret=None`` when no enable secret is defined in the Secrets Group.
    """
    username, password, secret = None, None, None
    if secrets_group:
        logger.info(f"Parsing credentials from Secrets Group: {secrets_group.name}")
        try:
            username = secrets_group.get_secret_value(
                access_type=SecretsGroupAccessTypeChoices.TYPE_GENERIC,
                secret_type=SecretsGroupSecretTypeChoices.TYPE_USERNAME,
            )
            password = secrets_group.get_secret_value(
                access_type=SecretsGroupAccessTypeChoices.TYPE_GENERIC,
                secret_type=SecretsGroupSecretTypeChoices.TYPE_PASSWORD,
            )
        except SecretsGroupAssociation.DoesNotExist:
            pass
        except Exception as e:  # pylint: disable=broad-exception-caught
            logger.warning(f"Error processing credentials from secrets group {secrets_group.name}: {e}")
        # Try to get the enable secret (TYPE_SECRET)
        try:
            secret = secrets_group.get_secret_value(
                access_type=SecretsGroupAccessTypeChoices.TYPE_GENERIC,
                secret_type=SecretsGroupSecretTypeChoices.TYPE_SECRET,
            )
        except SecretsGroupAssociation.DoesNotExist:
            pass
        except Exception as e:  # pylint: disable=broad-exception-caught
            logger.warning(f"Error processing enable secret from secrets group {secrets_group.name}: {e}")
    else:
        username = settings.NAPALM_USERNAME
        password = settings.NAPALM_PASSWORD

    missing_creds = []
    for cred_var in ["username", "password"]:
        if not locals().get(cred_var, None):
            missing_creds.append(cred_var)
    if missing_creds:
        logger.debug(f"Missing credentials for {missing_creds}")
    return (username, password, secret)


def sync_devices_command_getter(job, log_level):
    """Nornir play to run show commands for sync_devices ssot job."""
    logger = NornirLogger(job.job_result, log_level)

    # Initiate Nornir instance with empty inventory
    try:
        compiled_results = {}
        with InitNornir(
            runner=NORNIR_SETTINGS.get("runner"),
            logging={"enabled": False},
            inventory={
                "plugin": "empty-inventory",
                "options": {
                    "logger": logger,
                    "raise_on_repo_error": job.fail_job_on_task_failure,
                },
            },
        ) as nornir_obj:
            nr_with_processors = nornir_obj.with_processors([CommandGetterProcessor(logger, compiled_results, job)])
            for ip_address, values in job.ip_address_inventory.items():
                # parse secrets from secrets groups provided via csv
                secrets_group = values["secrets_group"]
                if secrets_group:
                    # The _parse_credentials function is cached. This prevents unnecessary repeat calls to secrets providers.
                    username, password, secret = _parse_credentials(secrets_group, logger=logger)
                    if not username or not password:
                        logger.error(f"Unable to onboard {values['original_ip_address']}, failed to parse credentials")
                    single_host_inventory_constructed, exc_info = _set_inventory(
                        host_ip=ip_address,
                        platform=values["platform"],
                        port=values["port"],
                        username=username,
                        password=password,
                        secret=secret,
                    )
                    if exc_info:
                        logger.error(
                            f"Unable to onboard {values['original_ip_address']}, failed with exception {exc_info}"
                        )
                        if job.fail_job_on_task_failure:
                            raise RuntimeError(
                                f"Unable to onboard {values['original_ip_address']}, failed with exception {exc_info}."
                            ) from exc_info
                        continue
                nr_with_processors.inventory.hosts.update(single_host_inventory_constructed)
            result = nr_with_processors.run(
                task=netmiko_send_commands,
                command_getter_yaml_data=nr_with_processors.inventory.defaults.data["platform_parsing_info"],
                command_getter_job="sync_devices",
                logger=logger,
                nautobot_job=job,
            )
            if job.fail_job_on_task_failure and result.failed:
                raise RuntimeError(f"netmiko_send_commads task failed with {result.failed_hosts.items()}.")
    except Exception as err:  # pylint: disable=broad-exception-caught
        if job.fail_job_on_task_failure:
            raise RuntimeError("Error During Sync Devices Command Getter.") from err
        try:
            if job.debug:
                traceback_str = format_log_message(traceback.format_exc())
                logger.warning(f"Error During Sync Devices Command Getter:<br><br>{err}<br>{traceback_str}")
            else:
                logger.warning(f"Error During Sync Devices Command Getter: {err}")
        except:  # noqa: E722, S110
            logger.warning(f"Error During Sync Devices Command Getter: {err}")
    return compiled_results


def sync_network_data_command_getter(job, log_level):
    """Nornir play to run show commands for sync_network_data ssot job."""
    logger = NornirLogger(job.job_result, log_level)

    try:
        compiled_results = {}
        qs = job.filtered_devices
        if not qs:
            return None
        with InitNornir(
            runner=NORNIR_SETTINGS.get("runner"),
            logging={"enabled": False},
            inventory={
                "plugin": "nautobot-inventory",
                "options": {
                    "credentials_class": NORNIR_SETTINGS.get("credentials"),
                    "queryset": qs,
                    "defaults": {
                        "platform_parsing_info": add_platform_parsing_info(
                            logger=logger, raise_on_repo_error=job.fail_job_on_task_failure
                        ),
                        "network_driver_mappings": list(get_all_network_driver_mappings().keys()),
                        "sync_vlans": job.sync_vlans,
                        "sync_vrfs": job.sync_vrfs,
                        "sync_cables": job.sync_cables,
                        "sync_software_version": job.sync_software_version,
                    },
                },
            },
        ) as nornir_obj:
            nr_with_processors = nornir_obj.with_processors([CommandGetterProcessor(logger, compiled_results, job)])
            result = nr_with_processors.run(
                task=netmiko_send_commands,
                command_getter_yaml_data=nr_with_processors.inventory.defaults.data["platform_parsing_info"],
                command_getter_job="sync_network_data",
                logger=logger,
                nautobot_job=job,
            )
            if job.fail_job_on_task_failure and result.failed:
                raise RuntimeError(f"netmiko_send_commads task failed with {result.failed_hosts.items()}.")
    except Exception as err:  # pylint: disable=broad-exception-caught
        if job.fail_job_on_task_failure:
            raise RuntimeError("Error During Sync Network Data Command Getter.") from err
        logger.info(f"Error During Sync Network Data Command Getter: {traceback.format_exc()}")
    return compiled_results
