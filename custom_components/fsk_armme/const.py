"""Constants for the ArmME integration."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.const import Platform

DOMAIN = "fsk_armme"

CONF_PANEL_CODE = "panel_code"
CONF_DEVICE_ID = "device_id"
CONF_DEVICE_NAME = "device_name"
CONF_DEVICE_SERIAL = "device_serial"
CONF_UPDATE_INTERVAL = "update_interval"
CONF_PARTITION = "partition"

DEFAULT_PARTITION = 1
DEFAULT_UPDATE_INTERVAL = timedelta(seconds=30)
MIN_UPDATE_INTERVAL = timedelta(seconds=15)
OUTAGE_UPDATE_INTERVAL = timedelta(minutes=2)

DEFAULT_REQUEST_TIMEOUT = 30.0
CLOSE_CONNECTION_TIMEOUT = 6.0
COM_STATUS_TIMEOUT = 10.0
LOCK_ACQUIRE_TIMEOUT = 15.0
SHUTDOWN_TIMEOUT = 2.0
TOKEN_REFRESH_MARGIN_SECONDS = 60.0
COM_STATUS_POLL_INTERVAL = timedelta(minutes=5)
COM_STATUS_BACKOFF_INTERVAL = timedelta(minutes=30)
MAX_COM_STATUS_FAILURES = 3
MAX_CONSECUTIVE_FAILURES = 3
MAX_API_ATTEMPTS = 2
RETRY_BACKOFF_SECONDS = 1.5

PLATFORMS: list[Platform] = [
    Platform.ALARM_CONTROL_PANEL,
    Platform.BINARY_SENSOR,
    Platform.SENSOR,
    Platform.SWITCH,
]
