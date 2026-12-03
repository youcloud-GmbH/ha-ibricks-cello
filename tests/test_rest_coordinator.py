"""Exercise Cello command dispatch and shutter regulation with the HA coordinator."""

import asyncio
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
from custom_components.ibricks_cello.cover import CelloBlind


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


class RestBlind:
    """Model a 1.1.2920 blind that moves until STOP or an end stop, independently of polling."""

    stroke = 2.0

    def __init__(self):
        self.loop = asyncio.get_running_loop()
        self.anchor = 100.0
        self.started = self.loop.time()
        self.direction = "stop"
        self.log = []
        self.corrupt_next_feedback = False
        self.unconfirmed_stop = None
        self.next_reported_state = None
        self.report_after_loss = None
        self.motion_seen = asyncio.Event()
        self.device_id = "iBC2G114335C000008"

    @property
    def commands(self):
        return [event for event in self.log if event in {"up", "down", "stop"}]

    @property
    def opening(self):
        sign = {"up": 1, "down": -1, "stop": 0}[self.direction]
        distance = (self.loop.time() - self.started) * 100 / self.stroke
        return min(100.0, max(0.0, self.anchor + sign * distance))

    async def request(self, path, *, action=False, read_action_body=False):
        if path == "help":
            return b"/rest?shutter_0=up /rest?shutter_0=down /rest?shutter_0=stop"
        if path == "rest":
            if self.corrupt_next_feedback and self.direction != "stop":
                self.corrupt_next_feedback = False
                self.log.append("truncated")
                return b'{"device_type":"CELLO","shutter_0":{"act_pos":'
            state = self.next_reported_state or self.direction
            self.log.append(f"stale {state}" if self.next_reported_state else "status")
            self.next_reported_state = None
            if state == self.direction and state in ("up", "down"):
                self.motion_seen.set()
            return json.dumps({
                "device_type": "CELLO", "device_subtype": "2S", "device_id": self.device_id,
                "sw_version": "1.1.2920",
                "shutter_0": {"state": state, "active": "1",
                              "act_pos": f"{100 - self.opening:.2f}",
                              "time_up": str(self.stroke), "time_dn": str(self.stroke)},
            }).encode()
        if not action or not path.startswith("rest?shutter_0="):
            raise AssertionError(f"Unexpected request {path}")
        direction = path.split("=")[1]
        if direction == "stop" and self.unconfirmed_stop == "lost":
            self.unconfirmed_stop = None
            self.next_reported_state = self.report_after_loss
            self.log.append("lost stop")
            raise CelloError("Delivery unconfirmed")
        self.anchor = self.opening
        self.started = self.loop.time()
        self.direction = direction
        self.log.append(direction)
        if direction == "stop" and self.unconfirmed_stop == "delivered":
            self.unconfirmed_stop = None
            raise CelloError("Acknowledgement lost after stopping")
        return b""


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

    async def use_slider(self):
        motor = RestBlind()
        client = CelloClient(None, self.motor.host, expected_mac=self.motor.status.mac)
        client._request = motor.request
        self.coordinator.client = client
        self.entry.data["host"] = client.host
        await self.coordinator.async_refresh()
        self.enterContext(patch("custom_components.ibricks_cello.coordinator._FEEDBACK_INTERVAL", 0.025))
        return motor, CelloBlind(self.entry, 0)

    async def test_retarget_extends_closing_without_intermediate_stop(self):
        motor, cover = await self.use_slider()
        await cover.async_set_cover_position(position=50)
        await asyncio.wait_for(motor.motion_seen.wait(), timeout=0.5)
        for target in (45, 40, 35, 30):
            await cover.async_set_cover_position(position=target)
            self.assertEqual(motor.commands, ["down"])
        await self.coordinator._movements[0].task
        self.assertEqual(motor.commands, ["down", "stop"])
        self.assertAlmostEqual(motor.opening, 30, delta=4)

    async def test_retarget_shortens_opening_without_intermediate_stop(self):
        motor, cover = await self.use_slider()
        motor.anchor = 20
        await cover.async_set_cover_position(position=85)
        await asyncio.wait_for(motor.motion_seen.wait(), timeout=0.5)
        await cover.async_set_cover_position(position=50)
        self.assertEqual(motor.commands, ["up"])
        await self.coordinator._movements[0].task
        self.assertEqual(motor.commands, ["up", "stop"])
        self.assertAlmostEqual(motor.opening, 50, delta=4)

    async def test_retarget_uses_actual_opening_to_reverse_and_retires_old_stop(self):
        motor, cover = await self.use_slider()
        motor.anchor = 60
        started = motor.loop.time()
        await cover.async_set_cover_position(position=30)
        await asyncio.wait_for(motor.motion_seen.wait(), timeout=0.5)
        # The second request reaches the Cello when the blind is at 40%.
        motor.anchor = 40
        motor.started = motor.loop.time()
        await cover.async_set_cover_position(position=50)
        self.assertEqual(motor.direction, "up")
        await self.coordinator._movements[0].task
        # Observe beyond the discarded deadline for the original 60 -> 30 stroke.
        await asyncio.sleep(max(0, started + motor.stroke * 0.30 + 0.10 - motor.loop.time()))
        self.assertEqual(motor.commands, ["down", "up", "stop"])
        self.assertEqual(motor.direction, "stop")
        self.assertAlmostEqual(motor.opening, 50, delta=4)

    async def test_retarget_endpoint_then_intermediate_keeps_same_drive(self):
        motor, cover = await self.use_slider()
        motor.anchor = 65
        await cover.async_set_cover_position(position=50)
        await asyncio.wait_for(motor.motion_seen.wait(), timeout=0.5)
        await cover.async_set_cover_position(position=0)
        self.assertEqual(motor.commands, ["down"])
        # Pass the original 50% target on the way to the physical end stop.
        async with asyncio.timeout(0.8):
            while motor.opening > 45:
                await asyncio.sleep(0.01)
        await cover.async_set_cover_position(position=30)
        self.assertEqual(motor.commands, ["down"])
        await self.coordinator._movements[0].task
        self.assertEqual(motor.commands, ["down", "stop"])
        self.assertAlmostEqual(motor.opening, 30, delta=4)

    async def test_retarget_from_wall_or_full_travel_adopts_running_direction(self):
        motor, cover = await self.use_slider()
        motor.anchor = 70
        motor.started = motor.loop.time()
        motor.direction = "down"  # The wall control started this drive.
        await cover.async_set_cover_position(position=50)
        self.assertEqual(motor.commands, [])
        await self.coordinator._movements[0].task
        self.assertEqual(motor.commands, ["stop"])
        self.assertAlmostEqual(motor.opening, 50, delta=4)

    async def test_retarget_waits_for_already_dispatched_stop_before_reversing(self):
        motor, cover = await self.use_slider()
        client = self.coordinator.client
        stop_dispatched = asyncio.Event()
        deliver_stop = asyncio.Event()
        reading_confirmation = asyncio.Event()
        accept_confirmation = asyncio.Event()

        async def delay_first_stop(path, **kwargs):
            if path == "rest?shutter_0=stop" and not stop_dispatched.is_set():
                stop_dispatched.set()
                await deliver_stop.wait()
            elif path == "rest" and motor.direction == "stop" and deliver_stop.is_set():
                if not reading_confirmation.is_set():
                    reading_confirmation.set()
                    await accept_confirmation.wait()
            return await motor.request(path, **kwargs)

        client._request = delay_first_stop
        await cover.async_set_cover_position(position=90)
        await asyncio.wait_for(stop_dispatched.wait(), timeout=0.8)
        replacement = asyncio.create_task(cover.async_set_cover_position(position=98))
        try:
            await asyncio.sleep(0.04)
            self.assertEqual(motor.commands, ["down"])
            deliver_stop.set()
            await asyncio.wait_for(reading_confirmation.wait(), timeout=0.6)
            self.assertEqual(motor.commands, ["down", "stop"])
        finally:
            deliver_stop.set()
            accept_confirmation.set()
            await replacement
        await self.coordinator._movements[0].task
        self.assertEqual(motor.commands, ["down", "stop", "up", "stop"])
        self.assertAlmostEqual(motor.opening, 98, delta=4)

    async def test_retarget_failed_reversal_retries_stop_of_original_drive(self):
        motor, cover = await self.use_slider()
        motor.anchor = 70
        await cover.async_set_cover_position(position=30)
        await asyncio.wait_for(motor.motion_seen.wait(), timeout=0.5)

        async def lose_reversal_and_first_stop(path, **kwargs):
            if path == "rest?shutter_0=up":
                motor.log.append("lost up")
                motor.unconfirmed_stop = "lost"
                raise CelloError("The reversing command did not reach the motor")
            return await motor.request(path, **kwargs)

        self.coordinator.client._request = lose_reversal_and_first_stop
        with self.assertRaises(HomeAssistantError):
            await cover.async_set_cover_position(position=85)
        self.assertEqual([e for e in motor.log if e != "status"],
                         ["down", "lost up", "lost stop", "stop"])
        self.assertEqual(motor.direction, "stop")
        self.assertGreater(motor.opening, 0)

    async def test_retarget_measured_distance_overrides_elapsed_shortened_deadline(self):
        motor, cover = await self.use_slider()
        await cover.async_set_cover_position(position=30)
        # Simulate a drive that needed 0.3 s before it began lowering.
        motor.started += 0.30
        async with asyncio.timeout(0.9):
            while motor.opening > 96:
                await asyncio.sleep(0.01)
        # A timer derived only from the initial 100% would have reached
        # 86% after 0.28 s. The latest physical reading still shows 96%.
        await cover.async_set_cover_position(position=86)
        await self.coordinator._movements[0].task
        self.assertEqual(motor.commands, ["down", "stop"])
        self.assertAlmostEqual(motor.opening, 86, delta=3)

    async def test_retarget_immediately_after_start_ignores_delayed_idle_reports(self):
        motor, cover = await self.use_slider()
        await cover.async_set_cover_position(position=85)
        stale_reports = 2

        async def lagging_status(path, **kwargs):
            nonlocal stale_reports
            if path == "rest" and motor.direction == "down" and stale_reports:
                stale_reports -= 1
                motor.next_reported_state = "stop"
            return await motor.request(path, **kwargs)

        self.coordinator.client._request = lagging_status
        await cover.async_set_cover_position(position=70)
        self.assertEqual(motor.commands, ["down"])
        await self.coordinator._movements[0].task
        self.assertEqual(motor.log.count("stale stop"), 2)
        self.assertEqual(motor.commands, ["down", "stop"])
        self.assertAlmostEqual(motor.opening, 70, delta=4)

    async def test_retarget_immediately_after_reverse_ignores_old_direction(self):
        motor, cover = await self.use_slider()
        motor.anchor = 60
        await cover.async_set_cover_position(position=20)
        motor.anchor = 40
        motor.started = motor.loop.time()
        await cover.async_set_cover_position(position=50)
        remaining = 4

        async def lagging_status(path, **kwargs):
            nonlocal remaining
            if path == "rest" and motor.direction == "up" and remaining:
                motor.next_reported_state = "down"
                remaining -= 1
            return await motor.request(path, **kwargs)

        self.coordinator.client._request = lagging_status
        await cover.async_set_cover_position(position=65)
        self.assertEqual(motor.commands, ["down", "up"])
        await self.coordinator._movements[0].task
        self.assertEqual(motor.commands, ["down", "up", "stop"])
        self.assertAlmostEqual(motor.opening, 65, delta=4)

    async def test_retarget_to_current_opening_stops_without_restarting(self):
        motor, cover = await self.use_slider()
        await cover.async_set_cover_position(position=45)
        await asyncio.wait_for(motor.motion_seen.wait(), timeout=0.5)
        motor.anchor = 70
        motor.started = motor.loop.time()
        await cover.async_set_cover_position(position=70)
        self.assertEqual(motor.commands, ["down", "stop"])
        self.assertEqual(motor.direction, "stop")
        self.assertAlmostEqual(motor.opening, 70, delta=2)

    async def test_slider_follow_on_target_stops_at_30_after_50(self):
        motor, cover = await self.use_slider()
        for target in [50, 30]:
            await cover.async_set_cover_position(position=target)
            await self.coordinator._movements[0].task
            self.assertEqual(motor.direction, "stop")
            self.assertAlmostEqual(motor.opening, target, delta=4)
            self.assertAlmostEqual(cover.current_cover_position, motor.opening, delta=1)
        commands = [request for request in motor.log if request != "status"]
        self.assertEqual(commands, ["down", "stop", "down", "stop"])

    async def test_slider_partial_initial_reply_is_read_again_before_starting(self):
        motor, cover = await self.use_slider()
        client = self.coordinator.client

        async def partial_first_read(path, **kwargs):
            self.assertEqual(path, "rest")
            client._request = motor.request
            return b'{"device_type":'

        client._request = partial_first_read
        await cover.async_set_cover_position(position=85)
        await self.coordinator._movements[0].task
        self.assertEqual(motor.log.count("down"), 1)
        self.assertAlmostEqual(motor.opening, 85, delta=4)

    async def test_slider_can_leave_endpoint_with_latched_direction(self):
        self.motor.report(position=100, state="up")

        async def latched_after_stop(channel, direction, *, check_identity, status=None):
            self.assertEqual(direction, "stop")
            self.motor.commands.append(direction)
            return self.motor.status

        self.motor.async_shutter = latched_after_stop
        await self.coordinator.async_set_position(0, 50)
        self.motor.report(state="down", position=50)
        await self.coordinator._movements[0].task
        self.assertEqual(self.motor.commands, ["stop", "down", "stop"])

    async def test_slider_latest_target_replaces_in_flight_targets(self):
        motor, cover = await self.use_slider()
        await cover.async_set_cover_position(position=15)
        await asyncio.sleep(0.20)
        await cover.async_set_cover_position(position=55)
        await cover.async_set_cover_position(position=95)
        await self.coordinator._movements[0].task
        self.assertEqual(motor.direction, "stop")
        self.assertAlmostEqual(motor.opening, 95, delta=4)
        self.assertFalse(self.coordinator._movements)

    async def check_slider_truncated_feedback(self, *, owner):
        motor, cover = await self.use_slider()
        self.address.return_value = owner
        await cover.async_set_cover_position(position=50)
        await self.coordinator._movements[0].task
        self.assertAlmostEqual(motor.opening, 50, delta=4)
        motor.log.clear()
        motor.corrupt_next_feedback = True
        await cover.async_set_cover_position(position=30)
        await self.coordinator._movements[0].task
        self.assertIn("truncated", motor.log)
        self.assertEqual(motor.direction, "stop", motor.log)
        self.assertEqual(motor.log.count("down"), 1, motor.log)
        self.assertAlmostEqual(motor.opening, 30, delta=4)
        if owner is None:
            between_fault_and_stop = motor.log[motor.log.index("truncated") + 1:motor.log.index("stop")]
            self.assertIn("status", between_fault_and_stop)

    async def test_slider_bad_feedback_with_known_owner_keeps_stop(self):
        await self.check_slider_truncated_feedback(owner=True)

    async def test_slider_bad_feedback_reidentifies_an_unknown_owner_before_stop(self):
        await self.check_slider_truncated_feedback(owner=None)

    async def test_slider_unconfirmed_stop_recovers_when_verified_motor_still_moves(self):
        motor, cover = await self.use_slider()
        motor.unconfirmed_stop = "lost"
        await cover.async_set_cover_position(position=70)
        await self.coordinator._movements[0].task
        self.assertEqual(motor.direction, "stop", motor.log)
        self.assertEqual(motor.log.count("down"), 1)
        self.assertEqual(motor.log.count("lost stop"), 1)
        self.assertGreater(motor.opening, 0)

    async def test_slider_unconfirmed_stop_with_one_stale_confirmation(self):
        for stale_state in ("up", "stop"):
            with self.subTest(state=stale_state):
                motor, cover = await self.use_slider()
                motor.unconfirmed_stop = "lost"
                motor.report_after_loss = stale_state
                await cover.async_set_cover_position(position=90)
                await self.coordinator._movements[0].task
                self.assertIn(f"stale {stale_state}", motor.log)
                self.assertEqual(motor.direction, "stop", motor.log)
                self.assertEqual(motor.log.count("down"), 1)
                self.assertGreater(motor.opening, 0)

    async def test_slider_one_stale_stop_during_motion_does_not_abandon_target(self):
        motor, cover = await self.use_slider()
        await cover.async_set_cover_position(position=75)
        await asyncio.wait_for(motor.motion_seen.wait(), timeout=0.5)
        motor.next_reported_state = "stop"
        await self.coordinator._movements[0].task
        self.assertIn("stale stop", motor.log)
        self.assertEqual(motor.direction, "stop", motor.log)
        self.assertAlmostEqual(motor.opening, 75, delta=4)

    async def test_slider_persistent_wall_stop_releases_channel_for_new_target(self):
        motor, cover = await self.use_slider()
        await cover.async_set_cover_position(position=10)
        await asyncio.wait_for(motor.motion_seen.wait(), timeout=0.5)
        motor.anchor = motor.opening
        motor.direction = "stop"  # The physical wall control stops the motor.
        task = self.coordinator._movements[0].task
        await asyncio.wait_for(asyncio.shield(task), timeout=0.75)
        self.assertFalse(self.coordinator._movements)
        self.assertEqual(motor.log.count("down"), 1)
        # A stationary wall stop may be confirmed with an idempotent STOP.
        self.assertLessEqual(motor.log.count("stop"), 1)
        await cover.async_set_cover_position(position=80)
        await self.coordinator._movements[0].task
        self.assertEqual(motor.direction, "stop")
        self.assertAlmostEqual(motor.opening, 80, delta=4)

    async def test_slider_does_not_replay_a_delivered_stop_after_lost_ack(self):
        motor, cover = await self.use_slider()
        motor.unconfirmed_stop = "delivered"
        await cover.async_set_cover_position(position=80)
        await self.coordinator._movements[0].task
        self.assertEqual(motor.direction, "stop")
        self.assertEqual(motor.log.count("stop"), 1)
        self.assertEqual(motor.log.count("down"), 1)

    async def test_slider_recovery_does_not_stop_another_device(self):
        motor, cover = await self.use_slider()
        self.address.return_value = None
        await cover.async_set_cover_position(position=80)
        motor.corrupt_next_feedback = True
        motor.device_id = "iBC2G114335C000009"
        await self.coordinator._movements[0].task
        self.assertIn("truncated", motor.log)
        self.assertNotIn("stop", motor.log)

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
        self.assertEqual(self.motor.commands, [])
        await self.coordinator.async_shutter(0, "stop")
        self.assertEqual(self.motor.commands, ["stop"])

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
