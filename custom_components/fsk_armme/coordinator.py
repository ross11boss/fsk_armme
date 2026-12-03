"""Data update coordinator for the ArmME integration."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging

from pyfskelec.exceptions import ArmMEAuthError, ArmMERequestError
import requests

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    ArmmeApi,
    ArmmeCommandPendingError,
    ArmmeSystemState,
    is_auth_failure,
)
from .const import MAX_CONSECUTIVE_FAILURES, OUTAGE_UPDATE_INTERVAL

_LOGGER = logging.getLogger(__name__)


class ArmmeDataUpdateCoordinator(DataUpdateCoordinator[ArmmeSystemState]):
    """Coordinator polling the ArmME API for the latest system state."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        api: ArmmeApi,
        partition: int,
        update_interval: timedelta,
        config_entry: ConfigEntry | None = None,
    ) -> None:
        """Initialise the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name="ArmME",
            update_interval=update_interval,
        )
        self.api = api
        self.partition = int(partition)
        self.config_entry = config_entry
        self.last_session_id: str | None = None
        self.last_successful_update: datetime | None = None
        self._base_update_interval: timedelta = update_interval
        self._consecutive_failures: int = 0

    @property
    def consecutive_failures(self) -> int:
        """Return the current consecutive poll failure count."""
        return self._consecutive_failures

    @property
    def outage_backoff_active(self) -> bool:
        """Return True when polling is slowed down due to an ongoing outage."""
        return (
            self.update_interval is not None
            and self.update_interval > self._base_update_interval
        )

    def _restore_update_interval(self) -> None:
        """Restore the configured base polling interval after recovery."""
        if self.update_interval != self._base_update_interval:
            _LOGGER.info(
                "Restoring ArmME polling interval to %s",
                self._base_update_interval,
            )
            self.update_interval = self._base_update_interval

    def _enable_outage_backoff(self) -> None:
        """Temporarily slow polling during a prolonged outage."""
        if (
            self._base_update_interval < OUTAGE_UPDATE_INTERVAL
            and self.update_interval != OUTAGE_UPDATE_INTERVAL
        ):
            _LOGGER.warning(
                "ArmME panel unreachable; backing off polling interval to %s until recovered",
                OUTAGE_UPDATE_INTERVAL,
            )
            self.update_interval = OUTAGE_UPDATE_INTERVAL

    def async_trigger_reauth(self) -> None:
        """Start Home Assistant's re-authentication flow for this config entry."""
        if self.config_entry is not None:
            self.config_entry.async_start_reauth(self.hass)

    def async_apply_state(self, state: ArmmeSystemState) -> None:
        """Apply a fresh state snapshot obtained outside a regular poll."""
        if self._consecutive_failures > 0:
            _LOGGER.info(
                "ArmME panel connection restored after %s failed poll(s)",
                self._consecutive_failures,
            )
        self._consecutive_failures = 0
        self._restore_update_interval()
        self.last_session_id = state.session_id
        self.last_successful_update = datetime.now(timezone.utc)
        self.async_set_updated_data(state)

    async def _async_update_data(self) -> ArmmeSystemState:
        """Fetch state from the underlying API with transient failure tolerance."""
        try:
            state = await self.api.async_fetch_state(partition=self.partition)
        except ArmmeCommandPendingError:
            if self.data is not None:
                _LOGGER.debug(
                    "Skipping background ArmME poll while user command is in progress"
                )
                return self.data
            return self.api.build_fallback_state()
        except ArmMEAuthError as err:
            raise ConfigEntryAuthFailed(err) from err
        except (ArmMERequestError, requests.RequestException, TimeoutError) as err:
            if is_auth_failure(err):
                raise ConfigEntryAuthFailed(err) from err

            self._consecutive_failures += 1
            if (
                self.data is not None
                and self._consecutive_failures < MAX_CONSECUTIVE_FAILURES
            ):
                _LOGGER.debug(
                    "Transient ArmME poll failure (%s/%s); retaining last known state: %s",
                    self._consecutive_failures,
                    MAX_CONSECUTIVE_FAILURES,
                    err,
                )
                return self.data

            if (
                self.data is None
                and self._consecutive_failures < MAX_CONSECUTIVE_FAILURES
            ):
                _LOGGER.warning(
                    "Initial live poll to ArmME panel timed out (%s); starting with "
                    "cached device metadata and retrying on next poll",
                    err,
                )
                return self.api.build_fallback_state()

            self._enable_outage_backoff()
            raise UpdateFailed(
                f"ArmME poll failed after {self._consecutive_failures} consecutive "
                f"attempts: {err}"
            ) from err
        else:
            if self._consecutive_failures > 0:
                _LOGGER.info(
                    "ArmME panel connection restored after %s failed poll(s)",
                    self._consecutive_failures,
                )
            self._consecutive_failures = 0
            self._restore_update_interval()
            self.last_session_id = state.session_id
            self.last_successful_update = datetime.now(timezone.utc)
            return state
