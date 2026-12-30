"""Unit tests for YumShare Dual-Hopper (D4SH) support in home-assistant-petkit."""
from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import AsyncMock

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPONENT_DIR = REPO_ROOT / "custom_components" / "petkit"


def _install_ha_stubs() -> None:
    """Install lightweight stubs when HA / aiohttp / tzlocal are not installed."""
    if "aiohttp" not in sys.modules:
        try:
            import aiohttp  # noqa: F401
        except ImportError:
            aio = types.ModuleType("aiohttp")
            aio.ClientResponse = object  # type: ignore[attr-defined]
            aio.ClientSession = object  # type: ignore[attr-defined]
            aio_exc = types.ModuleType("aiohttp.client_exceptions")
            aio_exc.ClientConnectionError = ConnectionError  # type: ignore[attr-defined]
            sys.modules["aiohttp"] = aio
            sys.modules["aiohttp.client_exceptions"] = aio_exc

    if "tzlocal" not in sys.modules:
        try:
            import tzlocal  # noqa: F401
        except ImportError:
            tz = types.ModuleType("tzlocal")
            tz.get_localzone_name = lambda: "UTC"  # type: ignore[attr-defined]
            sys.modules["tzlocal"] = tz

    if "homeassistant" in sys.modules:
        return

    def _pkg(name: str) -> types.ModuleType:
        mod = types.ModuleType(name)
        mod.__path__ = []  # type: ignore[attr-defined]
        sys.modules[name] = mod
        return mod

    _pkg("homeassistant")
    _pkg("homeassistant.components")
    _pkg("homeassistant.helpers")
    _pkg("homeassistant.util")

    const = _pkg("homeassistant.const")

    class Platform:
        BINARY_SENSOR = "binary_sensor"
        BUTTON = "button"
        FAN = "fan"
        NUMBER = "number"
        SELECT = "select"
        SENSOR = "sensor"
        SWITCH = "switch"
        TEXT = "text"

    const.Platform = Platform
    const.CONF_EMAIL = "email"
    const.CONF_PASSWORD = "password"
    const.PERCENTAGE = "%"
    const.SIGNAL_STRENGTH_DECIBELS_MILLIWATT = "dBm"

    class UnitOfTime:
        DAYS = "d"
        SECONDS = "s"

    class UnitOfMass:
        GRAMS = "g"
        KILOGRAMS = "kg"
        POUNDS = "lb"

    class UnitOfEnergy:
        KILO_WATT_HOUR = "kWh"

    class UnitOfTemperature:
        CELSIUS = "°C"

    class UnitOfVolume:
        LITERS = "L"

    const.UnitOfTime = UnitOfTime
    const.UnitOfMass = UnitOfMass
    const.UnitOfEnergy = UnitOfEnergy
    const.UnitOfTemperature = UnitOfTemperature
    const.UnitOfVolume = UnitOfVolume

    config_entries = _pkg("homeassistant.config_entries")
    config_entries.ConfigEntry = object

    core = _pkg("homeassistant.core")
    core.HomeAssistant = object
    core.callback = lambda fn: fn

    exceptions = _pkg("homeassistant.exceptions")
    exceptions.ConfigEntryAuthFailed = Exception
    exceptions.HomeAssistantError = Exception

    entity = _pkg("homeassistant.helpers.entity")

    class EntityCategory:
        CONFIG = "config"
        DIAGNOSTIC = "diagnostic"

    entity.EntityCategory = EntityCategory

    entity_platform = _pkg("homeassistant.helpers.entity_platform")
    entity_platform.AddEntitiesCallback = object

    aiohttp_client = _pkg("homeassistant.helpers.aiohttp_client")
    aiohttp_client.async_get_clientsession = lambda hass: None

    dr = _pkg("homeassistant.helpers.device_registry")
    dr.CONNECTION_NETWORK_MAC = "mac"
    dr.DeviceEntry = object

    def format_mac(mac: str) -> str:
        clean = mac.replace(":", "").replace("-", "").lower()
        return ":".join(clean[i : i + 2] for i in range(0, 12, 2))

    dr.format_mac = format_mac

    uc = _pkg("homeassistant.helpers.update_coordinator")

    class CoordinatorEntity:
        def __init__(self, coordinator):
            self.coordinator = coordinator

        def async_write_ha_state(self):
            pass

    class DataUpdateCoordinator:
        def __init__(self, hass, logger, name, update_interval):
            self.hass = hass
            self.logger = logger
            self.name = name
            self.update_interval = update_interval

    uc.CoordinatorEntity = CoordinatorEntity
    uc.DataUpdateCoordinator = DataUpdateCoordinator
    uc.UpdateFailed = Exception

    unit_system = _pkg("homeassistant.util.unit_system")
    unit_system.METRIC_SYSTEM = object()
    unit_system.US_CUSTOMARY_SYSTEM = object()

    bs = _pkg("homeassistant.components.binary_sensor")

    class BinarySensorDeviceClass:
        PROBLEM = "problem"
        BATTERY_CHARGING = "battery_charging"

    bs.BinarySensorDeviceClass = BinarySensorDeviceClass
    bs.BinarySensorEntity = type("BinarySensorEntity", (), {})

    btn = _pkg("homeassistant.components.button")
    btn.ButtonEntity = type("ButtonEntity", (), {})

    num = _pkg("homeassistant.components.number")

    class NumberDeviceClass:
        WEIGHT = "weight"
        DURATION = "duration"

    class NumberMode:
        SLIDER = "slider"
        BOX = "box"

    num.NumberDeviceClass = NumberDeviceClass
    num.NumberMode = NumberMode
    num.NumberEntity = type("NumberEntity", (), {})

    sel = _pkg("homeassistant.components.select")
    sel.SelectEntity = type("SelectEntity", (), {})

    sen = _pkg("homeassistant.components.sensor")

    class SensorDeviceClass:
        SIGNAL_STRENGTH = "signal_strength"
        TIMESTAMP = "timestamp"
        ENERGY = "energy"
        WEIGHT = "weight"
        DURATION = "duration"
        HUMIDITY = "humidity"
        TEMPERATURE = "temperature"

    class SensorStateClass:
        MEASUREMENT = "measurement"
        TOTAL_INCREASING = "total_increasing"

    sen.SensorDeviceClass = SensorDeviceClass
    sen.SensorStateClass = SensorStateClass
    sen.SensorEntity = type("SensorEntity", (), {})
    sen.RestoreSensor = type("RestoreSensor", (), {})

    sw = _pkg("homeassistant.components.switch")
    sw.SwitchEntity = type("SwitchEntity", (), {})

    txt = _pkg("homeassistant.components.text")
    txt.TextEntity = type("TextEntity", (), {})


def _make_d4sh_detail(mac: str = "02aabbccddee") -> dict:
    return {
        "id": 900009999,
        "name": "YumShare Dual-Hopper",
        "mac": mac,
        "firmware": "733",
        "hardware": 1,
        "sn": "20252220DA0000",
        "settings": {
            "bucketName1": "Hopper 1",
            "bucketName2": "Hopper 2",
            "camera": 1,
            "eatDetection": 1,
            "feedSound": 1,
            "foodWarn": 0,
            "lightMode": 1,
            "manualLock": 0,
            "microphone": 0,
            "moveDetection": 0,
            "night": 1,
            "petDetection": 1,
            "selectedSound": -1,
            "soundEnable": 1,
            "surplusControl": 1,
            "systemSoundEnable": 0,
            "volume": 5,
        },
        "state": {
            "batteryPower": 4,
            "batteryStatus": 0,
            "cameraStatus": 1,
            "desiccantLeftDays": 29,
            "door": 1,
            "eating": 1,
            "feeding": 0,
            "food1": 2,
            "food2": 0,
            "pim": 1,
            "wifi": {"bssid": mac, "rsq": -50, "ssid": "home-wifi"},
            "feedState": {
                "addAmountTotal1": 1,
                "addAmountTotal2": 2,
                "eatAvg": 180,
                "eatCount": 4,
                "eatTimes": [1000, 2000, 3000, 4000],
                "feedTimes": {"18000": 1, "25200": 3},
                "planAmountTotal1": 4,
                "planAmountTotal2": 6,
                "planRealAmountTotal1": 2,
                "planRealAmountTotal2": 3,
                "realAmountTotal1": 3,
                "realAmountTotal2": 5,
                "times": 4,
            },
        },
    }


class TestD4SHSupport(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _install_ha_stubs()
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))

    def test_json_files_valid(self) -> None:
        for rel in ("manifest.json", "strings.json", "translations/en.json"):
            data = json.loads((COMPONENT_DIR / rel).read_text(encoding="utf-8"))
            self.assertIsInstance(data, dict)

    def test_client_d4sh_discovery_and_commands(self) -> None:
        from custom_components.petkit.petkit_client import ExtendedPetKitClient

        client = ExtendedPetKitClient(
            username="user@example.com",
            password="secret",
            session=object(),
            region="United States",
            timezone="America/New_York",
        )
        client.base_url = "https://api.petkt.com/latest/"
        client.token = "tok"
        client.user_id = "123"

        d4sh_detail = _make_d4sh_detail()
        calls: list[tuple[str, dict]] = []

        async def fake_post(url: str, headers: dict, data: dict) -> dict:
            calls.append((url, data))
            if url.endswith("d4sh/device_detail"):
                return {"result": d4sh_detail}
            if url.endswith("d4sh/soundList"):
                return {"result": [{"id": 10, "name": "Dinner Time"}]}
            if url.endswith("user/details2"):
                return {"result": {"user": {"dogs": []}}}
            if url.endswith("d4sh/saveDailyFeed"):
                return {"result": {"id": "manual-feed-42"}}
            return {"result": "success"}

        client.get_device_rosters = AsyncMock(
            return_value={
                1: {
                    "result": {
                        "hasRelay": False,
                        "devices": [{"id": 900009999, "type": "D4SH"}],
                    }
                }
            }
        )
        client._post = fake_post  # type: ignore[method-assign]

        async def run() -> None:
            petkit_data = await client.get_petkit_data()
            self.assertIn(900009999, petkit_data.feeders)
            feeder = petkit_data.feeders[900009999]
            self.assertEqual(feeder.type, "d4sh")
            self.assertEqual(feeder.data["mac"], "02aabbccddee")
            self.assertEqual(feeder.sound_list, {-1: "Default", 10: "Dinner Time"})

            await client.dual_hopper_manual_feeding(feeder, 1, 2)
            self.assertEqual(feeder.last_manual_feed_id, "manual-feed-42")

            await client.cancel_manual_feed(feeder)
            self.assertIsNone(feeder.last_manual_feed_id)

            await client.food_replenished(feeder)
            await client.update_feeder_settings(feeder, "camera", 0)

        asyncio.run(run())

        urls = [u for u, _ in calls]
        self.assertIn("https://api.petkt.com/latest/d4sh/device_detail", urls)
        self.assertIn("https://api.petkt.com/latest/d4sh/soundList", urls)
        self.assertIn("https://api.petkt.com/latest/d4sh/saveDailyFeed", urls)
        self.assertIn("https://api.petkt.com/latest/d4sh/cancelRealtimeFeed", urls)
        self.assertIn("https://api.petkt.com/latest/d4sh/added", urls)
        self.assertIn("https://api.petkt.com/latest/d4sh/updateSettings", urls)

    def test_all_platforms_create_d4sh_entities(self) -> None:
        from petkitaio.model import Feeder, PetKitData

        from custom_components.petkit.const import DOMAIN, PETKIT_COORDINATOR

        feeder = Feeder(
            id=900009999,
            data=_make_d4sh_detail(),
            type="d4sh",
            sound_list={-1: "Default", 10: "Dinner Time"},
        )
        petkit_data = PetKitData(
            user_id="123",
            feeders={900009999: feeder},
            litter_boxes={},
            water_fountains={},
            pets={},
            purifiers={},
        )

        coordinator = types.SimpleNamespace(
            data=petkit_data,
            client=types.SimpleNamespace(
                use_ble_relay=False,
                update_feeder_settings=AsyncMock(),
                dual_hopper_manual_feeding=AsyncMock(),
                cancel_manual_feed=AsyncMock(),
                reset_feeder_desiccant=AsyncMock(),
                food_replenished=AsyncMock(),
            ),
            async_request_refresh=AsyncMock(),
        )
        hass = types.SimpleNamespace(
            data={DOMAIN: {"entry1": {PETKIT_COORDINATOR: coordinator}}}
        )
        entry = types.SimpleNamespace(entry_id="entry1")

        platform_entities: dict[str, list] = {}

        async def setup_all() -> None:
            for plat in (
                "binary_sensor",
                "button",
                "number",
                "select",
                "sensor",
                "switch",
                "text",
            ):
                mod = importlib.import_module(f"custom_components.petkit.{plat}")
                collected: list = []
                await mod.async_setup_entry(hass, entry, collected.extend)
                platform_entities[plat] = collected

        asyncio.run(setup_all())

        # Binary sensors
        bs_by_key = {e.translation_key: e for e in platform_entities["binary_sensor"]}
        self.assertEqual(
            set(bs_by_key),
            {
                "battery_installed",
                "food_level_hopper_one",
                "food_level_hopper_two",
                "eating",
                "feeding",
                "camera_status",
            },
        )
        self.assertTrue(bs_by_key["battery_installed"].is_on)
        self.assertFalse(bs_by_key["food_level_hopper_one"].is_on)
        self.assertTrue(bs_by_key["food_level_hopper_two"].is_on)
        self.assertTrue(bs_by_key["eating"].is_on)
        self.assertFalse(bs_by_key["feeding"].is_on)
        self.assertTrue(bs_by_key["camera_status"].is_on)

        # Buttons
        btn_by_key = {e.translation_key: e for e in platform_entities["button"]}
        self.assertEqual(
            set(btn_by_key),
            {"reset_desiccant", "cancel_manual_feed", "food_replenished"},
        )

        # Numbers
        num_by_key = {e.translation_key: e for e in platform_entities["number"]}
        self.assertEqual(set(num_by_key), {"volume"})
        self.assertEqual(num_by_key["volume"].native_value, 5)

        # Selects
        sel_by_key = {e.translation_key: e for e in platform_entities["select"]}
        self.assertEqual(set(sel_by_key), {"sound"})
        self.assertEqual(sel_by_key["sound"].current_option, "Default")
        self.assertEqual(sel_by_key["sound"].options, ["Default", "Dinner Time"])

        # Sensors (including MAC device registry connection)
        sen_by_key = {e.translation_key: e for e in platform_entities["sensor"]}
        self.assertEqual(sen_by_key["feeder_status"].native_value, "normal")
        self.assertEqual(
            sen_by_key["feeder_status"].device_info["connections"],
            {("mac", "02:aa:bb:cc:dd:ee")},
        )
        self.assertEqual(
            sen_by_key["feeder_status"].device_info["model"], "YumShare Dual-Hopper"
        )
        self.assertEqual(sen_by_key["times_eaten"].native_value, 4)
        self.assertEqual(sen_by_key["times_dispensed"].native_value, 4)
        self.assertEqual(sen_by_key["avg_eating_time"].native_value, 180)
        self.assertEqual(sen_by_key["dispensed_hopp_one"].native_value, 3)
        self.assertEqual(sen_by_key["dispensed_hopp_two"].native_value, 5)
        self.assertIn("guardian_status", sen_by_key)
        self.assertEqual(sen_by_key["guardian_status"].native_value, "unknown")
        self.assertIn("eating_pet", sen_by_key)
        self.assertEqual(sen_by_key["eating_pet"].native_value, "none")

        # Switches
        sw_by_key = {e.translation_key: e for e in platform_entities["switch"]}
        self.assertEqual(
            set(sw_by_key),
            {
                "indicator_light",
                "child_lock",
                "food_shortage_alarm",
                "dispense_tone",
                "voice_with_dispense",
                "surplus_control",
                "system_notification_sound",
                "camera",
                "night_vision",
                "microphone",
                "eat_detection",
                "pet_detection",
                "move_detection",
            },
        )
        self.assertTrue(sw_by_key["dispense_tone"].is_on)
        self.assertTrue(sw_by_key["camera"].is_on)
        self.assertTrue(sw_by_key["night_vision"].is_on)
        self.assertFalse(sw_by_key["microphone"].is_on)
        asyncio.run(sw_by_key["camera"].async_turn_off())
        coordinator.client.update_feeder_settings.assert_awaited_with(
            feeder, "camera", 0
        )

        # Text
        txt_by_key = {e.translation_key: e for e in platform_entities["text"]}
        self.assertEqual(set(txt_by_key), {"manual_feed"})
        asyncio.run(txt_by_key["manual_feed"].async_set_value("1,2"))
        coordinator.client.dual_hopper_manual_feeding.assert_awaited_once_with(
            feeder, 1, 2
        )

    def test_guardian_config_from_options(self) -> None:
        from custom_components.petkit.coordinator import guardian_config_from_options

        config = guardian_config_from_options(
            {
                "guardian_enabled": True,
                "guardian_allowed_pet_names": ["Milo"],
                "guardian_ignored_pet_names": ["Luna"],
                "guardian_allowed_pet_ids": "1, 2",
                "guardian_amount1": 2,
                "guardian_amount2": 3,
            }
        )
        self.assertTrue(config.enabled)
        self.assertEqual(config.allowed_pet_names, {"Milo"})
        self.assertEqual(config.ignored_pet_names, {"Luna"})
        self.assertEqual(config.allowed_pet_ids, {"1", "2"})
        self.assertEqual((config.amount1, config.amount2), (2, 3))

    def test_guardian_coordinator_feeds_and_dedupes(self) -> None:
        from petkitaio.model import Feeder, PetKitData

        from custom_components.petkit.coordinator import (
            PetKitDataUpdateCoordinator,
        )

        coord = object.__new__(PetKitDataUpdateCoordinator)
        coord.guardian_state = {}
        coord._last_fed_at = {}
        coord._last_fed_event = {}
        coord.entry = types.SimpleNamespace(
            options={
                "guardian_enabled": True,
                "guardian_allowed_pet_names": ["Milo"],
                "guardian_ignored_pet_names": ["Luna"],
                "guardian_cooldown": 0,
            }
        )
        detail = _make_d4sh_detail()
        detail["state"]["food1"] = 0
        detail["state"]["food2"] = 0
        feeder = Feeder(id=7, data=detail, type="d4sh", sound_list={-1: "Default"})
        coord.data = PetKitData(
            user_id="1",
            feeders={7: feeder},
            litter_boxes={},
            water_fountains={},
            pets={},
            purifiers={},
        )
        record = {
            "eat": [
                {
                    "items": [
                        {
                            "eventId": "e1",
                            "petId": "10",
                            "petName": "Milo",
                            "eatStartTime": 1000,
                        }
                    ]
                }
            ]
        }
        coord.client = types.SimpleNamespace(
            get_d4sh_device_record=AsyncMock(return_value=record),
            dual_hopper_manual_feeding=AsyncMock(),
            async_request_refresh=AsyncMock(),
        )

        asyncio.run(coord._async_refresh_guardian(coord.data))
        self.assertTrue(coord.guardian_state[7]["decision"].should_feed)
        coord.client.dual_hopper_manual_feeding.assert_awaited_once_with(feeder, 1, 1)

        # A second poll for the same event must not dispense again.
        asyncio.run(coord._async_refresh_guardian(coord.data))
        self.assertEqual(coord.client.dual_hopper_manual_feeding.await_count, 1)

    def test_guardian_coordinator_skips_ignored_pet(self) -> None:
        from petkitaio.model import Feeder, PetKitData

        from custom_components.petkit.coordinator import (
            PetKitDataUpdateCoordinator,
        )

        coord = object.__new__(PetKitDataUpdateCoordinator)
        coord.guardian_state = {}
        coord._last_fed_at = {}
        coord._last_fed_event = {}
        coord.entry = types.SimpleNamespace(
            options={
                "guardian_enabled": True,
                "guardian_ignored_pet_names": ["Luna"],
                "guardian_cooldown": 0,
            }
        )
        detail = _make_d4sh_detail()
        detail["state"]["food1"] = 0
        detail["state"]["food2"] = 0
        feeder = Feeder(id=8, data=detail, type="d4sh", sound_list={-1: "Default"})
        coord.data = PetKitData(
            user_id="1",
            feeders={8: feeder},
            litter_boxes={},
            water_fountains={},
            pets={},
            purifiers={},
        )
        record = {
            "eat": [
                {
                    "items": [
                        {
                            "eventId": "e2",
                            "petId": "11",
                            "petName": "Luna",
                            "eatStartTime": 1000,
                        }
                    ]
                }
            ]
        }
        coord.client = types.SimpleNamespace(
            get_d4sh_device_record=AsyncMock(return_value=record),
            dual_hopper_manual_feeding=AsyncMock(),
            async_request_refresh=AsyncMock(),
        )

        asyncio.run(coord._async_refresh_guardian(coord.data))
        self.assertEqual(
            coord.guardian_state[8]["decision"].reason, "pet_ignored"
        )
        coord.client.dual_hopper_manual_feeding.assert_not_awaited()

    def test_service_registration_and_resolution(self) -> None:
        from custom_components.petkit import (
            _async_register_services,
            _resolve_coordinator,
        )
        from custom_components.petkit.const import (
            DOMAIN,
            PETKIT_COORDINATOR,
            SERVICE_D4SH_EVALUATE,
            SERVICE_D4SH_FEED_FOR_PET,
        )

        class _Services:
            def __init__(self):
                self.registered = {}

            def has_service(self, domain, service):
                return (domain, service) in self.registered

            def async_register(self, domain, service, func):
                self.registered[(domain, service)] = func

        hass = types.SimpleNamespace(services=_Services())
        coordinator = types.SimpleNamespace(
            data=types.SimpleNamespace(feeders={7: object()})
        )
        hass.data = {DOMAIN: {"entry": {PETKIT_COORDINATOR: coordinator}}}

        self.assertIs(
            _resolve_coordinator(hass, types.SimpleNamespace(data={})),
            coordinator,
        )
        self.assertIs(
            _resolve_coordinator(
                hass, types.SimpleNamespace(data={"feeder_id": "7"})
            ),
            coordinator,
        )
        with self.assertRaises(Exception):
            _resolve_coordinator(
                hass, types.SimpleNamespace(data={"feeder_id": "99"})
            )

        _async_register_services(hass)
        _async_register_services(hass)  # idempotent
        self.assertIn((DOMAIN, SERVICE_D4SH_EVALUATE), hass.services.registered)
        self.assertIn((DOMAIN, SERVICE_D4SH_FEED_FOR_PET), hass.services.registered)

