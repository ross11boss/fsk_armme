"""Diagnostics support for the ArmME integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from . import ArmmeConfigEntry
from .const import CONF_DEVICE_SERIAL, CONF_PANEL_CODE

TO_REDACT = {
    CONF_USERNAME,
    CONF_PASSWORD,
    CONF_PANEL_CODE,
    CONF_DEVICE_SERIAL,
    "serial_no",
    "session_id",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: ArmmeConfigEntry,
) -> dict[str, Any]:
    """Return redacted diagnostics for a config entry."""
    runtime_data = entry.runtime_data
    api = runtime_data.api
    coordinator = runtime_data.coordinator
    state = coordinator.data

    device = getattr(api, "_device", None)
    capability = api.capability

    device_info: dict[str, Any] | None = None
    if device is not None:
        device_info = {
            "device_id": device.device_id,
            "device_type_id": device.device_type_id,
            "device_type_name": getattr(device, "device_type_name", None),
            "name": device.name,
            "serial_no": device.serial_no,
            "version_com": getattr(device, "version_com", None),
        }

    capability_info: dict[str, Any] | None = None
    if capability is not None:
        capability_info = {
            "partitions": capability.partitions,
            "zones": capability.zones,
            "com_status": capability.com_status,
        }

    state_summary: dict[str, Any] | None = None
    if state is not None:
        com = state.com_status
        state_summary = {
            "partition_count": len(state.partitions),
            "zone_count": len(state.zones),
            "zones_by_partition_counts": {
                str(part): len(zones)
                for part, zones in state.zones_by_partition.items()
            },
            "signal_sim1": state.signal_sim1,
            "signal_sim2": state.signal_sim2,
            "session_id": state.session_id,
            "com_status": (
                {
                    "ac_fail": com.ac_fail,
                    "system_voltage": com.system_voltage,
                    "version_number": com.version_number,
                    "inputs_count": len(com.inputs or []),
                    "outputs_count": len(com.outputs or []),
                }
                if com is not None
                else None
            ),
        }

    payload: dict[str, Any] = {
        "entry": {
            "title": entry.title,
            "data": dict(entry.data),
            "options": dict(entry.options),
        },
        "device": device_info,
        "capability": capability_info,
        "coordinator": {
            "partition": coordinator.partition,
            "consecutive_failures": coordinator.consecutive_failures,
            "outage_backoff_active": coordinator.outage_backoff_active,
            "update_interval_seconds": (
                coordinator.update_interval.total_seconds()
                if coordinator.update_interval is not None
                else None
            ),
            "last_update_success": coordinator.last_update_success,
            "last_successful_update": (
                coordinator.last_successful_update.isoformat()
                if coordinator.last_successful_update is not None
                else None
            ),
            "com_status_failures": api.com_status_failures,
        },
        "state": state_summary,
    }

    return async_redact_data(payload, TO_REDACT)
