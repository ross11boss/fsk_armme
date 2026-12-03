"""Async wrapper around the PyFskElec ArmME client."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import logging
import time
from typing import Any

from pyfskelec.client import (
    ArmMEAuthError,
    ArmMEClient,
    ArmMERequestError,
    DeviceSummary,
)
from pyfskelec.models import (
    ApiFailure,
    ComStatus,
    DeviceCapability,
    DeviceProperties,
    OperationResult,
    PartitionStatus,
)
import requests

from homeassistant.core import HomeAssistant

from .const import (
    CLOSE_CONNECTION_TIMEOUT,
    COM_STATUS_BACKOFF_INTERVAL,
    COM_STATUS_POLL_INTERVAL,
    COM_STATUS_TIMEOUT,
    DEFAULT_PARTITION,
    DEFAULT_REQUEST_TIMEOUT,
    LOCK_ACQUIRE_TIMEOUT,
    MAX_API_ATTEMPTS,
    MAX_COM_STATUS_FAILURES,
    RETRY_BACKOFF_SECONDS,
    SHUTDOWN_TIMEOUT,
    TOKEN_REFRESH_MARGIN_SECONDS,
)

_LOGGER = logging.getLogger(__name__)


def is_auth_failure(err: Exception) -> bool:
    """Return True if an exception indicates invalid or expired credentials."""
    if isinstance(err, ArmMEAuthError):
        return True
    if isinstance(err, ArmMERequestError):
        msg = str(err).lower()
        if "-> 401:" in msg or "invalid_grant" in msg or "unauthorized" in msg:
            return True
    return False


def _is_timeout_or_network_error(err: Exception) -> bool:
    """Return True if an exception indicates a socket timeout or network error."""
    if isinstance(err, (requests.RequestException, TimeoutError, OSError)):
        return True
    cause = err.__cause__ or err.__context__
    if isinstance(cause, (requests.RequestException, TimeoutError, OSError)):
        return True
    msg = str(err).lower()
    return "timed out" in msg or "timeout" in msg or "connection" in msg


def _mark_password_login_auth_error(err: ArmMEAuthError) -> ArmMEAuthError:
    """Tag an ArmMEAuthError raised directly by login_password()."""
    setattr(err, "_from_password_login", True)
    return err


def _is_password_login_auth_error(err: Exception) -> bool:
    """Return True if the error already came from a failed password login."""
    return bool(getattr(err, "_from_password_login", False))


class _ReliableArmMEClient(ArmMEClient):
    """ArmMEClient that automatically falls back to password login on refresh auth errors."""

    def __init__(
        self,
        *,
        username: str,
        password: str,
        timeout: float = DEFAULT_REQUEST_TIMEOUT,
    ) -> None:
        super().__init__(timeout=timeout)
        self._armme_username = username
        self._armme_password = password

    def _fallback_password_login(self) -> Any:
        """Re-authenticate with username and password when token refresh fails."""
        try:
            return self.login_password(self._armme_username, self._armme_password)
        except ArmMEAuthError as err:
            raise _mark_password_login_auth_error(err) from err
        except ArmMERequestError as err:
            if is_auth_failure(err) or "-> 400:" in str(err):
                raise _mark_password_login_auth_error(ArmMEAuthError(str(err))) from err
            raise

    def refresh(self, *args: Any, **kwargs: Any) -> Any:
        """Refresh the OAuth token, falling back to login_password() on auth failure."""
        try:
            return super().refresh(*args, **kwargs)
        except ArmMEAuthError as err:
            _LOGGER.warning(
                "ArmME token refresh failed (%s); falling back to password login",
                err,
            )
            return self._fallback_password_login()
        except ArmMERequestError as err:
            if is_auth_failure(err) or "-> 400:" in str(err):
                _LOGGER.warning(
                    "ArmME token refresh rejected (%s); falling back to password login",
                    err,
                )
                return self._fallback_password_login()
            raise


class ArmmeApiError(ArmMERequestError):
    """Raised when the integration cannot recover from an API failure."""


class ArmmeCommandPendingError(ArmmeApiError):
    """Raised when a background poll yields to a pending user command."""


class ArmmeOperationError(ArmMERequestError):
    """Raised when an ArmME command fails despite a valid HTTP response."""

    def __init__(self, message: str, result: OperationResult) -> None:
        """Store the full operation result for downstream consumers."""
        super().__init__(message)
        self.result = result


@dataclass(frozen=True)
class ArmmeZoneState:
    """Represents a single zone's runtime status."""

    number: int
    name: str
    is_active: bool
    bypassed: bool


@dataclass(frozen=True)
class ArmmeSystemState:
    """Coordinator payload returned by the API wrapper."""

    partitions: list[PartitionStatus]
    zones: list[ArmmeZoneState]
    com_status: ComStatus | None
    signal_sim1: float | None
    signal_sim2: float | None
    session_id: str
    zones_by_partition: dict[int, list[ArmmeZoneState]] = field(default_factory=dict)


class ArmmeApi:
    """Thread-safe wrapper around the synchronous PyFskElec client."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        username: str,
        password: str,
        panel_code: str,
        device_id: int,
    ) -> None:
        """Initialise the API facade."""
        self._hass = hass
        self._username = username
        self._password = password
        self._panel_code = panel_code
        self._device_id = int(device_id)
        self._client: ArmMEClient = _ReliableArmMEClient(
            username=username,
            password=password,
            timeout=DEFAULT_REQUEST_TIMEOUT,
        )
        self._device: DeviceSummary | None = None
        self._properties: DeviceProperties | None = None
        self._capability: DeviceCapability | None = None
        self._last_com_status: ComStatus | None = None
        self._last_com_status_attempt_ts: float = 0.0
        self._com_status_failures: int = 0
        self._lock = asyncio.Lock()
        self._shutdown = False
        self._pending_commands: int = 0

    @property
    def com_status_failures(self) -> int:
        """Return the number of consecutive ComStatus fetch failures."""
        return self._com_status_failures

    @asynccontextmanager
    async def _acquire_lock(
        self, timeout: float | None = None
    ) -> AsyncIterator[None]:
        """Acquire the API lock with a timeout so stuck commands cannot freeze polls."""
        if self._shutdown:
            raise ArmmeApiError("ArmME API client is shut down")
        effective_timeout = LOCK_ACQUIRE_TIMEOUT if timeout is None else timeout
        acquire_task = asyncio.ensure_future(self._lock.acquire())
        try:
            await asyncio.wait_for(acquire_task, timeout=effective_timeout)
        except (TimeoutError, asyncio.TimeoutError) as err:
            if (
                acquire_task.done()
                and not acquire_task.cancelled()
                and acquire_task.exception() is None
            ):
                self._lock.release()
            raise ArmmeApiError(
                "Timed out waiting for ArmME API lock; another operation is still in progress"
            ) from err
        except BaseException:
            if (
                acquire_task.done()
                and not acquire_task.cancelled()
                and acquire_task.exception() is None
            ):
                self._lock.release()
            raise
        try:
            if self._shutdown:
                raise ArmmeApiError("ArmME API client is shut down")
            yield
        finally:
            self._lock.release()

    def _reset_session_pool(self) -> None:
        """Close idle/wedged sockets in the requests connection pool."""
        try:
            self._client.s.close()
        except Exception:  # pylint: disable=broad-except
            _LOGGER.debug("Error resetting HTTP connection pool", exc_info=True)

    def _close_connection_safe(self, device_id: int, *, context: str = "") -> None:
        """Best-effort session close with a short timeout so cleanup cannot stall."""
        if self._shutdown:
            return
        prev_timeout = self._client.timeout
        self._client.timeout = CLOSE_CONNECTION_TIMEOUT
        try:
            self._client.close_connection(device_id)
        except (ArmMEAuthError, ArmMERequestError, requests.RequestException) as err:
            if _is_timeout_or_network_error(err):
                self._reset_session_pool()
            _LOGGER.debug(
                "Failed to close ArmME session%s",
                f" {context}" if context else "",
                exc_info=True,
            )
        finally:
            self._client.timeout = prev_timeout

    def _login_sync(self) -> None:
        """Authenticate using stored username and password."""
        _LOGGER.debug("Authenticating with ArmME API as %s", self._username)
        try:
            self._client.login_password(self._username, self._password)
        except ArmMEAuthError as err:
            raise _mark_password_login_auth_error(err) from err
        except ArmMERequestError as err:
            if is_auth_failure(err) or "-> 400:" in str(err):
                raise _mark_password_login_auth_error(ArmMEAuthError(str(err))) from err
            if _is_timeout_or_network_error(err):
                self._reset_session_pool()
            raise ArmmeApiError(str(err)) from err
        except requests.RequestException as err:
            self._reset_session_pool()
            raise ArmmeApiError(
                f"Network timeout/error during ArmME login: {err}"
            ) from err

    def _ensure_authenticated_sync(self) -> None:
        """Ensure the client holds a valid token, re-logging in if needed."""
        token = getattr(self._client, "_token", None)
        exp_ts = getattr(self._client, "_exp_ts", 0.0)
        if token is None:
            self._login_sync()
            return
        if time.time() >= exp_ts - TOKEN_REFRESH_MARGIN_SECONDS:
            if getattr(token, "refresh_token", None):
                try:
                    self._client.refresh()
                except ArmMEAuthError as err:
                    if _is_password_login_auth_error(err):
                        raise
                    _LOGGER.warning(
                        "Token refresh failed (%s); falling back to password login",
                        err,
                    )
                    self._login_sync()
                except (ArmMERequestError, requests.RequestException) as err:
                    _LOGGER.debug(
                        "Token refresh failed (%s); falling back to password login",
                        err,
                    )
                    if _is_timeout_or_network_error(err):
                        self._reset_session_pool()
                    self._login_sync()
            else:
                self._login_sync()

    async def async_initialize(self) -> None:
        """Login and cache static device metadata."""
        async with self._acquire_lock():
            await self._hass.async_add_executor_job(self._initialize_sync)

    def _initialize_sync(self) -> None:
        """Blocking portion of the initial setup with retry support."""
        last_error: Exception | None = None

        for attempt in range(MAX_API_ATTEMPTS):
            if self._shutdown:
                raise ArmmeApiError("ArmME API client is shut down")
            try:
                self._login_sync()
                device = self._client.get_device_by_id(self._device_id)
                if device is None:
                    raise ArmmeApiError(
                        f"Device id {self._device_id} not found for account"
                    )
                self._device = device
                self._properties = self._client.get_device_properties(device.device_id)
                try:
                    self._capability = self._client.get_device_capability(
                        device.device_id
                    )
                except (ArmMERequestError, requests.RequestException) as cap_err:
                    if _is_timeout_or_network_error(cap_err):
                        self._reset_session_pool()
                    _LOGGER.debug(
                        "Device capability fetch skipped/failed: %s", cap_err
                    )
                return
            except ArmMEAuthError:
                raise
            except (ArmMERequestError, requests.RequestException) as err:
                if is_auth_failure(err):
                    raise ArmMEAuthError(str(err)) from err
                if _is_timeout_or_network_error(err):
                    self._reset_session_pool()
                if isinstance(err, requests.RequestException):
                    last_error = ArmmeApiError(
                        f"Network error initialising ArmME device: {err}"
                    )
                else:
                    last_error = err
                _LOGGER.debug(
                    "ArmME initialisation attempt %s/%s failed: %s",
                    attempt + 1,
                    MAX_API_ATTEMPTS,
                    err,
                )
                if attempt + 1 < MAX_API_ATTEMPTS and not self._shutdown:
                    time.sleep(RETRY_BACKOFF_SECONDS)

        if last_error is None:
            raise ArmmeApiError("Unknown error initialising ArmME device")
        raise last_error

    @property
    def device(self) -> DeviceSummary:
        """Return the cached device summary."""
        if self._device is None:
            raise ArmmeApiError("Device metadata not initialised")
        return self._device

    @property
    def properties(self) -> DeviceProperties:
        """Return the cached device properties."""
        if self._properties is None:
            raise ArmmeApiError("Device properties not initialised")
        return self._properties

    @property
    def capability(self) -> DeviceCapability | None:
        """Return the cached device capability metadata, if available."""
        return self._capability

    @property
    def panel_code(self) -> str:
        """Return the stored fallback panel code."""
        return self._panel_code

    def get_fallback_zones(self) -> list[ArmmeZoneState]:
        """Build zone states from static metadata when live poll data is unavailable."""
        zone_names = (self._properties.names.zone_names if self._properties else {}) or {}
        max_named_zone = max(
            (int(k) for k in zone_names if isinstance(k, str) and k.isdigit()),
            default=0,
        )
        cap_zones = self._capability.zones if self._capability else 0
        total_zones = max(cap_zones, max_named_zone)

        if total_zones > 0:
            return [
                ArmmeZoneState(
                    number=index,
                    name=zone_names.get(str(index), f"Zone {index}"),
                    is_active=False,
                    bypassed=False,
                )
                for index in range(1, total_zones + 1)
            ]

        fallback_zones: list[ArmmeZoneState] = []
        for key, value in zone_names.items():
            try:
                index = int(key)
            except (TypeError, ValueError):
                continue
            fallback_zones.append(
                ArmmeZoneState(
                    number=index,
                    name=value or f"Zone {index}",
                    is_active=False,
                    bypassed=False,
                )
            )
        return sorted(fallback_zones, key=lambda zone: zone.number)

    def get_fallback_partition_numbers(
        self, default_partition: int = DEFAULT_PARTITION
    ) -> list[int]:
        """Return known partition numbers from capabilities, properties, or device access."""
        if self._capability and self._capability.partitions > 0:
            return list(range(1, self._capability.partitions + 1))

        partition_names = (
            self._properties.names.partition_names if self._properties else None
        ) or {}
        numbers = {
            int(key)
            for key in partition_names
            if isinstance(key, str) and key.isdigit()
        }
        if self._device and self._device.partition_access:
            for access in self._device.partition_access:
                if access.partition > 0:
                    numbers.add(access.partition)
        if not numbers:
            numbers.add(default_partition)
        return sorted(numbers)

    def build_fallback_state(self) -> ArmmeSystemState:
        """Build an initial bootstrap state from cached metadata if the first live poll times out."""
        props = self._properties
        device = self._device
        version_com = device.version_com if device else None
        com_status = self._last_com_status
        if com_status is None and version_com:
            com_status = ComStatus(
                ac_fail=False,
                inputs=[],
                outputs=[],
                system_voltage=None,
                version_number=version_com,
            )
        return ArmmeSystemState(
            partitions=[],
            zones=[],
            com_status=com_status,
            signal_sim1=props.ss1 if props else None,
            signal_sim2=props.ss2 if props else None,
            session_id="",
        )

    def _should_poll_com_status(self) -> bool:
        """Determine whether ComStatus should be polled on this cycle."""
        if self._capability is not None and not self._capability.com_status:
            return False
        now = time.monotonic()
        if self._last_com_status_attempt_ts == 0.0:
            return True
        elapsed = now - self._last_com_status_attempt_ts
        if self._com_status_failures >= MAX_COM_STATUS_FAILURES:
            return elapsed >= COM_STATUS_BACKOFF_INTERVAL.total_seconds()
        return elapsed >= COM_STATUS_POLL_INTERVAL.total_seconds()

    def _fetch_com_status_safe(
        self,
        *,
        device: DeviceSummary,
        session_id: str,
        open_version: str | None,
        partitions: list[PartitionStatus],
    ) -> ComStatus | None:
        """Fetch ComStatus with throttling, a short timeout, and metadata fallback."""
        if self._should_poll_com_status():
            self._last_com_status_attempt_ts = time.monotonic()
            prev_timeout = self._client.timeout
            self._client.timeout = COM_STATUS_TIMEOUT
            try:
                com_status = self._client.get_com_status(
                    device.device_type_id,
                    device.device_id,
                    self._panel_code,
                    session_id=session_id,
                )
                self._last_com_status = com_status
                self._com_status_failures = 0
            except (ArmMERequestError, requests.RequestException) as err:
                self._com_status_failures += 1
                if _is_timeout_or_network_error(err):
                    self._reset_session_pool()
                _LOGGER.debug(
                    "ComStatus fetch skipped/timed out (failure %s): %s",
                    self._com_status_failures,
                    err,
                )
            finally:
                self._client.timeout = prev_timeout

        if self._last_com_status is not None:
            return self._last_com_status

        version_fallback = open_version or device.version_com
        if version_fallback is not None:
            ac_fail = partitions[0].ac_fail if partitions else False
            return ComStatus(
                ac_fail=ac_fail,
                inputs=[],
                outputs=[],
                system_voltage=None,
                version_number=version_fallback,
            )
        return None

    def _collect_state_for_session_sync(
        self,
        *,
        device: DeviceSummary,
        session_id: str,
        open_info: Any,
        partition: int,
    ) -> ArmmeSystemState:
        """Fetch partitions, zones (including extra partitions), and ComStatus in an open session."""
        zone_names = self.properties.names.zone_names or {}
        signal_sim1 = (
            open_info.ss1
            if open_info is not None and open_info.ss1 is not None
            else self.properties.ss1
        )
        signal_sim2 = (
            open_info.ss2
            if open_info is not None and open_info.ss2 is not None
            else self.properties.ss2
        )

        partitions = self._client.partition_status_all(
            device.device_type_id,
            device.device_id,
            self._panel_code,
            session_id=session_id,
        )
        if isinstance(partitions, ApiFailure):
            raise ArmmeApiError(
                partitions.message or "Partition status failure"
            )

        zones = self._client.zone_status(
            device.device_type_id,
            device.device_id,
            self._panel_code,
            partition,
            session_id=session_id,
        )
        if isinstance(zones, ApiFailure):
            raise ArmmeApiError(
                zones.message or f"Zone status failure (partition {partition})"
            )

        zone_state = [
            ArmmeZoneState(
                number=index,
                name=zone_names.get(str(index), f"Zone {index}"),
                is_active=status.is_active,
                bypassed=status.bypassed,
            )
            for index, status in enumerate(zones, start=1)
        ]
        zones_by_partition: dict[int, list[ArmmeZoneState]] = {
            partition: zone_state
        }

        if len(partitions) > 1:
            accessible_partitions = (
                sorted(
                    {
                        access.partition
                        for access in device.partition_access
                        if access.partition > 0
                    }
                )
                if getattr(device, "partition_access", None)
                else list(range(1, len(partitions) + 1))
            )
            for other_partition in accessible_partitions:
                if other_partition == partition:
                    continue
                try:
                    other_zones = self._client.zone_status(
                        device.device_type_id,
                        device.device_id,
                        self._panel_code,
                        other_partition,
                        session_id=session_id,
                    )
                except (ArmMERequestError, requests.RequestException) as err:
                    _LOGGER.debug(
                        "Zone status poll skipped for secondary partition %s: %s",
                        other_partition,
                        err,
                    )
                    continue
                if isinstance(other_zones, ApiFailure):
                    _LOGGER.debug(
                        "Zone status returned ApiFailure for secondary partition %s: %s",
                        other_partition,
                        other_zones.message,
                    )
                    continue
                zones_by_partition[other_partition] = [
                    ArmmeZoneState(
                        number=index,
                        name=zone_names.get(str(index), f"Zone {index}"),
                        is_active=status.is_active,
                        bypassed=status.bypassed,
                    )
                    for index, status in enumerate(other_zones, start=1)
                ]

        com_status = self._fetch_com_status_safe(
            device=device,
            session_id=session_id,
            open_version=(
                open_info.version_number if open_info is not None else None
            ),
            partitions=partitions,
        )

        return ArmmeSystemState(
            partitions=partitions,
            zones=zone_state,
            com_status=com_status,
            signal_sim1=signal_sim1,
            signal_sim2=signal_sim2,
            session_id=session_id,
            zones_by_partition=zones_by_partition,
        )

    async def async_fetch_state(self, *, partition: int) -> ArmmeSystemState:
        """Fetch the latest system snapshot for the configured partition."""
        if self._pending_commands > 0:
            raise ArmmeCommandPendingError(
                "Skipping background poll while user command is pending"
            )
        async with self._acquire_lock():
            if self._pending_commands > 0:
                raise ArmmeCommandPendingError(
                    "Skipping background poll while user command is pending"
                )
            return await self._hass.async_add_executor_job(
                self._fetch_state_sync, int(partition)
            )

    def _fetch_state_sync(self, partition: int) -> ArmmeSystemState:
        """Blocking helper that mirrors the mobile application's polling flow."""
        device = self.device
        last_error: Exception | None = None

        attempt = 0
        reauth_attempted = False
        while attempt < MAX_API_ATTEMPTS:
            if self._shutdown:
                raise ArmmeApiError("ArmME API client is shut down")
            _LOGGER.debug(
                "Polling ArmME device %s (attempt %s/%s)",
                device.device_id,
                attempt + 1,
                MAX_API_ATTEMPTS,
            )
            session_attempted = False
            reauthenticated_this_pass = False
            try:
                self._ensure_authenticated_sync()
                session_attempted = True
                session_id, open_info = self._client.start_session(
                    device,
                    self._panel_code,
                )
                return self._collect_state_for_session_sync(
                    device=device,
                    session_id=session_id,
                    open_info=open_info,
                    partition=partition,
                )
            except ArmMEAuthError as err:
                if _is_password_login_auth_error(err) or reauth_attempted:
                    raise
                reauth_attempted = True
                _LOGGER.warning(
                    "ArmME auth/refresh error during poll (%s); falling back to password login",
                    err,
                )
                self._login_sync()
                reauthenticated_this_pass = True
            except (ArmMERequestError, requests.RequestException) as err:
                if is_auth_failure(err):
                    if reauth_attempted:
                        raise ArmMEAuthError(str(err)) from err
                    reauth_attempted = True
                    _LOGGER.warning(
                        "ArmME auth failure during poll (%s); falling back to password login",
                        err,
                    )
                    try:
                        self._login_sync()
                    except ArmMEAuthError:
                        raise
                    except ArmMERequestError as login_err:
                        last_error = login_err
                    else:
                        reauthenticated_this_pass = True
                else:
                    if _is_timeout_or_network_error(err):
                        self._reset_session_pool()
                    if isinstance(err, requests.RequestException):
                        last_error = ArmmeApiError(
                            f"Timeout/network error polling ArmME device: {err}"
                        )
                    else:
                        last_error = err
                _LOGGER.debug(
                    "Poll attempt %s/%s failed for device %s: %s",
                    attempt + 1,
                    MAX_API_ATTEMPTS,
                    device.device_id,
                    err,
                )
            finally:
                if session_attempted:
                    self._close_connection_safe(device.device_id)

            if reauthenticated_this_pass:
                continue

            attempt += 1
            if attempt < MAX_API_ATTEMPTS and not self._shutdown:
                time.sleep(RETRY_BACKOFF_SECONDS)

        if last_error is None:
            raise ArmmeApiError("Unknown error fetching ArmME state")
        raise last_error

    async def async_arm_stay(
        self,
        *,
        partition: int,
        panel_code: str,
        refresh_partition: int | None = None,
    ) -> ArmmeSystemState | None:
        """Arm the system in stay mode."""
        return await self._async_run_command(
            lambda session_id: self._client.stay_arm(
                self.device.device_type_id,
                self.device.device_id,
                panel_code,
                partition=partition,
                session_id=session_id,
            ),
            panel_code=panel_code,
            refresh_partition=refresh_partition,
        )

    async def async_set_zone_bypass(
        self,
        *,
        zone: int,
        partition: int,
        bypass: bool,
        panel_code: str,
        session_id: str | None = None,
        refresh_partition: int | None = None,
    ) -> ArmmeSystemState | None:
        """Set the bypass state for a single zone."""
        return await self._async_run_command(
            lambda active_session_id: self._client.set_zone_bypass(
                self.device.device_type_id,
                self.device.device_id,
                panel_code,
                partition=partition,
                zone=zone,
                bypass=bypass,
                session_id=active_session_id,
            ),
            panel_code=panel_code,
            session_override=None,
            refresh_partition=refresh_partition,
        )

    async def async_arm_away(
        self,
        *,
        partition: int,
        panel_code: str,
        refresh_partition: int | None = None,
    ) -> ArmmeSystemState | None:
        """Arm the system in away mode."""
        return await self._async_run_command(
            lambda session_id: self._client.away_arm(
                self.device.device_type_id,
                self.device.device_id,
                panel_code,
                partition=partition,
                session_id=session_id,
            ),
            panel_code=panel_code,
            refresh_partition=refresh_partition,
        )

    async def async_disarm(
        self,
        *,
        partition: int,
        panel_code: str,
        refresh_partition: int | None = None,
    ) -> ArmmeSystemState | None:
        """Disarm the system."""
        return await self._async_run_command(
            lambda session_id: self._client.disarm(
                self.device.device_type_id,
                self.device.device_id,
                panel_code,
                partition=partition,
                session_id=session_id,
            ),
            panel_code=panel_code,
            refresh_partition=refresh_partition,
        )

    async def _async_run_command(
        self,
        executor: Callable[[str], OperationResult],
        *,
        panel_code: str,
        session_override: str | None = None,
        refresh_partition: int | None = None,
    ) -> ArmmeSystemState | None:
        """Execute a command after opening a session, retrying once on failure."""
        self._pending_commands += 1
        try:
            async with self._acquire_lock():
                return await self._hass.async_add_executor_job(
                    self._run_command_sync,
                    executor,
                    panel_code,
                    session_override,
                    refresh_partition,
                )
        finally:
            self._pending_commands = max(0, self._pending_commands - 1)

    def _run_command_sync(
        self,
        executor: Callable[[str], OperationResult],
        panel_code: str,
        session_override: str | None,
        refresh_partition: int | None = None,
    ) -> ArmmeSystemState | None:
        """Blocking helper used by command coroutines."""
        device = self.device
        last_error: Exception | None = None

        attempt = 0
        reauth_attempted = False
        while attempt < MAX_API_ATTEMPTS:
            if self._shutdown:
                raise ArmmeApiError("ArmME API client is shut down")
            session_attempted = False
            reauthenticated_this_pass = False
            open_info: Any = None
            try:
                self._ensure_authenticated_sync()
                if session_override:
                    session_id = session_override
                    session_override = None
                else:
                    session_attempted = True
                    session_id, open_info = self._client.start_session(
                        device, panel_code
                    )
                result = executor(session_id)
            except ArmMEAuthError as err:
                if _is_password_login_auth_error(err) or reauth_attempted:
                    raise
                reauth_attempted = True
                _LOGGER.warning(
                    "ArmME auth/refresh error during command (%s); falling back to password login",
                    err,
                )
                self._login_sync()
                reauthenticated_this_pass = True
            except (ArmMERequestError, requests.RequestException) as err:
                if is_auth_failure(err):
                    if reauth_attempted:
                        raise ArmMEAuthError(str(err)) from err
                    reauth_attempted = True
                    _LOGGER.warning(
                        "ArmME auth failure during command (%s); falling back to password login",
                        err,
                    )
                    try:
                        self._login_sync()
                    except ArmMEAuthError:
                        raise
                    except ArmMERequestError as login_err:
                        last_error = login_err
                    else:
                        reauthenticated_this_pass = True
                else:
                    if _is_timeout_or_network_error(err):
                        self._reset_session_pool()
                    if isinstance(err, requests.RequestException):
                        last_error = ArmmeApiError(
                            f"Timeout/network error executing ArmME command: {err}"
                        )
                    else:
                        last_error = err
            else:
                if not result.succeeded:
                    last_error = ArmmeOperationError(
                        result.message or "Operation rejected by panel", result
                    )
                    if attempt + 1 >= MAX_API_ATTEMPTS:
                        raise last_error
                else:
                    if refresh_partition is not None and not self._shutdown:
                        try:
                            return self._collect_state_for_session_sync(
                                device=device,
                                session_id=session_id,
                                open_info=open_info,
                                partition=int(refresh_partition),
                            )
                        except (
                            ArmMEAuthError,
                            ArmMERequestError,
                            requests.RequestException,
                        ) as refresh_err:
                            _LOGGER.debug(
                                "Post-command state refresh in same session failed; "
                                "falling back to coordinator refresh: %s",
                                refresh_err,
                            )
                    return None
            finally:
                if session_attempted:
                    self._close_connection_safe(
                        device.device_id, context="after command"
                    )

            if reauthenticated_this_pass:
                continue

            attempt += 1
            if attempt < MAX_API_ATTEMPTS and not self._shutdown:
                time.sleep(RETRY_BACKOFF_SECONDS)

        if last_error is None:
            raise ArmmeApiError("Unknown error executing ArmME command")
        raise last_error

    async def async_shutdown(self) -> None:
        """Release HTTP resources without blocking on an in-flight request."""
        self._shutdown = True
        if self._lock.locked():
            _LOGGER.warning(
                "Shutting down ArmME API while an operation is still in progress; "
                "closing HTTP session pool without waiting for lock"
            )
        try:
            await asyncio.wait_for(
                self._hass.async_add_executor_job(self._reset_session_pool),
                timeout=SHUTDOWN_TIMEOUT,
            )
        except (TimeoutError, asyncio.TimeoutError):
            _LOGGER.debug(
                "Timed out closing ArmME HTTP session pool during shutdown; continuing"
            )
