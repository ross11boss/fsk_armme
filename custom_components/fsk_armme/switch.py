"""Zone bypass switches for ArmME."""

from __future__ import annotations

from typing import Any, cast

from pyfskelec.exceptions import ArmMEAuthError, ArmMERequestError
import requests

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import ArmmeConfigEntry
from .api import ArmmeApi, ArmmeOperationError, ArmmeSystemState
from .coordinator import ArmmeDataUpdateCoordinator
from .entity import ArmmeEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ArmmeConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up ArmME zone bypass switches for a config entry."""
    runtime_data = entry.runtime_data
    coordinator: ArmmeDataUpdateCoordinator = runtime_data.coordinator
    api: ArmmeApi = runtime_data.api

    zone_states = list(coordinator.data.zones) if coordinator.data else []
    if not zone_states:
        zone_states = api.get_fallback_zones()

    entities: list[ArmmeZoneBypassSwitch] = [
        ArmmeZoneBypassSwitch(
            coordinator=coordinator,
            api=api,
            zone_number=zone.number,
            friendly_name=zone.name,
        )
        for zone in zone_states
    ]
    async_add_entities(entities)


class ArmmeZoneBypassSwitch(ArmmeEntity, SwitchEntity):
    """Switch allowing ArmME zones to be bypassed or restored."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        *,
        coordinator: ArmmeDataUpdateCoordinator,
        api: ArmmeApi,
        zone_number: int,
        friendly_name: str,
    ) -> None:
        """Initialise the zone bypass switch."""
        super().__init__(
            coordinator,
            api,
            unique_id_suffix=f"zone-{zone_number}-bypass",
            name=f"{friendly_name} bypass",
        )
        self._zone_number = zone_number
        self._attr_translation_key = "zone_bypass"
        self._pending_count: int = 0
        self._pending_target: bool | None = None

    @property
    def is_on(self) -> bool | None:
        """Return True if the zone is currently bypassed."""
        state = self._zone_state
        if state is None:
            return None
        return state[2]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return pending bypass state for UI feedback."""
        pending = self._pending_count > 0
        return {
            "pending": pending,
            "pending_action": (
                "bypassing"
                if pending and self._pending_target is True
                else "unbypassing"
                if pending and self._pending_target is False
                else None
            ),
        }

    @property
    def _zone_state(self) -> tuple[str, bool, bool] | None:
        """Return the latest zone info as (name, active, bypassed)."""
        data = cast("ArmmeSystemState | None", getattr(self.coordinator, "data", None))
        if data is None:
            return None
        for zone in data.zones:
            if zone.number == self._zone_number:
                return (zone.name, zone.is_active, zone.bypassed)
        return None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Bypass the zone."""
        await self._async_set_bypass(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Remove bypass from the zone."""
        await self._async_set_bypass(False)

    async def _async_set_bypass(self, bypass: bool) -> None:
        """Execute a zone bypass state change with a fresh device session."""
        self._pending_count += 1
        self._pending_target = bypass
        self.async_write_ha_state()
        try:
            try:
                state = await self.api.async_set_zone_bypass(
                    zone=self._zone_number,
                    partition=self.coordinator.partition,
                    bypass=bypass,
                    panel_code=self.api.panel_code,
                    refresh_partition=self.coordinator.partition,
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
        finally:
            self._pending_count = max(0, self._pending_count - 1)
            if self._pending_count == 0:
                self._pending_target = None
            self.async_write_ha_state()
