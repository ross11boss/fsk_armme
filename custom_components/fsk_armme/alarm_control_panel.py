"""Alarm control panel platform for ArmME."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
import logging
from typing import Any

from pyfskelec.exceptions import ArmMEAuthError, ArmMERequestError
from pyfskelec.models import PartitionStatus
import requests

from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntity,
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
    CodeFormat,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import ArmmeConfigEntry
from .api import ArmmeApi, ArmmeOperationError
from .coordinator import ArmmeDataUpdateCoordinator
from .entity import ArmmeEntity

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ArmmeConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up ArmME alarm control panel entities from a config entry."""
    runtime_data = entry.runtime_data
    coordinator: ArmmeDataUpdateCoordinator = runtime_data.coordinator
    api: ArmmeApi = runtime_data.api

    partition_names = api.properties.names.partition_names or {}
    if coordinator.data and coordinator.data.partitions:
        partition_numbers = list(range(1, len(coordinator.data.partitions) + 1))
    else:
        partition_numbers = api.get_fallback_partition_numbers(
            default_partition=coordinator.partition
        )

    entities: list[ArmmeAlarmControlPanel] = []
    for number in partition_numbers:
        name = partition_names.get(str(number), f"Partition {number}")
        entities.append(
            ArmmeAlarmControlPanel(
                coordinator=coordinator,
                api=api,
                partition=number,
                friendly_name=name,
            )
        )

    async_add_entities(entities)


class ArmmeAlarmControlPanel(ArmmeEntity, AlarmControlPanelEntity):
    """Representation of an ArmME partition."""

    _attr_has_entity_name = True
    _attr_supported_features = (
        AlarmControlPanelEntityFeature.ARM_HOME
        | AlarmControlPanelEntityFeature.ARM_AWAY
    )
    _attr_code_format = CodeFormat.NUMBER
    _attr_code_arm_required = False

    def __init__(
        self,
        *,
        coordinator: ArmmeDataUpdateCoordinator,
        api: ArmmeApi,
        partition: int,
        friendly_name: str,
    ) -> None:
        """Initialise the alarm control panel entity."""
        super().__init__(
            coordinator,
            api,
            unique_id_suffix=f"partition-{partition}",
            name=friendly_name,
        )
        self._partition = partition
        self._api = api

    @property
    def alarm_state(self) -> AlarmControlPanelState | None:
        """Return the current alarm state."""
        status = self._partition_status()
        if status is None:
            return None
        if status.alarmed:
            return AlarmControlPanelState.TRIGGERED
        if status.away_armed:
            return AlarmControlPanelState.ARMED_AWAY
        if status.stay_armed1:
            return AlarmControlPanelState.ARMED_HOME
        return AlarmControlPanelState.DISARMED

    def _partition_status(self) -> PartitionStatus | None:
        """Return cached partition status."""
        data = self.coordinator.data
        if not data or not data.partitions:
            return None
        index = self._partition - 1
        if index < 0 or index >= len(data.partitions):
            return None
        return data.partitions[index]

    def _resolve_code(self, code: str | None) -> str:
        """Return a valid panel code from user input or stored fallback."""
        if code:
            return code
        fallback = self._api.panel_code
        if fallback:
            return fallback
        raise HomeAssistantError("A panel code is required for this operation.")

    async def async_alarm_arm_home(self, code: str | None = None) -> None:
        """Arm stay/home."""
        await self._async_execute(
            self._api.async_arm_stay,
            partition=self._partition,
            panel_code=self._resolve_code(code),
        )

    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        """Arm away."""
        await self._async_execute(
            self._api.async_arm_away,
            partition=self._partition,
            panel_code=self._resolve_code(code),
        )

    async def async_alarm_disarm(self, code: str | None = None) -> None:
        """Disarm the partition."""
        await self._async_execute(
            self._api.async_disarm,
            partition=self._partition,
            panel_code=self._resolve_code(code),
        )

    async def _async_execute(
        self,
        command: Callable[..., Awaitable[Any]],
        **kwargs: Any,
    ) -> None:
        """Execute an ArmME command and refresh the coordinator."""
        try:
            state = await command(
                refresh_partition=self.coordinator.partition,
                **kwargs,
            )
        except ArmMEAuthError as err:
            self.coordinator.async_trigger_reauth()
            raise HomeAssistantError("Authentication failed with ArmME API") from err
        except ArmmeOperationError as err:
            raise HomeAssistantError(err.result.message or str(err)) from err
        except (ArmMERequestError, requests.RequestException) as err:
            raise HomeAssistantError(str(err)) from err

        if state is not None:
            self.coordinator.async_apply_state(state)
        else:
            await self.coordinator.async_request_refresh()
