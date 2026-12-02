"""Exercise real HA discovery, REST entities and services against in-memory Cello modules."""

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import aiohttp
from homeassistant import bootstrap, loader
from homeassistant.components.cover import CoverEntityFeature
from homeassistant.components.dhcp import WatcherBase, async_index_integration_matchers
from homeassistant.components.dhcp.models import DATA_DHCP, DHCPData
from homeassistant.config_entries import ConfigEntries
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.setup import async_setup_component
from homeassistant.util.yaml import load_yaml
import voluptuous as vol
from yarl import URL


DOMAIN = "ibricks_cello"
COMPONENTS = Path(__file__).resolve().parents[1] / "custom_components"
ROOM = "14:33:5c:00:00:01"
HALL = "14:33:5c:00:00:02"
NEW = "14:33:5c:00:00:03"
FOREIGN = "14:33:5c:00:00:04"
BUTTON = "14:33:5c:00:00:05"
BLINDS = "14:33:5c:00:00:06"
THERMOSTAT = "14:33:5c:00:00:07"


@dataclass
class Module:
    """Local test firmware with the vendor's REST names and help examples."""

    mac: str
    model: str
    relays: dict[int, bool] = field(default_factory=dict)
    shutters: dict[int, dict] = field(default_factory=dict)
    dimmers: dict[int, int] = field(default_factory=dict)
    temperature: float | None = None
    current_temperature: float = 24.26
    mode: str = "cool"
    central: tuple[str, ...] = ("alloff", "allup", "alldown")
    can_set_temperature: bool = True
    thermostat_active: bool = True
    heating_on: bool = False
    firmware: str = "1.2"
    meteo: dict[int, dict] = field(default_factory=dict)

    def status(self):
        data = {
            "device_type": "CELLO", "device_subtype": self.model,
            "device_id": "iBC2G1" + self.mac.replace(":", "").upper(), "sw_version": self.firmware,
        }
        for channel, on in self.relays.items():
            data[f"relais_{channel}"] = {"text": f"Lamp {channel}", "state": "on" if on else "off"}
        for channel, level in self.dimmers.items():
            data[f"dimmer_{channel}"] = {"text": f"Dimmer {channel}", "type": "standard", "value": str(level)}
        for channel, shutter in self.shutters.items():
            data[f"shutter_{channel}"] = shutter
        for channel, reading in self.meteo.items():
            data[f"meteo_{channel}"] = reading
        if self.temperature is not None:
            data["director_0"] = {
                "text": "Heizung", "unit": "°C", "active": "1" if self.thermostat_active else "0",
                "function": self.mode, "isvalue": str(self.current_temperature),
                "setvalue": str(self.temperature), "digital_state": "on" if self.heating_on else "off",
                "mayheating": "1", "maycooling": "1",
            }
        return data

    def help(self):
        examples = []
        for ch in (0, 1):
            examples.extend(f"/rest?relais_{ch}={v}" for v in ("on", "off", "toggle"))
            examples.extend(f"/rest?dimmer_{ch}={v}" for v in (0, 50, 100))
            examples.extend(f"/rest?shutter_{ch}={v}" for v in ("up", "down", "stop", "upstop", "downstop"))
        examples.extend(f"/rest?central={v}" for v in self.central)
        examples.extend(f"/rest?director_0_function={v}" for v in ("heat", "cool"))
        if self.can_set_temperature:
            examples.append("/rest?settemp=21.5")
        return "<br>".join(examples)

    def execute(self, key, value):
        if key == "central":
            assert value in self.central
        elif key == "settemp":
            assert self.temperature is not None and self.can_set_temperature
            self.temperature = float(value)
        elif key == "director_0_function":
            assert self.temperature is not None and value in ("heat", "cool")
            self.mode = value
        else:
            control, index = key.split("_")
            channel = int(index)
            if control == "relais":
                assert channel in self.relays and value in ("on", "off")
                self.relays[channel] = value == "on"
            elif control == "dimmer":
                assert channel in self.dimmers and 0 <= int(value) <= 100
                self.dimmers[channel] = int(value)
            else:
                assert control == "shutter" and value in ("up", "down", "stop")
                self.shutters[channel]["state"] = value


def shutter(position="25.00", tilt="75.00", state="stop"):
    return {
        "active": "1", "text": "Store", "state": state, "act_pos": position, "act_lam": tilt,
        "time_up": "25.0", "time_dn": "30.0", "time_lam_open": "1.3", "time_lam_close": "1.3",
    }


class Response:
    def __init__(self, body: str, status: int = 200):
        self._body = body.encode()
        self.status = status
        self.charset = "utf-8"
        self.content_length = len(self._body)
        self.headers = {"Content-Type": "text/html; charset=utf-8"}
        self.content = self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def iter_chunked(self, size: int) -> AsyncIterator[bytes]:
        for start in range(0, len(self._body), size):
            yield self._body[start:start + size]


class IntegrationTest(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        original_connect = socket.socket.connect

        def isolated_connect(sock, address):
            if sock.family in (socket.AF_INET, socket.AF_INET6):
                self.fail("This test must not open an IP socket")
            return original_connect(sock, address)

        self.enterContext(patch.object(socket.socket, "connect", isolated_connect))
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        (Path(temp.name) / "custom_components").symlink_to(COMPONENTS)
        self.hass = hass = HomeAssistant(temp.name)
        hass.config.skip_pip = True
        loader.async_setup(hass)
        hass.config_entries = ConfigEntries(hass, {})
        await bootstrap.async_load_base_functionality(hass)
        self.addAsyncCleanup(hass.async_stop, force=True)
        # Only the DHCP cache is needed. Do not start packet or network watchers.
        hass.config.components.add("dhcp")
        manifest = json.loads((COMPONENTS / DOMAIN / "manifest.json").read_text())
        matchers = [{"domain": DOMAIN, **rule} for rule in manifest["dhcp"]]
        self.dhcp = DHCPData(async_index_integration_matchers(matchers))
        hass.data[DATA_DHCP] = self.dhcp
        self.watcher = WatcherBase(hass, self.dhcp)
        self.hosts = {}
        self.calls = []

        async def http(_session, method, url, **kwargs):
            url = URL(url)
            self.calls.append((method, url))
            self.assertEqual(method, "GET")
            if (module := self.hosts.get(url.host)) is None:
                raise aiohttp.ClientConnectionError("Simulated disconnected Cello")
            if isinstance(module, str):
                return Response(module)
            if url.path == "/help":
                self.assertFalse(url.query)
                return Response(module.help())
            self.assertEqual(url.path, "/rest")
            for key, value in url.query.items():
                module.execute(key, value)
            return Response(json.dumps(module.status()))

        self.enterContext(patch.object(aiohttp.ClientSession, "_request", http))
        session = aiohttp.ClientSession()
        self.addAsyncCleanup(session.close)
        for module in (f"custom_components.{DOMAIN}", f"custom_components.{DOMAIN}.config_flow"):
            self.enterContext(patch(f"{module}.async_get_clientsession", return_value=session))
        for domain in ("persistent_notification", "homeassistant", DOMAIN):
            self.assertTrue(await async_setup_component(hass, domain, {}), domain)
        await hass.async_start()

    def remember(self, mac, ip):
        key = mac.replace(":", "").lower()
        hostname = "ESP_" + key[-6:].upper()
        self.dhcp.address_data[key] = {"ip": ip, "hostname": hostname}
        return DhcpServiceInfo(ip=ip, macaddress=key, hostname=hostname.lower())

    async def discover(self, mac, ip):
        info = self.remember(mac, ip)
        result = await self.hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "dhcp"}, data=info
        )
        await self.hass.async_block_till_done()
        return result

    async def enable_discovery(self):
        result = await self.hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
        self.assertEqual(result["type"], "form", result)
        result = await self.hass.config_entries.flow.async_configure(result["flow_id"], {})
        self.assertEqual(result["type"], "create_entry", result)
        await self.hass.async_block_till_done(wait_background_tasks=True)

    def entities(self, mac, domain="light"):
        registry = er.async_get(self.hass)
        entry = self.hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, mac)
        if entry is None:
            return []
        return sorted(
            e.entity_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)
            if e.domain == domain
        )

    async def test_automatic_discovery_is_read_only_and_deduplicates(self):
        self.hosts["192.0.2.1"] = Module(ROOM, "2R1H", {0: True, 1: False})
        self.hosts["192.0.2.2"] = Module(HALL, "S36TX", {0: False})
        self.remember(ROOM, "192.0.2.1")
        self.remember(HALL, "192.0.2.2")
        await self.enable_discovery()
        self.assertEqual(len(self.entities(ROOM)), 2)
        self.assertEqual(len(self.entities(HALL)), 1)
        self.hosts["192.0.2.3"] = Module(NEW, "2R1H", {0: False, 1: True})
        self.watcher.async_process_client("192.0.2.3", "ESP_000003", NEW)
        await self.hass.async_block_till_done(wait_background_tasks=True)
        original_ids = self.entities(NEW)
        self.assertEqual(len(original_ids), 2)
        await self.discover(NEW, "192.0.2.3")
        self.assertEqual(self.entities(NEW), original_ids)
        self.hosts["192.0.2.4"] = "<html><title>WiFi Outlet</title></html>"
        self.hosts["192.0.2.5"] = Module(BUTTON, "S36TX", central=())
        await self.discover(FOREIGN, "192.0.2.4")
        await self.discover(BUTTON, "192.0.2.5")
        self.assertFalse(self.entities(FOREIGN))
        self.assertFalse(self.entities(BUTTON))
        self.assertIsNone(self.hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, BUTTON))
        self.assertFalse([url for _, url in self.calls if url.query])

    async def test_actions_and_ip_change_keep_registry_identity(self):
        await self.enable_discovery()
        original, moved = "192.0.2.11", "192.0.2.99"
        self.hosts[original] = Module(ROOM, "2R1H", {0: False, 1: True})
        await self.discover(ROOM, original)
        first, second = self.entities(ROOM)
        self.assertEqual(self.hass.states.get(first).state, "off")
        self.assertEqual(self.hass.states.get(second).state, "on")
        self.hosts[moved] = self.hosts.pop(original)
        self.hosts[original] = Module(NEW, "2R1H", {0: False, 1: False})
        await self.discover(ROOM, moved)
        self.assertEqual(self.entities(ROOM), [first, second])
        for entity_id, action, query in (
            (first, "turn_on", "relais_0=on"),
            (second, "turn_off", "relais_1=off"),
        ):
            await self.hass.services.async_call("light", action, {"entity_id": entity_id}, blocking=True)
            self.assertIn(("GET", URL(f"http://{moved}/rest?{query}")), self.calls)
        self.assertFalse([url for _, url in self.calls if url.host == original and url.query])
        self.assertEqual(self.hosts[moved].relays, {0: True, 1: False})

    async def test_existing_yaml_entities_are_not_duplicated(self):
        from custom_components.ibricks_cello import async_setup

        package = load_yaml(COMPONENTS.parent / "tests/fixtures/legacy_relays.yaml")
        await async_setup(self.hass, package)
        for mac, host, model in (
            (ROOM, "192.0.2.1", "2R1H"),
            (HALL, "192.0.2.2", "S36TX"),
            (NEW, "192.0.2.3", "2R1H"),
        ):
            self.hosts[host] = Module(mac, model, {0: False})
            self.remember(mac, host)
        await self.enable_discovery()
        self.assertFalse(self.entities(ROOM))
        self.assertFalse(self.entities(HALL))
        self.assertEqual(len(self.entities(NEW)), 1)
        self.assertEqual({url.host for _, url in self.calls}, {"192.0.2.3"})
        result = await self.discover(HALL, "192.0.2.2")
        self.assertEqual(result["reason"], "uses_yaml")
        # A restart with the package removed makes the same MAC eligible again.
        await async_setup(self.hass, {})
        await self.discover(HALL, "192.0.2.2")
        self.assertEqual(len(self.entities(HALL)), 1)

    async def test_registry_opt_in_precedes_any_http_request(self):
        ip = "192.0.2.1"
        self.hosts[ip] = Module(ROOM, "2R1H", {0: True, 1: False})
        result = await self.discover(ROOM, ip)
        self.assertEqual(result["reason"], "discovery_disabled")
        self.assertFalse(self.calls)
        self.assertFalse(self.entities(ROOM))
        await self.enable_discovery()
        self.assertEqual(len(self.entities(ROOM)), 2)

    async def test_yaml_reenabled_for_existing_native_entry(self):
        from custom_components.ibricks_cello import async_setup

        await self.enable_discovery()
        ip = "192.0.2.40"
        self.hosts[ip] = Module(HALL, "S36TX", {0: False})
        await self.discover(HALL, ip)
        (entity_id,) = self.entities(HALL)
        entry = self.hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, HALL)
        start = len(self.calls)
        await async_setup(self.hass, load_yaml(COMPONENTS.parent / "tests/fixtures/legacy_relays.yaml"))
        self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
        self.assertEqual(self.entities(HALL), [entity_id])
        state = self.hass.states.get(entity_id)
        self.assertTrue(state is None or state.state == "unavailable")
        self.assertEqual(len(self.calls), start)
        await async_setup(self.hass, {})
        self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
        self.assertEqual(self.entities(HALL), [entity_id])
        self.assertEqual(self.hass.states.get(entity_id).state, "off")

    def track(self, mac, ip, state="home"):
        tracker = er.async_get(self.hass).async_get_or_create(
            "device_tracker", "unifi", mac, suggested_object_id="cello_client"
        )
        self.hass.states.async_set(tracker.entity_id, state, {"mac": mac, "ip": ip})

    async def test_address_loss_reuse_and_recovery(self):
        await self.enable_discovery()
        ip = "192.0.2.20"
        module = Module(HALL, "S36TX", {0: False})
        self.hosts[ip] = module
        self.track(HALL, ip)
        await self.discover(HALL, ip)
        (entity_id,) = self.entities(HALL)
        entry = self.hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, HALL)
        coordinator = entry.runtime_data
        self.track(HALL, ip, "not_home")
        await coordinator.async_refresh()
        self.assertEqual(self.hass.states.get(entity_id).state, "unavailable")
        with self.assertRaises(HomeAssistantError):
            await coordinator.async_set_relay(0, True)
        self.track(HALL, ip)
        self.hosts[ip] = Module(NEW, "S36TX", {0: True})
        with self.assertRaises(HomeAssistantError):
            await coordinator.async_set_relay(0, False)
        self.assertFalse([url for _, url in self.calls if url.query])
        self.hosts[ip] = module
        await coordinator.async_refresh()
        self.assertEqual(self.hass.states.get(entity_id).state, "off")
        module.relays[0] = True
        await coordinator.async_refresh()
        self.assertEqual(self.hass.states.get(entity_id).state, "on")
        del self.hosts[ip]
        await coordinator.async_refresh()
        self.assertEqual(self.hass.states.get(entity_id).state, "unavailable")
        self.hosts[ip] = module
        await coordinator.async_refresh()
        self.assertEqual(self.hass.states.get(entity_id).state, "on")

    async def test_thermostat_reports_setpoint_and_accepts_supported_commands(self):
        await self.enable_discovery()
        ip = "192.0.2.31"
        module = Module(
            THERMOSTAT, "2R1H", {0: True, 1: False}, temperature=20.0,
            meteo={0: {"type": "temp", "name": "temperature1", "value": "21.5"}},
        )
        self.hosts[ip] = module
        await self.discover(THERMOSTAT, ip)
        (entity_id,) = self.entities(THERMOSTAT, "climate")
        self.assertEqual(len(self.entities(THERMOSTAT)), 2)
        registry = er.async_get(self.hass)
        (room_sensor,) = self.entities(THERMOSTAT, "sensor")
        self.assertEqual(registry.async_get(room_sensor).disabled_by, er.RegistryEntryDisabler.INTEGRATION)
        self.assertIsNone(self.hass.states.get(room_sensor))
        thermostat = registry.async_get(entity_id)
        self.assertEqual(thermostat.unique_id, THERMOSTAT.replace(":", "") + "_thermostat")
        self.assertTrue(all(registry.async_get(e).device_id == thermostat.device_id for e in self.entities(THERMOSTAT)))
        state = self.hass.states.get(entity_id)
        self.assertEqual(state.state, "cool")
        self.assertEqual(state.attributes["temperature"], 20.0)
        self.assertAlmostEqual(state.attributes["current_temperature"], module.current_temperature, delta=0.05)
        self.assertEqual(set(state.attributes["hvac_modes"]), {"heat", "cool"})
        self.assertEqual(state.attributes["min_temp"], 16)
        self.assertEqual(state.attributes["max_temp"], 28)
        self.assertEqual(state.attributes["target_temp_step"], 0.5)
        self.assertFalse([url for _, url in self.calls if url.query])

        async def call(action, **data):
            await self.hass.services.async_call(
                "climate", action, {"entity_id": entity_id, **data}, blocking=True
            )

        await call("set_temperature", temperature=21.5)
        self.assertEqual(module.temperature, 21.5)
        self.assertEqual(self.hass.states.get(entity_id).attributes["temperature"], 21.5)
        await call("set_hvac_mode", hvac_mode="heat")
        self.assertEqual(self.hass.states.get(entity_id).state, "heat")
        writes = [url.query_string for _, url in self.calls if url.query]
        self.assertEqual(writes, ["settemp=21.5", "director_0_function=heat"])
        await call("set_temperature", temperature=22.0, hvac_mode="cool")
        self.assertEqual(module.temperature, 22.0)
        self.assertEqual(self.hass.states.get(entity_id).state, "cool")
        combined_writes = [url.query_string for _, url in self.calls if url.query]
        self.assertEqual(combined_writes[len(writes):], ["director_0_function=cool", "settemp=22"])
        for value, supported in ((20.2, 20.0), (20.3, 20.5)):
            await call("set_temperature", temperature=value)
            self.assertEqual(self.hass.states.get(entity_id).attributes["temperature"], supported)
        expected_writes = combined_writes + ["settemp=20", "settemp=20.5"]
        with self.assertRaises((HomeAssistantError, vol.Invalid)):
            await call("set_temperature", temperature=28.1, hvac_mode="heat")
        for value in (15.5, 28.5):
            with self.subTest(value=value), self.assertRaises((HomeAssistantError, vol.Invalid)):
                await call("set_temperature", temperature=value)
        with self.assertRaises((HomeAssistantError, vol.Invalid)):
            await call("set_hvac_mode", hvac_mode="off")
        self.hosts[ip] = Module(NEW, "2R1H", temperature=20.0)
        with self.assertRaises(HomeAssistantError):
            await call("set_temperature", temperature=23.0)
        self.assertEqual([url.query_string for _, url in self.calls if url.query], expected_writes)

    def entry(self, mac):
        return self.hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, mac)

    def entity_id(self, mac, domain, suffix):
        return er.async_get(self.hass).async_get_entity_id(
            domain, DOMAIN, f"{mac.replace(':', '')}_{suffix}"
        )

    async def call(self, entity_id, service, **kwargs):
        await self.hass.services.async_call(
            entity_id.split(".")[0], service, {"entity_id": entity_id, **kwargs}, blocking=True
        )

    async def test_sensor_only_cello_follows_reported_measurements_by_mac_and_type(self):
        await self.enable_discovery()
        ip = "192.0.2.30"
        module = Module(NEW, "NewBase", central=(), meteo={
            0: {"type": "temp", "name": "temperature1", "value": "23.5"},
            2: {"type": "lum", "name": "luminosity", "value": "0.00"},
        })
        self.enterContext(patch.object(module, "help", return_value="<p>/rest Daten abrufen</p>"))
        self.hosts[ip] = module
        self.assertEqual((await self.discover(NEW, ip))["type"], "create_entry")
        temperature = self.entity_id(NEW, "sensor", "meteo_temperature")
        brightness = self.entity_id(NEW, "sensor", "meteo_brightness")
        self.assertEqual(set(self.entities(NEW, "sensor")), {temperature, brightness})
        coordinator = self.entry(NEW).runtime_data
        module.meteo[3] = {"type": "hum", "name": "humidity", "value": "35.75"}
        await coordinator.async_refresh()
        await self.hass.async_block_till_done()
        humidity = self.entity_id(NEW, "sensor", "meteo_humidity")
        self.assertEqual(set(self.entities(NEW, "sensor")), {temperature, brightness, humidity})
        registry = er.async_get(self.hass)
        for entity_id in (temperature, humidity, brightness):
            self.assertEqual(registry.async_get(entity_id).disabled_by, er.RegistryEntryDisabler.INTEGRATION)
            self.assertIsNone(self.hass.states.get(entity_id))

        entry_id = self.entry(NEW).entry_id
        registry.async_update_entity(temperature, disabled_by=None)
        self.assertTrue(await self.hass.config_entries.async_reload(entry_id))
        self.assertEqual(self.hass.states.get(temperature).state, "23.5")
        self.assertIsNone(self.hass.states.get(humidity))
        self.assertIsNone(self.hass.states.get(brightness))

        for entity_id in (humidity, brightness):
            registry.async_update_entity(entity_id, disabled_by=None)
        self.assertTrue(await self.hass.config_entries.async_reload(entry_id))
        coordinator = self.entry(NEW).runtime_data
        self.assertIsNone(registry.async_get(temperature).disabled_by)
        self.assertEqual(self.hass.states.get(temperature).state, "23.5")
        self.assertEqual(self.hass.states.get(temperature).attributes["unit_of_measurement"], "°C")
        self.assertEqual(self.hass.states.get(humidity).state, "35.75")
        self.assertEqual(self.hass.states.get(humidity).attributes["unit_of_measurement"], "%")
        self.assertEqual(float(self.hass.states.get(brightness).state), 0)
        self.assertNotIn("unit_of_measurement", self.hass.states.get(brightness).attributes)
        self.assertFalse(self.entities(NEW, "climate") or self.entities(NEW, "light"))
        module.meteo.pop(3)
        await coordinator.async_refresh()
        self.assertEqual(self.hass.states.get(humidity).state, "unavailable")
        module.meteo[9] = {"type": "hum", "name": "humidity", "value": "42.5"}
        await coordinator.async_refresh()
        self.assertEqual(self.hass.states.get(humidity).state, "42.5")
        self.assertEqual(len(self.entities(NEW, "sensor")), 3)
        self.assertFalse(any(url.query for _, url in self.calls))

    async def test_night_light_is_opt_in_and_supports_brightness_when_enabled(self):
        await self.enable_discovery()
        ip = "192.0.2.12"
        module = Module(NEW, "2R1H", dimmers={1: 50}, central=())
        self.hosts[ip] = module
        await self.discover(NEW, ip)
        entity_id = self.entity_id(NEW, "light", "dimmer_1")
        self.assertEqual(self.entities(NEW), [entity_id])
        registry = er.async_get(self.hass)
        self.assertEqual(registry.async_get(entity_id).disabled_by, er.RegistryEntryDisabler.INTEGRATION)
        self.assertIsNone(self.hass.states.get(entity_id))
        registry.async_update_entity(entity_id, disabled_by=None)
        self.assertTrue(await self.hass.config_entries.async_reload(self.entry(NEW).entry_id))
        self.assertEqual(self.hass.states.get(entity_id).attributes["brightness"], 128)
        await self.call(entity_id, "turn_on", brightness=1)
        self.assertEqual(module.dimmers[1], 1)
        await self.call(entity_id, "turn_on", brightness=255)
        self.assertEqual(module.dimmers[1], 100)
        await self.call(entity_id, "turn_off")
        self.assertEqual(self.hass.states.get(entity_id).state, "off")
        self.assertEqual(
            [url.query_string for _, url in self.calls if url.query],
            ["dimmer_1=1", "dimmer_1=100", "dimmer_1=0"],
        )

    async def test_rest_cover_reports_real_feedback_and_explicit_directions(self):
        await self.enable_discovery()
        ip = "192.0.2.30"
        module = Module(BLINDS, "2S", shutters={0: shutter(), 1: shutter("0.0", "50.0")})
        self.hosts[ip] = module
        await self.discover(BLINDS, ip)
        first = self.entity_id(BLINDS, "cover", "shutter_0")
        state = self.hass.states.get(first)
        self.assertEqual(state.attributes["current_position"], 25)
        self.assertEqual(state.attributes["current_tilt_position"], 75)
        self.assertFalse(state.attributes.get("assumed_state"))
        self.assertTrue(state.attributes["supported_features"] & CoverEntityFeature.SET_POSITION)
        self.assertTrue(state.attributes["supported_features"] & CoverEntityFeature.SET_TILT_POSITION)
        self.assertEqual(self.entities(BLINDS, "button"), [])
        self.assertFalse([url for _, url in self.calls if url.query])

        for service, expected_state in (("open_cover", "opening"), ("close_cover", "closing"), ("stop_cover", "open")):
            await self.call(first, service)
            self.assertEqual(self.hass.states.get(first).state, expected_state)
        self.assertEqual(
            [url.query_string for _, url in self.calls if url.query],
            ["shutter_0=up", "shutter_0=down", "shutter_0=stop"],
        )
        module.shutters[0].update(act_pos="16", act_lam="41", state="down")
        await self.entry(BLINDS).runtime_data.async_refresh()
        updated = self.hass.states.get(first)
        self.assertEqual(updated.state, "closing")
        self.assertEqual(updated.attributes["current_position"], 16)
        self.assertEqual(updated.attributes["current_tilt_position"], 41)

    async def test_cover_motion_stops_at_reported_destination_and_preserves_departures(self):
        await self.enable_discovery()
        ip = "192.0.2.30"
        module = Module(BLINDS, "2S", shutters={0: shutter()})
        self.hosts[ip] = module
        await self.discover(BLINDS, ip)
        cover = self.entity_id(BLINDS, "cover", "shutter_0")
        coordinator = self.entry(BLINDS).runtime_data
        for firmware in ("1.2", "1.1.2920"):
            module.firmware = firmware
            for opening, direction, expected in (
                (100, "up", "open"), (0, "down", "closed"),
                (99.51, "up", "open"), (0.49, "down", "closed"),
                (99.49, "up", "opening"), (0.51, "down", "closing"),
                (0, "up", "opening"), (100, "down", "closing"),
                (40, "stop", "open"), (None, "up", "opening"), (None, "down", "closing"),
            ):
                with self.subTest(firmware=firmware, opening=opening, direction=direction):
                    reported = 100 - opening if firmware == "1.1.2920" and opening is not None else opening
                    module.shutters[0] = shutter(str(reported), state=direction)
                    await coordinator.async_refresh()
                    self.assertEqual(self.hass.states.get(cover).state, expected)
        self.assertFalse([url for _, url in self.calls if url.query])

    async def test_rest_identifies_slat_controls_per_channel_and_refresh(self):
        await self.enable_discovery()
        ip = "192.0.2.22"
        first = shutter("70", "76") | {"time_lam_open": "0.00", "time_lam_close": "0.00"}
        module = Module(BLINDS, "2S", shutters={0: first, 1: shutter("33", "0.00")})
        self.hosts[ip] = module
        await self.discover(BLINDS, ip)
        first_id = self.entity_id(BLINDS, "cover", "shutter_0")
        other_id = self.entity_id(BLINDS, "cover", "shutter_1")
        self.assertEqual(self.hass.states.get(first_id).attributes["device_class"], "shade")
        other = self.hass.states.get(other_id).attributes
        self.assertEqual(other["device_class"], "blind")
        self.assertEqual(other["current_tilt_position"], 0)
        self.assertTrue(other["supported_features"] & CoverEntityFeature.SET_TILT_POSITION)

        coordinator = self.entry(BLINDS).runtime_data
        for field, value in (
            ("act_lam", None), ("act_lam", "nan"),
            ("time_lam_open", "0"), ("time_lam_close", None),
            ("time_lam_open", None), ("time_lam_close", "-1"),
        ):
            with self.subTest(field=field, value=value):
                first = shutter("70", "30")
                if value is None:
                    del first[field]
                else:
                    first[field] = value
                module.shutters[0] = first
                await coordinator.async_refresh()
                attrs = self.hass.states.get(first_id).attributes
                self.assertEqual(attrs["device_class"], "shade")
                self.assertEqual(attrs["current_position"], 70)
                self.assertTrue(attrs["supported_features"] & CoverEntityFeature.SET_POSITION)
                self.assertNotIn("current_tilt_position", attrs)
                self.assertFalse(attrs["supported_features"] & CoverEntityFeature.SET_TILT_POSITION)

        # Recalibrating the same channel enables tilt on its existing entity.
        module.shutters[0] = shutter("70", "0.00")
        await coordinator.async_refresh()
        attrs = self.hass.states.get(first_id).attributes
        self.assertEqual(attrs["device_class"], "blind")
        self.assertEqual(attrs["current_tilt_position"], 0)
        self.assertTrue(attrs["supported_features"] & CoverEntityFeature.SET_TILT_POSITION)
        self.assertFalse([url for _, url in self.calls if url.query])

    async def test_blind_can_report_tilt_without_a_supported_tilt_command(self):
        await self.enable_discovery()
        ip = "192.0.2.23"
        module = Module(BLINDS, "2S", shutters={0: shutter("35", "40")})
        self.hosts[ip] = module
        help_without_stop = module.help().replace("/rest?shutter_0=stop<br>", "")
        with patch.object(module, "help", return_value=help_without_stop):
            await self.discover(BLINDS, ip)
            cover_id = self.entity_id(BLINDS, "cover", "shutter_0")
            attrs = self.hass.states.get(cover_id).attributes
            self.assertEqual(attrs["device_class"], "blind")
            self.assertEqual(attrs["current_tilt_position"], 40)
            self.assertFalse(attrs["supported_features"] & CoverEntityFeature.SET_TILT_POSITION)
        self.assertFalse([url for _, url in self.calls if url.query])

    async def test_central_switches_disabled_everywhere_and_momentary_when_enabled(self):
        await self.enable_discovery()
        registry = er.async_get(self.hass)
        first_cello = "14:33:5c:00:00:08"
        for ip, mac in (("192.0.2.30", first_cello), ("192.0.2.72", ROOM)):
            self.hosts[ip] = Module(mac, "2S")
            await self.discover(mac, ip)
            self.assertFalse(self.entities(mac, "button"))
            switches = self.entities(mac, "switch")
            self.assertEqual(len(switches), 3)
            for entity_id in switches:
                self.assertEqual(registry.async_get(entity_id).disabled_by, er.RegistryEntryDisabler.INTEGRATION)
                self.assertIsNone(self.hass.states.get(entity_id))
        entity_id = self.entity_id(first_cello, "switch", "central_allup")
        registry.async_update_entity(entity_id, disabled_by=None)
        self.assertTrue(await self.hass.config_entries.async_reload(self.entry(first_cello).entry_id))
        self.assertEqual(self.hass.states.get(entity_id).state, "off")
        for _ in range(2):
            await self.call(entity_id, "turn_on")
            self.assertEqual(self.hass.states.get(entity_id).state, "off")
        await self.call(entity_id, "turn_off")
        self.assertEqual(
            [url.query_string for _, url in self.calls if url.query],
            ["central=allup", "central=allup"],
        )

    async def test_inactive_director_is_ignored_and_read_only_setpoint_is_honest(self):
        await self.enable_discovery()
        active = Module(THERMOSTAT, "2R1H", temperature=19.5, can_set_temperature=False)
        inactive = Module(NEW, "2R1H", {0: True}, temperature=22.0, thermostat_active=False)
        self.hosts.update({"192.0.2.80": active, "192.0.2.81": inactive})
        await self.discover(THERMOSTAT, "192.0.2.80")
        await self.discover(NEW, "192.0.2.81")
        self.assertFalse(self.entities(NEW, "climate"))
        (thermostat,) = self.entities(THERMOSTAT, "climate")
        state = self.hass.states.get(thermostat)
        self.assertAlmostEqual(state.attributes["current_temperature"], active.current_temperature, delta=0.05)
        self.assertEqual(state.attributes["supported_features"], 0)
        self.assertEqual(state.attributes["hvac_action"], "idle")
        active.heating_on = True
        await self.entry(THERMOSTAT).runtime_data.async_refresh()
        self.assertEqual(self.hass.states.get(thermostat).attributes["hvac_action"], "cooling")
        self.assertFalse([url for _, url in self.calls if url.query])

    async def test_homekit_exposes_native_lights_real_cover_feedback_and_room_temperature(self):
        from importlib.util import find_spec

        if find_spec("pyhap") is None:
            self.skipTest("HomeKit Bridge's optional HAP-python dependency is unavailable")
        from homeassistant.components.homekit.accessories import HomeDriver, get_accessory
        from homeassistant.components.homekit.iidmanager import AccessoryIIDStorage
        from homeassistant.components.homekit.type_covers import WindowCovering
        from homeassistant.components.homekit.type_lights import Light
        from homeassistant.components.homekit.type_thermostats import Thermostat
        from pyhap.accessory import Bridge

        await self.enable_discovery()
        kitchen = Module(THERMOSTAT, "2R1H", {0: True}, dimmers={0: 40}, temperature=16.0, current_temperature=24.5)
        room = Module(BLINDS, "2S", shutters={
            0: shutter("99.40", "75"),
            1: shutter("15", "76") | {"time_lam_open": "0.00", "time_lam_close": "0.00"},
        }, firmware="1.1.2920")
        for host, device in (("192.0.2.31", kitchen), ("192.0.2.30", room)):
            self.hosts[host] = device
            await self.discover(device.mac, host)

        storage = AccessoryIIDStorage(self.hass, "cello-rest-test")
        await storage.async_initialize()
        driver = HomeDriver(
            self.hass, "offline", "Offline bridge", "Offline", storage,
            loop=self.hass.loop, address="127.0.0.1",
            persist_file=str(Path(self.hass.config.config_dir) / "hap-state"),
        )
        driver.accessory = bridge = Bridge(driver, "Offline bridge")
        accessories = []
        for aid, (mac, domain, suffix, cls) in enumerate((
            (THERMOSTAT, "light", "relais_0", Light),
            (THERMOSTAT, "light", "dimmer_0", Light),
            (BLINDS, "cover", "shutter_0", WindowCovering),
            (BLINDS, "cover", "shutter_1", WindowCovering),
            (THERMOSTAT, "climate", "thermostat", Thermostat),
        ), start=2):
            entity_id = self.entity_id(mac, domain, suffix)
            accessory = get_accessory(self.hass, driver, self.hass.states.get(entity_id), aid, {})
            self.assertIsInstance(accessory, cls)
            bridge.add_accessory(accessory)
            accessory.run()
            accessories.append(accessory)
        relay, dimmer, blind, shade_cover, thermostat = accessories
        self.assertTrue(relay.char_on.value)
        self.assertEqual(dimmer.char_brightness.value, 40)
        self.assertEqual((blind.char_current_position.value, blind.char_current_tilt.value), (1, -45))
        self.assertEqual(shade_cover.char_current_position.value, 85)
        self.assertFalse(hasattr(shade_cover, "char_current_tilt"))
        self.assertFalse(hasattr(shade_cover, "char_target_tilt"))
        self.assertEqual((thermostat.char_current_temp.value, thermostat.char_target_temp.value), (24.5, 16))

        # Changes made independently of HA should also reach an existing Apple Home tile.
        room.shutters[0].update(act_pos="63", act_lam="25")
        kitchen.current_temperature = 23.5
        await self.entry(BLINDS).runtime_data.async_refresh()
        await self.entry(THERMOSTAT).runtime_data.async_refresh()
        await self.hass.async_block_till_done()
        self.assertEqual((blind.char_current_position.value, blind.char_current_tilt.value), (37, 45))
        self.assertEqual(thermostat.char_current_temp.value, 23.5)
        self.assertFalse([url for _, url in self.calls if url.query])

        cover_id = self.entity_id(BLINDS, "cover", "shutter_0")
        await self.call(cover_id, "set_cover_position", position=0)
        self.assertEqual([url.query_string for _, url in self.calls if url.query], ["shutter_0=down"])
        self.assertEqual(self.hass.states.get(cover_id).state, "closing")
        room.shutters[0].update(act_pos="100", state="down")
        await self.entry(BLINDS).runtime_data.async_refresh()
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get(cover_id).state, "closed")
        self.assertEqual(blind.char_current_position.value, 0)
