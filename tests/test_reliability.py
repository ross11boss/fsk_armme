"""Unit tests verifying fsk_armme connection reliability, modernization, and entity features."""

from __future__ import annotations

import asyncio
import dataclasses
from dataclasses import dataclass
from datetime import timedelta
import importlib
from pathlib import Path
import sys
import time
import types
import unittest
from unittest.mock import MagicMock, patch

if sys.version_info < (3, 10):
    _orig_dataclass = dataclasses.dataclass

    def _compat_dataclass(*args, **kwargs):
        if kwargs.pop("kw_only", False):

            def _wrap(cls):
                for name in getattr(cls, "__annotations__", {}):
                    if not hasattr(cls, name):
                        setattr(cls, name, None)
                return _orig_dataclass(*args, **kwargs)(cls)

            return _wrap
        return _orig_dataclass(*args, **kwargs)

    dataclasses.dataclass = _compat_dataclass

COMPONENT_PATH = (
    Path(__file__).resolve().parent.parent / "custom_components" / "fsk_armme"
)


def _install_stubs() -> None:
    # requests
    requests_mod = types.ModuleType("requests")

    class RequestException(Exception):
        pass

    class Timeout(RequestException):
        pass

    requests_mod.RequestException = RequestException
    requests_mod.Timeout = Timeout
    sys.modules["requests"] = requests_mod

    # voluptuous
    vol_mod = types.ModuleType("voluptuous")
    vol_mod.Schema = lambda x: x
    vol_mod.Required = lambda k, default=None: k
    vol_mod.Optional = lambda k, default=None: k
    vol_mod.In = lambda x: x
    vol_mod.All = lambda *args: args
    vol_mod.Coerce = lambda t: t
    vol_mod.Range = lambda **kw: kw
    sys.modules["voluptuous"] = vol_mod

    # pyfskelec
    pyfsk_mod = types.ModuleType("pyfskelec")
    pyfsk_exc = types.ModuleType("pyfskelec.exceptions")
    pyfsk_client = types.ModuleType("pyfskelec.client")
    pyfsk_models = types.ModuleType("pyfskelec.models")

    class ArmMEAuthError(Exception):
        pass

    class ArmMERequestError(Exception):
        pass

    pyfsk_exc.ArmMEAuthError = ArmMEAuthError
    pyfsk_exc.ArmMERequestError = ArmMERequestError

    class FakeSession:
        def __init__(self) -> None:
            self.close_calls = 0

        def close(self) -> None:
            self.close_calls += 1

    class FakeArmMEClient:
        def __init__(self, timeout: float = 10.0) -> None:
            self.timeout = timeout
            self.s = FakeSession()
            self._token = None
            self._exp_ts = 0.0
            self.refresh_calls = 0
            self.login_calls = 0
            self.refresh_behavior = None
            self.login_behavior = None

        def login_password(self, username: str, password: str):
            self.login_calls += 1
            if self.login_behavior:
                return self.login_behavior(username, password)
            self._token = types.SimpleNamespace(
                access_token="new_access", refresh_token="new_refresh"
            )
            self._exp_ts = time.time() + 3600
            return self._token

        def refresh(self):
            self.refresh_calls += 1
            if self.refresh_behavior:
                return self.refresh_behavior()
            self._token = types.SimpleNamespace(
                access_token="refreshed_access", refresh_token="new_refresh"
            )
            self._exp_ts = time.time() + 3600
            return self._token

    @dataclass
    class DeviceSummary:
        device_id: int = 101
        device_type_id: int = 1
        name: str = "Home Alarm"
        serial_no: str = "SER123"
        device_type_name: str = "FSK"
        version_com: str | None = "1.0"
        partition_access: list = None

    @dataclass
    class ApiFailure:
        message: str = "Panel busy"

    @dataclass
    class ComStatus:
        ac_fail: bool = False
        inputs: list = None
        outputs: list = None
        system_voltage: str | None = "13.5V"
        version_number: str | None = "1.2"

    @dataclass
    class DeviceCapability:
        zones: int = 8
        partitions: int = 1
        com_status: bool = True

    @dataclass
    class DeviceProperties:
        names: object = None
        ss1: float | None = 80.0
        ss2: float | None = None

    @dataclass
    class OperationResult:
        succeeded: bool = True
        message: str | None = None

    @dataclass
    class PartitionStatus:
        ac_fail: bool = False
        alarmed: bool = False
        away_armed: bool = False
        stay_armed1: bool = False

    pyfsk_client.ArmMEAuthError = ArmMEAuthError
    pyfsk_client.ArmMEClient = FakeArmMEClient
    pyfsk_client.ArmMERequestError = ArmMERequestError
    pyfsk_client.DeviceSummary = DeviceSummary

    pyfsk_models.ApiFailure = ApiFailure
    pyfsk_models.ComStatus = ComStatus
    pyfsk_models.DeviceCapability = DeviceCapability
    pyfsk_models.DeviceProperties = DeviceProperties
    pyfsk_models.DeviceSummary = DeviceSummary
    pyfsk_models.OperationResult = OperationResult
    pyfsk_models.PartitionStatus = PartitionStatus

    sys.modules["pyfskelec"] = pyfsk_mod
    sys.modules["pyfskelec.exceptions"] = pyfsk_exc
    sys.modules["pyfskelec.client"] = pyfsk_client
    sys.modules["pyfskelec.models"] = pyfsk_models

    # homeassistant
    ha_mod = types.ModuleType("homeassistant")
    ha_const = types.ModuleType("homeassistant.const")
    ha_core = types.ModuleType("homeassistant.core")
    ha_exc = types.ModuleType("homeassistant.exceptions")
    ha_ce = types.ModuleType("homeassistant.config_entries")
    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_coord = types.ModuleType("homeassistant.helpers.update_coordinator")
    ha_typing = types.ModuleType("homeassistant.helpers.typing")
    ha_dr = types.ModuleType("homeassistant.helpers.device_registry")
    ha_ep = types.ModuleType("homeassistant.helpers.entity_platform")
    ha_comp = types.ModuleType("homeassistant.components")
    ha_diag = types.ModuleType("homeassistant.components.diagnostics")
    ha_bs = types.ModuleType("homeassistant.components.binary_sensor")
    ha_sensor = types.ModuleType("homeassistant.components.sensor")

    class Platform:
        ALARM_CONTROL_PANEL = "alarm_control_panel"
        BINARY_SENSOR = "binary_sensor"
        SENSOR = "sensor"
        SWITCH = "switch"

    ha_const.Platform = Platform
    ha_const.CONF_USERNAME = "username"
    ha_const.CONF_PASSWORD = "password"
    ha_const.PERCENTAGE = "%"
    ha_const.EntityCategory = types.SimpleNamespace(
        DIAGNOSTIC="diagnostic", CONFIG="config"
    )
    ha_const.UnitOfElectricPotential = types.SimpleNamespace(VOLT="V")

    class HomeAssistant:
        async def async_add_executor_job(self, func, *args):
            loop = asyncio.get_running_loop()
            return await loop.run_in_executor(None, func, *args)

    ha_core.HomeAssistant = HomeAssistant

    class ConfigEntryAuthFailed(Exception):
        pass

    class ConfigEntryNotReady(Exception):
        pass

    class HomeAssistantError(Exception):
        pass

    class UpdateFailed(Exception):
        pass

    ha_exc.ConfigEntryAuthFailed = ConfigEntryAuthFailed
    ha_exc.ConfigEntryNotReady = ConfigEntryNotReady
    ha_exc.HomeAssistantError = HomeAssistantError

    class ConfigEntry:
        def __class_getitem__(cls, item):
            return cls

    class ConfigFlow:
        def __init_subclass__(cls, **kwargs):
            pass

    class OptionsFlow:
        pass

    ha_ce.ConfigEntry = ConfigEntry
    ha_ce.ConfigFlow = ConfigFlow
    ha_ce.ConfigFlowResult = dict
    ha_ce.OptionsFlow = OptionsFlow

    class DataUpdateCoordinator:
        def __init__(self, hass, logger, *, name, update_interval):
            self.hass = hass
            self.logger = logger
            self.name = name
            self.update_interval = update_interval
            self.data = None
            self.last_update_success = True

        def async_set_updated_data(self, data):
            self.data = data
            self.last_update_success = True

        def __class_getitem__(cls, item):
            return cls

    class CoordinatorEntity:
        def __init__(self, coordinator):
            self.coordinator = coordinator

        @property
        def available(self) -> bool:
            return self.coordinator.last_update_success

        def __class_getitem__(cls, item):
            return cls

    ha_coord.DataUpdateCoordinator = DataUpdateCoordinator
    ha_coord.CoordinatorEntity = CoordinatorEntity
    ha_coord.UpdateFailed = UpdateFailed

    ha_typing.ConfigType = dict
    ha_dr.DeviceInfo = dict
    ha_ep.AddEntitiesCallback = object

    def async_redact_data(data, to_redact):
        if isinstance(data, dict):
            return {
                k: "**REDACTED**" if k in to_redact else async_redact_data(v, to_redact)
                for k, v in data.items()
            }
        if isinstance(data, list):
            return [async_redact_data(v, to_redact) for v in data]
        return data

    ha_diag.async_redact_data = async_redact_data

    @dataclass(frozen=True)
    class BinarySensorEntityDescription:
        key: str = ""
        translation_key: str | None = None
        device_class: str | None = None
        entity_category: str | None = None

    class BinarySensorEntity:
        pass

    ha_bs.BinarySensorDeviceClass = types.SimpleNamespace(PROBLEM="problem")
    ha_bs.BinarySensorEntity = BinarySensorEntity
    ha_bs.BinarySensorEntityDescription = BinarySensorEntityDescription

    @dataclass(frozen=True)
    class SensorEntityDescription:
        key: str = ""
        translation_key: str | None = None
        device_class: str | None = None
        native_unit_of_measurement: str | None = None
        state_class: str | None = None
        entity_category: str | None = None

    class SensorEntity:
        pass

    ha_sensor.SensorDeviceClass = types.SimpleNamespace(
        VOLTAGE="voltage", TIMESTAMP="timestamp"
    )
    ha_sensor.SensorStateClass = types.SimpleNamespace(MEASUREMENT="measurement")
    ha_sensor.SensorEntity = SensorEntity
    ha_sensor.SensorEntityDescription = SensorEntityDescription

    ha_mod.config_entries = ha_ce

    sys.modules["homeassistant"] = ha_mod
    sys.modules["homeassistant.const"] = ha_const
    sys.modules["homeassistant.core"] = ha_core
    sys.modules["homeassistant.exceptions"] = ha_exc
    sys.modules["homeassistant.config_entries"] = ha_ce
    sys.modules["homeassistant.helpers"] = ha_helpers
    sys.modules["homeassistant.helpers.update_coordinator"] = ha_coord
    sys.modules["homeassistant.helpers.typing"] = ha_typing
    sys.modules["homeassistant.helpers.device_registry"] = ha_dr
    sys.modules["homeassistant.helpers.entity_platform"] = ha_ep
    sys.modules["homeassistant.components"] = ha_comp
    sys.modules["homeassistant.components.diagnostics"] = ha_diag
    sys.modules["homeassistant.components.binary_sensor"] = ha_bs
    sys.modules["homeassistant.components.sensor"] = ha_sensor

    pkg = types.ModuleType("fsk_armme")
    pkg.__path__ = [str(COMPONENT_PATH)]
    sys.modules["fsk_armme"] = pkg


_install_stubs()

import requests  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.exceptions import ConfigEntryAuthFailed  # noqa: E402
from homeassistant.helpers.update_coordinator import UpdateFailed  # noqa: E402
from pyfskelec.client import ArmMEAuthError, DeviceSummary  # noqa: E402
from pyfskelec.models import (  # noqa: E402
    ComStatus,
    DeviceCapability,
    DeviceProperties,
    OperationResult,
    PartitionStatus,
)

init_mod = importlib.import_module("fsk_armme.__init__")
sys.modules["fsk_armme"].ArmmeConfigEntry = init_mod.ArmmeConfigEntry
sys.modules["fsk_armme"].ArmmeRuntimeData = init_mod.ArmmeRuntimeData

const = importlib.import_module("fsk_armme.const")
api_mod = importlib.import_module("fsk_armme.api")
coord_mod = importlib.import_module("fsk_armme.coordinator")
diag_mod = importlib.import_module("fsk_armme.diagnostics")
bs_mod = importlib.import_module("fsk_armme.binary_sensor")
sensor_mod = importlib.import_module("fsk_armme.sensor")
cf_mod = importlib.import_module("fsk_armme.config_flow")


def _make_api() -> api_mod.ArmmeApi:
    hass = HomeAssistant()
    api = api_mod.ArmmeApi(
        hass,
        username="user@example.com",
        password="secret",
        panel_code="1234",
        device_id=101,
    )
    api._device = DeviceSummary(device_id=101, device_type_id=1, version_com="1.0")
    api._properties = DeviceProperties(
        names=types.SimpleNamespace(
            zone_names={"1": "Front Door", "2": "Kitchen"},
            partition_names={"1": "Home", "2": "Garage"},
        ),
        ss1=75.0,
        ss2=None,
    )
    api._capability = DeviceCapability(zones=2, partitions=1, com_status=True)
    return api


class TestReliabilityAndEnhancements(unittest.IsolatedAsyncioTestCase):
    def test_constants(self) -> None:
        self.assertEqual(const.DEFAULT_REQUEST_TIMEOUT, 30.0)
        self.assertEqual(const.CLOSE_CONNECTION_TIMEOUT, 6.0)
        self.assertEqual(const.RETRY_BACKOFF_SECONDS, 1.5)
        self.assertEqual(const.MAX_CONSECUTIVE_FAILURES, 3)
        self.assertEqual(const.OUTAGE_UPDATE_INTERVAL, timedelta(minutes=2))

    def test_refresh_auth_error_falls_back_to_login_password(self) -> None:
        api = _make_api()
        api._client._token = types.SimpleNamespace(
            access_token="old", refresh_token="expired_7d"
        )
        api._client._exp_ts = time.time() - 10
        api._client.refresh_behavior = lambda: (_ for _ in ()).throw(
            ArmMEAuthError("refresh token expired")
        )
        api._ensure_authenticated_sync()
        self.assertEqual(api._client.refresh_calls, 1)
        self.assertEqual(api._client.login_calls, 1)

    async def test_refresh_and_password_both_fail_raises_config_entry_auth_failed(
        self,
    ) -> None:
        api = _make_api()
        api._client._token = types.SimpleNamespace(
            access_token="old", refresh_token="expired_7d"
        )
        api._client._exp_ts = time.time() - 10
        api._client.refresh_behavior = lambda: (_ for _ in ()).throw(
            ArmMEAuthError("refresh expired")
        )
        api._client.login_behavior = lambda u, p: (_ for _ in ()).throw(
            ArmMEAuthError("invalid password")
        )
        coordinator = coord_mod.ArmmeDataUpdateCoordinator(
            api._hass,
            api=api,
            partition=1,
            update_interval=timedelta(seconds=30),
        )
        with self.assertRaises(ConfigEntryAuthFailed):
            await coordinator._async_update_data()
        self.assertEqual(api._client.login_calls, 1)

    def test_timeout_resets_pool_and_retries_with_backoff_and_short_close_timeout(
        self,
    ) -> None:
        api = _make_api()
        api._client._token = types.SimpleNamespace(access_token="ok", refresh_token="rt")
        api._client._exp_ts = time.time() + 3600

        start_calls = 0
        close_timeouts: list[float] = []

        def start_session(device, code):
            nonlocal start_calls
            start_calls += 1
            if start_calls == 1:
                raise requests.Timeout("read timed out")
            return "sess-ok", types.SimpleNamespace(
                ss1=85.0, ss2=None, version_number="2.0"
            )

        def close_connection(device_id):
            close_timeouts.append(api._client.timeout)
            if len(close_timeouts) == 1:
                raise requests.Timeout("close timed out")

        api._client.start_session = start_session
        api._client.partition_status_all = MagicMock(return_value=[PartitionStatus()])
        api._client.zone_status = MagicMock(
            return_value=[types.SimpleNamespace(is_active=True, bypassed=False)]
        )
        api._client.get_com_status = MagicMock(return_value=ComStatus())
        api._client.close_connection = close_connection

        with patch.object(api_mod.time, "sleep") as mock_sleep:
            state = api._fetch_state_sync(1)

        self.assertEqual(state.session_id, "sess-ok")
        self.assertEqual(start_calls, 2)
        mock_sleep.assert_called_once_with(1.5)
        self.assertEqual(close_timeouts, [6.0, 6.0])
        self.assertEqual(api._client.timeout, 30.0)
        self.assertGreaterEqual(api._client.s.close_calls, 2)

    async def test_outage_backoff_and_recovery(self) -> None:
        api = _make_api()
        coordinator = coord_mod.ArmmeDataUpdateCoordinator(
            api._hass,
            api=api,
            partition=1,
            update_interval=timedelta(seconds=30),
        )
        good_state = api_mod.ArmmeSystemState(
            partitions=[PartitionStatus()],
            zones=[],
            com_status=ComStatus(),
            signal_sim1=80.0,
            signal_sim2=None,
            session_id="s1",
        )
        coordinator.data = good_state

        async def fail_fetch(*, partition):
            raise api_mod.ArmmeApiError("transient timeout")

        api.async_fetch_state = fail_fetch

        self.assertIs(await coordinator._async_update_data(), good_state)
        self.assertIs(await coordinator._async_update_data(), good_state)
        self.assertFalse(coordinator.outage_backoff_active)

        with self.assertRaises(UpdateFailed):
            await coordinator._async_update_data()
        self.assertTrue(coordinator.outage_backoff_active)
        self.assertEqual(coordinator.update_interval, const.OUTAGE_UPDATE_INTERVAL)

        coordinator.async_apply_state(good_state)
        self.assertFalse(coordinator.outage_backoff_active)
        self.assertEqual(coordinator.update_interval, timedelta(seconds=30))
        self.assertEqual(coordinator.consecutive_failures, 0)
        self.assertIsNotNone(coordinator.last_successful_update)

    async def test_command_priority_skips_poll_without_counting_failure(self) -> None:
        api = _make_api()
        api._pending_commands = 1
        coordinator = coord_mod.ArmmeDataUpdateCoordinator(
            api._hass,
            api=api,
            partition=1,
            update_interval=timedelta(seconds=30),
        )
        good_state = api_mod.ArmmeSystemState(
            partitions=[PartitionStatus()],
            zones=[],
            com_status=ComStatus(),
            signal_sim1=80.0,
            signal_sim2=None,
            session_id="s1",
        )
        coordinator.data = good_state

        result = await coordinator._async_update_data()
        self.assertIs(result, good_state)
        self.assertEqual(coordinator.consecutive_failures, 0)

    async def test_command_reuses_single_session_for_state_refresh(self) -> None:
        api = _make_api()
        api._client._token = types.SimpleNamespace(access_token="ok", refresh_token="rt")
        api._client._exp_ts = time.time() + 3600

        api._client.start_session = MagicMock(
            return_value=(
                "sess-cmd",
                types.SimpleNamespace(ss1=88.0, ss2=None, version_number="2.1"),
            )
        )
        api._client.stay_arm = MagicMock(return_value=OperationResult(succeeded=True))
        api._client.partition_status_all = MagicMock(
            return_value=[PartitionStatus(stay_armed1=True)]
        )
        api._client.zone_status = MagicMock(
            return_value=[types.SimpleNamespace(is_active=False, bypassed=True)]
        )
        api._client.get_com_status = MagicMock(return_value=ComStatus())
        api._client.close_connection = MagicMock()

        state = await api.async_arm_stay(
            partition=1, panel_code="1234", refresh_partition=1
        )
        self.assertIsNotNone(state)
        self.assertTrue(state.partitions[0].stay_armed1)
        self.assertEqual(api._client.start_session.call_count, 1)
        self.assertEqual(api._client.close_connection.call_count, 1)

    def test_multi_partition_zone_polling(self) -> None:
        api = _make_api()
        api._client._token = types.SimpleNamespace(access_token="ok", refresh_token="rt")
        api._client._exp_ts = time.time() + 3600
        api._client.start_session = MagicMock(
            return_value=(
                "sess-mp",
                types.SimpleNamespace(ss1=80.0, ss2=None, version_number="2.0"),
            )
        )
        api._client.partition_status_all = MagicMock(
            return_value=[PartitionStatus(), PartitionStatus()]
        )
        api._client.zone_status = MagicMock(
            side_effect=[
                [types.SimpleNamespace(is_active=True, bypassed=False)],
                [types.SimpleNamespace(is_active=False, bypassed=True)],
            ]
        )
        api._client.get_com_status = MagicMock(return_value=ComStatus())
        api._client.close_connection = MagicMock()

        state = api._fetch_state_sync(1)
        self.assertIn(1, state.zones_by_partition)
        self.assertIn(2, state.zones_by_partition)
        self.assertTrue(state.zones_by_partition[1][0].is_active)
        self.assertTrue(state.zones_by_partition[2][0].bypassed)

    async def test_lock_timeout_and_non_blocking_shutdown(self) -> None:
        api = _make_api()
        await api._lock.acquire()
        try:
            with patch.object(api_mod, "LOCK_ACQUIRE_TIMEOUT", 0.05):
                t0 = time.monotonic()
                with self.assertRaises(api_mod.ArmmeApiError):
                    await api.async_fetch_state(partition=1)
                self.assertLess(time.monotonic() - t0, 0.5)

            t0 = time.monotonic()
            await api.async_shutdown()
            self.assertLess(time.monotonic() - t0, 0.5)
            self.assertTrue(api._shutdown)
            self.assertEqual(api._client.s.close_calls, 1)
        finally:
            api._lock.release()

    def test_reauth_trigger_and_options_flow(self) -> None:
        api = _make_api()
        entry = MagicMock()
        coordinator = coord_mod.ArmmeDataUpdateCoordinator(
            api._hass,
            api=api,
            partition=1,
            update_interval=timedelta(seconds=30),
            config_entry=entry,
        )
        coordinator.async_trigger_reauth()
        entry.async_start_reauth.assert_called_once_with(api._hass)

        flow = cf_mod.ArmmeConfigFlow.async_get_options_flow(entry)
        self.assertIsInstance(flow, cf_mod.ArmmeOptionsFlow)

    async def test_diagnostics_redacts_secrets(self) -> None:
        api = _make_api()
        coordinator = coord_mod.ArmmeDataUpdateCoordinator(
            api._hass,
            api=api,
            partition=1,
            update_interval=timedelta(seconds=30),
        )
        coordinator.data = api_mod.ArmmeSystemState(
            partitions=[PartitionStatus()],
            zones=[api_mod.ArmmeZoneState(1, "Front Door", False, True)],
            com_status=ComStatus(inputs=[True], outputs=[False]),
            signal_sim1=80.0,
            signal_sim2=None,
            session_id="secret-sess-id",
            zones_by_partition={
                1: [api_mod.ArmmeZoneState(1, "Front Door", False, True)]
            },
        )
        entry = types.SimpleNamespace(
            title="Home Alarm",
            data={
                "username": "me@example.com",
                "password": "my-password",
                "panel_code": "9999",
                "device_serial": "SER123",
            },
            options={"partition": 1, "update_interval": 30},
            runtime_data=init_mod.ArmmeRuntimeData(api=api, coordinator=coordinator),
        )
        diag = await diag_mod.async_get_config_entry_diagnostics(api._hass, entry)
        self.assertEqual(diag["entry"]["data"]["username"], "**REDACTED**")
        self.assertEqual(diag["entry"]["data"]["password"], "**REDACTED**")
        self.assertEqual(diag["entry"]["data"]["panel_code"], "**REDACTED**")
        self.assertEqual(diag["device"]["serial_no"], "**REDACTED**")
        self.assertEqual(diag["state"]["session_id"], "**REDACTED**")
        self.assertEqual(diag["state"]["com_status"]["inputs_count"], 1)

    def test_zone_bypass_attribute_com_io_and_health_sensors(self) -> None:
        api = _make_api()
        coordinator = coord_mod.ArmmeDataUpdateCoordinator(
            api._hass,
            api=api,
            partition=1,
            update_interval=timedelta(seconds=30),
        )
        coordinator.data = api_mod.ArmmeSystemState(
            partitions=[PartitionStatus()],
            zones=[api_mod.ArmmeZoneState(1, "Front Door", True, True)],
            com_status=ComStatus(inputs=[True, False], outputs=[1]),
            signal_sim1=80.0,
            signal_sim2=None,
            session_id="s1",
        )

        zone_sensor = bs_mod.ArmmeBinarySensor(
            coordinator=coordinator,
            api=api,
            description=bs_mod.ZONE_SENSOR_DESCRIPTION,
            index=1,
            display_name="Front Door",
        )
        self.assertTrue(zone_sensor.is_on)
        self.assertEqual(
            zone_sensor.extra_state_attributes,
            {"zone_number": 1, "bypassed": True},
        )

        io_sensors = list(bs_mod._build_com_io_sensors(coordinator, api))
        self.assertEqual(len(io_sensors), 3)
        self.assertTrue(io_sensors[0].is_on)
        self.assertFalse(io_sensors[1].is_on)
        self.assertTrue(io_sensors[2].is_on)

        coordinator.last_update_success = False
        coordinator._consecutive_failures = 3
        cf_desc = next(
            d for d in sensor_mod.SENSOR_DESCRIPTIONS if d.key == "consecutive_failures"
        )
        cf_sensor = sensor_mod.ArmmeSensor(
            coordinator=coordinator, api=api, description=cf_desc
        )
        self.assertTrue(cf_sensor.available)
        self.assertEqual(cf_sensor.native_value, 3)


if __name__ == "__main__":
    unittest.main()
