"""Exercise Cello command dispatch and shutter regulation with the HA coordinator."""

from asyncio import CancelledError
from dataclasses import replace
import json
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.ibricks_cello.client import CelloClient, CelloError, CelloStatus, ShutterStatus, parse_status
from custom_components.ibricks_cello.coordinator import CelloCoordinator


class Motor:
    host = "192.0.2.1"

    def __init__(self, mac):
        self.status = CelloStatus(
            "2S", mac, {}, {}, {}, {}, {0: ShutterStatus(
                "Links", 20, 60, "stop", frozenset({"up", "down", "stop"}),
                1.0, 1.0, 0.1, 0.1,
            )}, None, frozenset({"allup"})
        )
        self.commands = []
        self.lose_first_ack = False

    def report(self, **fields):
        self.status = replace(self.status, shutters={0: replace(self.status.shutters[0], **fields)})

    async def async_read(self):
        return self.status

    async def async_send_shutter(self, channel, direction, *, status, check_identity):
        check_identity(status)
        self.commands.append(direction)
        self.report(state=direction)
        if self.lose_first_ack and len(self.commands) == 1:
            raise CelloError("Response lost after starting motor")

    async def async_shutter(self, channel, direction, *, check_identity, status=None):
        await self.async_send_shutter(channel, direction, status=self.status, check_identity=check_identity)
        return self.status

    async def async_press_central(self, command, *, check_identity):
        check_identity(self.status)
        self.commands.append(command)
        return self.status


class CoordinatorTest(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.hass = HomeAssistant(temp)
        self.address = self.enterContext(
            patch("custom_components.ibricks_cello.coordinator.address_matches", return_value=True)
        )
        mac = "14:33:5c:00:00:08"
        self.motor = Motor(mac)
        self.entry = SimpleNamespace(
            data={"mac":mac, "model":"2S"}, title="Test Cello", async_on_unload=Mock()
        )
        self.hass.config_entries = Mock()
        self.hass.config_entries.async_entries.return_value = [self.entry]
        self.coordinator = self.entry.runtime_data = CelloCoordinator(self.hass, self.entry, self.motor)
        self.coordinator.data = self.motor.status
        self.addAsyncCleanup(self.coordinator.async_shutdown)

    async def use_rest_device(self):
        """Start with a successful poll and record subsequent requests to this Cello."""
        document = {
            "device_type": "CELLO", "device_subtype": "2S", "device_id": "iBC2G114335C000008",
            "relais_0": {"state": "off"}, "dimmer_1": {"text": "Nachtlicht", "value": "12"},
            "shutter_0": {"state": "stop", "active": "1", "act_pos": "20",
                          "time_up": "30", "time_dn": "30"},
        }
        help_text = (b"/rest?relais_0=on /rest?relais_0=off /rest?dimmer_1=0 /rest?dimmer_1=100 "
                     b"/rest?shutter_0=up /rest?shutter_0=down /rest?shutter_0=stop")
        paths = []

        async def request(path, *, action=False, read_action_body=False):
            paths.append(path)
            if path == "rest":
                return json.dumps(document).encode()
            if path == "help":
                return help_text
            self.assertTrue(action)
            return b""

        client = CelloClient(None, self.motor.host, expected_mac=self.motor.status.mac)
        client._request = AsyncMock(side_effect=request)
        self.coordinator.client = client
        await self.coordinator.async_refresh()
        self.assertEqual(paths, ["rest", "help"])
        paths.clear()
        return document, paths

    async def test_recent_confirmed_poll_skips_preread_and_publishes_actual_state(self):
        _, paths = await self.use_rest_device()
        co = self.coordinator
        for wire, method, arguments in [
            ("relais_0=on", co.async_set_relay, (0, True)),
            ("dimmer_1=80", co.async_set_dimmer, (1, 80)),
            ("shutter_0=up", co.async_set_position, (0, 100)),
            ("shutter_0=down", co.async_set_position, (0, 0)),
            ("shutter_0=stop", co.async_shutter, (0, "stop")),
        ]:
            with self.subTest(wire=wire):
                paths.clear()
                await method(*arguments)
                self.assertEqual(paths, ["rest?" + wire, "rest"])
        self.assertIs(co.data.relays[0], False)
        self.assertEqual(co.data.dimmers[1], 12)
        self.assertEqual(co.data.shutters[0].state, "stop")

    async def test_unknown_address_and_stale_observation_reverify_before_write(self):
        _, paths = await self.use_rest_device()
        co = self.coordinator
        self.address.return_value = None
        await co.async_set_relay(0, True)
        self.assertEqual(paths, ["rest", "rest?relais_0=on", "rest"])
        paths.clear()
        self.address.return_value = True
        co._last_observation -= 60
        await co.async_set_relay(0, False)
        self.assertEqual(paths, ["rest", "rest?relais_0=off", "rest"])
        paths.clear()
        await co.async_set_relay(0, True)
        self.assertEqual(paths, ["rest?relais_0=on", "rest"])

    async def test_cached_identity_does_not_follow_an_ip_change(self):
        document, paths = await self.use_rest_device()
        self.coordinator.client.host = "192.0.2.55"
        document["device_id"] = "iBC2G114335C000000"
        with self.assertRaises(HomeAssistantError):
            await self.coordinator.async_set_relay(0, True)
        self.assertEqual(paths, ["rest"])

    async def test_conflicting_owner_blocks_writes_and_recovery_reads_identity(self):
        document, paths = await self.use_rest_device()
        self.address.return_value = False
        with self.assertRaises(HomeAssistantError):
            await self.coordinator.async_set_relay(0, True)
        self.assertEqual(paths, [])
        self.address.return_value = True
        document["device_id"] = "iBC2G114335C000000"
        with self.assertRaises(HomeAssistantError):
            await self.coordinator.async_set_relay(0, True)
        self.assertEqual(paths, ["rest"])

    async def test_unconfirmed_action_is_not_replayed_and_next_command_reverifies(self):
        _, paths = await self.use_rest_device()
        co = self.coordinator
        with patch.object(co.client, "_request", new=AsyncMock(side_effect=CelloError("lost response"))) as lost:
            with self.assertRaises(HomeAssistantError):
                await co.async_set_relay(0, True)
            self.assertEqual([c.args[0] for c in lost.await_args_list], ["rest?relais_0=on"])
        await co.async_set_relay(0, False)
        self.assertEqual(paths, ["rest", "rest?relais_0=off", "rest"])

    async def test_cancelled_readback_invalidates_the_previous_observation(self):
        _, paths = await self.use_rest_device()
        co = self.coordinator
        interrupted = AsyncMock(side_effect=[b"", CancelledError()])
        with patch.object(co.client, "_request", interrupted):
            with self.assertRaises(CancelledError):
                await co.async_set_relay(0, True)
        self.assertEqual([c.args[0] for c in interrupted.await_args_list], ["rest?relais_0=on", "rest"])
        await co.async_set_relay(0, False)
        self.assertEqual(paths, ["rest", "rest?relais_0=off", "rest"])

    async def test_intermediate_target_reads_actual_position_even_after_recent_poll(self):
        document, paths = await self.use_rest_device()
        # The wall switch already moved the blind to the requested position.
        document["shutter_0"]["act_pos"] = "50"
        await self.coordinator.async_set_position(0, 50)
        self.assertEqual(paths, ["rest"])
        self.assertEqual(self.coordinator.data.shutters[0].position, 50)

    async def test_target_uses_real_feedback(self):
        await self.coordinator.async_set_position(0, 80)
        self.motor.report(position=84)
        await self.coordinator._movements[0].task
        self.assertEqual(self.motor.commands, ["up", "stop"])
        self.assertEqual(self.coordinator.data.shutters[0].position, 84)

    async def test_2920_position_and_tilt_targets_use_physical_open_direction(self):
        # Observed on the 2S and 1R1S1H: the Cello's "up" status accompanies
        # decreasing position and tilt. Use differently timed directions here.
        self.enterContext(patch("custom_components.ibricks_cello.coordinator._FEEDBACK_INTERVAL", 0.01))
        shutter = {
            "state": "stop", "active": "1", "act_pos": "99.40", "act_lam": "62",
            "time_up": "2", "time_dn": "3", "time_lam_open": "1", "time_lam_close": "1.5",
        }
        document = {
            "device_type": "CELLO", "device_subtype": "2S", "device_id": "iBC2G114335C000008",
            "sw_version": "1.1.2920", "shutter_1": shutter,
        }
        commands = []

        async def respond(path, *, action=False):
            if path == "rest":
                # Real 2S firmware emits this missing comma while closing.
                body = json.dumps(document).replace('"state": "down", "active"', '"state": "down" "active"')
                return body.encode()
            if path == "help":
                return b"/rest?shutter_1=up /rest?shutter_1=down /rest?shutter_1=stop"
            self.assertTrue(action)
            self.assertTrue(path.startswith("rest?shutter_1="))
            shutter["state"] = path.split("=")[1]
            commands.append(shutter["state"])
            return b""

        client = CelloClient(None, self.motor.host, expected_mac=self.motor.status.mac)
        client._request = AsyncMock(side_effect=respond)
        co = self.coordinator
        co.client = client
        co.data = await client.async_read()
        self.assertEqual(co.data.shutters[1].position, 1)
        self.assertEqual(co.data.shutters[1].tilt, 38)
        for target, wire in [(100, "up"), (0, "down")]:
            await co.async_set_position(1, target)
            self.assertEqual(commands[-1], wire)
            self.assertEqual(co.data.shutters[1].state, wire)
        await co.async_shutter(1, "stop")
        self.assertEqual((commands[-1], co.data.shutters[1].state), ("stop", "stop"))

        for tilt, target, raw_feedback, reported, travel, wire in [
            (False, 85, 14, 86, 2, "up"), (False, 40, 62, 38, 3, "down"),
            (True, 15, 87, 13, 1.5, "down"), (True, 90, 9, 91, 1, "up"),
        ]:
            with self.subTest(tilt=tilt, target=target):
                method = co.async_set_tilt if tilt else co.async_set_position
                await method(1, target)
                move = co._movements[1]
                self.assertEqual(move.travel, travel)
                shutter["act_lam" if tilt else "act_pos"] = str(raw_feedback)
                await move.task
                self.assertEqual(commands[-2:], [wire, "stop"])
                actual = co.data.shutters[1]
                self.assertEqual(actual.tilt if tilt else actual.position, reported)

        for model, firmware, expected in [
            ("1R1S1H", "1.1.2920", 0), ("2S", "1.2", 100), ("Other", "1.1.2920", 100),
        ]:
            with self.subTest(model=model, firmware=firmware):
                document.update(device_subtype=model, sw_version=firmware)
                shutter.update(state="down", act_pos="100")
                status = parse_status(document, {"shutter_1": frozenset({"down", "stop"})})
                self.assertEqual(status.shutters[1].position, expected)
                self.assertEqual(status.shutters[1].state, "down")
                self.assertEqual(status.shutters[1].commands, {"down", "stop"})

    async def test_tilt_uses_reported_start_and_direction(self):
        await self.coordinator.async_set_tilt(0, 20)
        self.motor.report(tilt=23)
        await self.coordinator._movements[0].task
        self.assertEqual(self.motor.commands, ["down", "stop"])
        self.assertEqual(self.coordinator.data.shutters[0].tilt, 23)

    async def test_uncalibrated_tilt_cannot_drive_motor_but_height_still_works(self):
        self.motor.report(tilt=0, time_tilt_open=None, time_tilt_close=None)
        self.coordinator.data = self.motor.status
        self.assertFalse(self.coordinator.supports_tilt(0))
        with self.assertRaises(ServiceValidationError):
            await self.coordinator.async_set_tilt(0, 60)
        self.assertFalse(self.motor.commands)
        self.assertTrue(self.coordinator.supports_position(0))
        await self.coordinator.async_set_position(0, 0)
        await self.coordinator.async_shutter(0, "stop")
        self.assertEqual(self.motor.commands, ["down", "stop"])

    async def test_invalid_tilt_request_does_not_interrupt_height_travel(self):
        await self.coordinator.async_set_position(0, 85)
        move = self.coordinator._movements[0]
        # Newly received calibration can invalidate a tilt request sent via an old UI.
        self.motor.report(time_tilt_close=None)
        with self.assertRaises(ServiceValidationError):
            await self.coordinator.async_set_tilt(0, 30)
        self.assertEqual(self.motor.commands, ["up"])
        self.assertIs(self.coordinator._movements[0], move)
        self.motor.report(position=88)
        await move.task
        self.assertEqual(self.motor.commands, ["up", "stop"])

    async def test_new_commands_supersede_old_stops(self):
        await self.coordinator.async_set_position(0, 80)
        await self.coordinator.async_shutter(0, "stop")
        self.assertEqual(self.motor.commands, ["up", "stop"])
        await self.coordinator.async_set_position(0, 80)
        await self.coordinator.async_press_central("allup")
        self.assertEqual(self.motor.commands, ["up", "stop", "up", "stop", "allup"])
        self.assertFalse(self.coordinator._movements)

    async def test_failure_after_initial_write_sends_only_explicit_stop(self):
        self.motor.lose_first_ack = True
        with self.assertRaises(HomeAssistantError):
            await self.coordinator.async_set_position(0, 80)
        self.assertEqual(self.motor.commands, ["up", "stop"])

    async def test_wall_reversal_has_priority_over_target(self):
        await self.coordinator.async_set_position(0, 90)
        self.motor.report(state="down", position=23)
        await self.coordinator._movements[0].task
        self.assertEqual(self.motor.commands, ["up"])
        self.assertEqual(self.coordinator.data.shutters[0].state, "down")

    async def test_height_request_can_replace_full_travel_and_tilt_requires_idle(self):
        self.motor.report(state="up")
        with self.assertRaises(ServiceValidationError):
            await self.coordinator.async_set_tilt(0, 50)
        self.assertFalse(self.motor.commands)
        await self.coordinator.async_set_position(0, 70)
        self.assertEqual(self.motor.commands, ["stop", "up"])
        await self.coordinator.async_shutter(0, "stop")
        self.assertEqual(self.motor.commands, ["stop", "up", "stop"])

    async def test_wrong_device_never_receives_scheduled_stop(self):
        await self.coordinator.async_set_position(0, 90)
        self.motor.status = replace(self.motor.status, mac="00:00:00:00:00:02")
        await self.coordinator._movements[0].task
        self.assertEqual(self.motor.commands, ["up"])
        self.assertFalse(self.coordinator.last_update_success)

    async def test_shutdown_stops_active_move(self):
        await self.coordinator.async_set_position(0, 90)
        await self.coordinator.async_shutdown()
        self.assertEqual(self.motor.commands, ["up", "stop"])
        self.assertFalse(self.coordinator._movements)
