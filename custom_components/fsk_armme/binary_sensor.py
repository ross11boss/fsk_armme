"""Binary sensors for the ArmME integration."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, cast

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import ArmmeConfigEntry
from .api import ArmmeApi, ArmmeSystemState
from .coordinator import ArmmeDataUpdateCoordinator
from .entity import ArmmeEntity


def _coerce_io_bool(raw: Any) -> bool | None:
    """Normalise a ComStatus input/output item into a boolean state."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    if isinstance(raw, str):
        val = raw.strip().lower()
        if val in ("1", "true", "on", "active", "high"):
            return True
        if val in ("0", "false", "off", "inactive", "low"):
            return False
        return None
    for attr in ("is_active", "active", "state", "value"):
        if hasattr(raw, attr):
            return _coerce_io_bool(getattr(raw, attr))
    return bool(raw)


@dataclass(frozen=True, kw_only=True)
class ArmmeBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Describe an ArmME binary sensor."""

    value_extractor: Callable[[ArmmeSystemState, int], bool | None]
    unique_id_suffix: Callable[[int], str]
    attributes_extractor: Callable[[ArmmeSystemState, int], dict[str, Any]] | None = None


ZONE_SENSOR_DESCRIPTION = ArmmeBinarySensorEntityDescription(
    key="zone",
    unique_id_suffix=lambda index: f"zone-{index}",
    value_extractor=lambda state, index: (
        state.zones[index - 1].is_active
        if 0 <= index - 1 < len(state.zones)
        else None
    ),
    attributes_extractor=lambda state, index: (
        {
            "zone_number": state.zones[index - 1].number,
            "bypassed": state.zones[index - 1].bypassed,
        }
        if 0 <= index - 1 < len(state.zones)
        else {}
    ),
)

PARTITION_AC_FAIL_DESCRIPTION = ArmmeBinarySensorEntityDescription(
    key="partition-ac-fail",
    translation_key="partition_ac_fail",
    device_class=BinarySensorDeviceClass.PROBLEM,
    entity_category=EntityCategory.DIAGNOSTIC,
    unique_id_suffix=lambda index: f"partition-{index}-ac-fail",
    value_extractor=lambda state, index: (
        state.partitions[index - 1].ac_fail
        if 0 <= index - 1 < len(state.partitions)
        else None
    ),
)

COM_INPUT_DESCRIPTION = ArmmeBinarySensorEntityDescription(
    key="com-input",
    entity_category=EntityCategory.DIAGNOSTIC,
    unique_id_suffix=lambda index: f"com-input-{index}",
    value_extractor=lambda state, index: (
        _coerce_io_bool(state.com_status.inputs[index - 1])
        if state.com_status
        and state.com_status.inputs
        and 0 <= index - 1 < len(state.com_status.inputs)
        else None
    ),
)

COM_OUTPUT_DESCRIPTION = ArmmeBinarySensorEntityDescription(
    key="com-output",
    entity_category=EntityCategory.DIAGNOSTIC,
    unique_id_suffix=lambda index: f"com-output-{index}",
    value_extractor=lambda state, index: (
        _coerce_io_bool(state.com_status.outputs[index - 1])
        if state.com_status
        and state.com_status.outputs
        and 0 <= index - 1 < len(state.com_status.outputs)
        else None
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ArmmeConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up ArmME binary sensors from a config entry."""
    runtime_data = entry.runtime_data
    coordinator: ArmmeDataUpdateCoordinator = runtime_data.coordinator
    api: ArmmeApi = runtime_data.api

    entities: list[BinarySensorEntity] = []
    entities.extend(_build_zone_sensors(coordinator, api))
    entities.extend(_build_partition_sensors(coordinator, api))
    entities.extend(_build_com_io_sensors(coordinator, api))

    async_add_entities(entities)


def _build_com_io_sensors(
    coordinator: ArmmeDataUpdateCoordinator,
    api: ArmmeApi,
) -> Iterable[BinarySensorEntity]:
    """Build diagnostic binary sensors for any ComStatus inputs and outputs."""
    data = coordinator.data
    if data is None or data.com_status is None:
        return []
    entities: list[BinarySensorEntity] = []
    for idx in range(1, len(data.com_status.inputs or []) + 1):
        entities.append(
            ArmmeBinarySensor(
                coordinator=coordinator,
                api=api,
                description=COM_INPUT_DESCRIPTION,
                index=idx,
                display_name=f"Communicator input {idx}",
            )
        )
    for idx in range(1, len(data.com_status.outputs or []) + 1):
        entities.append(
            ArmmeBinarySensor(
                coordinator=coordinator,
                api=api,
                description=COM_OUTPUT_DESCRIPTION,
                index=idx,
                display_name=f"Communicator output {idx}",
            )
        )
    return entities


def _build_zone_sensors(
    coordinator: ArmmeDataUpdateCoordinator,
    api: ArmmeApi,
) -> Iterable[BinarySensorEntity]:
    zone_states = list(coordinator.data.zones) if coordinator.data else []
    if not zone_states:
        zone_states = api.get_fallback_zones()
    return [
        ArmmeBinarySensor(
            coordinator=coordinator,
            api=api,
            description=ZONE_SENSOR_DESCRIPTION,
            index=zone.number,
            display_name=zone.name,
        )
        for zone in zone_states
    ]


def _build_partition_sensors(
    coordinator: ArmmeDataUpdateCoordinator,
    api: ArmmeApi,
) -> Iterable[BinarySensorEntity]:
    if coordinator.data and coordinator.data.partitions:
        partition_numbers = list(range(1, len(coordinator.data.partitions) + 1))
    else:
        partition_numbers = api.get_fallback_partition_numbers(
            default_partition=coordinator.partition
        )

    partition_names = api.properties.names.partition_names or {}
    return [
        ArmmeBinarySensor(
            coordinator=coordinator,
            api=api,
            description=PARTITION_AC_FAIL_DESCRIPTION,
            index=index,
            display_name=(
                f"{partition_names.get(str(index), f'Partition {index}')} AC failure"
            ),
        )
        for index in partition_numbers
    ]


class ArmmeBinarySensor(ArmmeEntity, BinarySensorEntity):
    """Generic ArmME binary sensor driven by entity descriptions."""

    _attr_has_entity_name = True

    def __init__(
        self,
        *,
        coordinator: ArmmeDataUpdateCoordinator,
        api: ArmmeApi,
        description: ArmmeBinarySensorEntityDescription,
        index: int,
        display_name: str | None,
    ) -> None:
        """Initialise the binary sensor."""
        super().__init__(
            coordinator,
            api,
            unique_id_suffix=description.unique_id_suffix(index),
            name=display_name,
            translation_key=description.translation_key,
        )
        self.entity_description: ArmmeBinarySensorEntityDescription = description
        self._index = index
        if display_name is None and description.translation_key is None:
            # Default placeholder when no translation or explicit name provided.
            self._attr_name = description.key
    @property
    def is_on(self) -> bool | None:
        """Return the binary sensor value."""
        data = cast("ArmmeSystemState | None", getattr(self.coordinator, "data", None))
        if data is None:
            return None
        return self.entity_description.value_extractor(data, self._index)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return extra state attributes such as zone bypass status."""
        extractor = self.entity_description.attributes_extractor
        if extractor is None:
            return None
        data = cast("ArmmeSystemState | None", getattr(self.coordinator, "data", None))
        if data is None:
            return None
        return extractor(data, self._index)
