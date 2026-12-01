"""Device REST contract, including firmware quirks and command delivery."""

from asyncio import CancelledError
from copy import deepcopy
import json
import unittest
from unittest.mock import AsyncMock, MagicMock

from aiohttp import ClientPayloadError, ServerDisconnectedError

from custom_components.ibricks_cello.client import (
    CelloClient,
    CelloError,
    NotCelloError,
    UnsupportedControlError,
    _send_once,
    _status_document,
    parse_help,
    parse_status,
)


MAC = "14:33:5c:00:00:08"
HELP = """<h1>Commands</h1><pre>
/rest?relais_0=on Relais einschalten
/rest?relais_0=off Relais ausschalten
/rest?relais_1=on
/rest?relais_1=off
/rest?dimmer_0=0
/rest?dimmer_0=100
/rest?dimmer_1=0
/rest?dimmer_1=100
/rest?shutter_0=up
/rest?shutter_0=down
/rest?shutter_0=stop
/rest?shutter_1=up
/rest?shutter_1=down
/rest?shutter_1=stop
/rest?central=alloff
/rest?director_0_function=heat
/rest?director_0_function=cool
/rest?settemp=21.5
</pre>"""
STATUS = {
    "device_type": "CELLO", "device_subtype": "1R1S1H", "device_id": "iBC2G114335C000008",
    "sw_version": "1.1.2920", "relais_0": {"text": "Licht", "state": "on"},
    "dimmer_0": {"text": "", "value": "0"},
    "dimmer_1": {"text": "Nachtlicht", "type": "standard", "value": "15"},
    "shutter_0": {"active": "1", "state": "stop", "act_pos": "48.00", "act_lam": "76.92",
                  "time_up": "61.00", "time_dn": "61.00", "time_lam_open": "1.30", "time_lam_close": "1.30"},
    "shutter_1": {"active": "0", "state": "stop", "act_pos": "0.00", "act_lam": "0.00"},
    "director_0": {"active": "1", "function": "heat", "isvalue": "24.26", "setvalue": "16.00",
                   "digital_state": "off", "powermode": "off", "mayheating": "1", "maycooling": "0"},
}


class RestParserTest(unittest.TestCase):
    def test_matching_rest_channels_are_independent_of_model(self):
        for model in ("DIM", "DALI", "LED12V", "NewBase-42"):
            with self.subTest(model=model):
                data = {key: STATUS[key] for key in ("device_type", "device_id", "sw_version")}
                data.update(device_subtype=model, dimmer_0={"type": "standard", "value": "63"})
                status = parse_status(data, parse_help(HELP))
                self.assertEqual(status.dimmers, {0: 63})
                self.assertFalse(status.shutters or status.relays or status.thermostat)
                self.assertFalse(status.measurements)

    def test_room_sensors_require_known_type_name_and_plausible_value(self):
        data = dict(STATUS, meteo_0={"type": "temp", "name": "raw_temperature", "value": "22"},
                    meteo_1={"type": "voc", "name": "voc", "value": 0},
                    meteo_2={"type": "lum", "name": "luminosity", "value": "NaN"},
                    meteo_3={"type": "hum", "name": "humidity", "value": 101},
                    meteo_4={"type": "temp", "name": "humidity", "value": "45"},
                    meteo_5={"type": "temp", "name": "temperature1", "value": False},
                    meteo_6={"type": [], "name": [], "value": 50})
        self.assertFalse(parse_status(data, {}).measurements)
        data["meteo_5"]["value"] = "-1.25"
        self.assertEqual(parse_status(data, {}).measurements, {"temperature": -1.25})

    def test_2s_missing_separator_on_moving_shutters(self):
        data = deepcopy(STATUS)
        for ch, direction in enumerate(("up", "down")):
            data[f"shutter_{ch}"] = {
                "text": 'Store } "links"', "act_pos": "47.65", "act_lam": "0.00",
                "state": direction, "active": "1", "time_up": "24.00",
            }
        raw = json.dumps(data, indent=3).replace("\n", "\r\n")
        for direction in ("up", "down"):
            raw = raw.replace(f'"state": "{direction}",', f'"state": "{direction}"')
        self.assertEqual(_status_document(raw.encode()), data)

    def test_missing_separator_is_repaired_only_for_known_shutter_fields(self):
        for raw in (
            b'{"relais_0":{"state":"up" "active":"1"}}',
            b'{"shutter_0":{"state":"stop" "active":"1"}}',
            b'{"shutter_0":{"state":"down" "text":"1"}}',
            b'{"shutter_0":{"state":"up" "active":"9"}}',
            b'{"nested":{"shutter_0":{"state":"up" "active":"1"}}}',
            b'{"shutter_0":{"active":"0","state":"up" "active":"1"}}',
            b'{"shutter_0":{"state":"up" "active":"1"},"device_id":"x","device_id":"y"}',
            b'{"shutter_0":{"state":"up" "active":"1"}',
        ):
            with self.subTest(raw=raw), self.assertRaises(NotCelloError):
                _status_document(raw)

    def test_s36tx_trailing_object_comma_only(self):
        name = 'Küche,} mit "Komma,}" und \\ am Ende'
        raw = json.dumps({"name": name, "relay": {"x": "on"}})
        body = (raw[:-1] + ',\n}').encode()
        self.assertEqual(_status_document(body), json.loads(raw))
        for invalid in (b'{,}', b'{"x":1,,}', b'{"x":1 "y":2}', b'{"x":[2,]}',
                        b'{"x":1,"x":1}', b'{}[]', b'<h1>iBricks</h1>'):
            with self.subTest(invalid=invalid), self.assertRaises(NotCelloError):
                _status_document(invalid)

    def test_status_intersects_active_channels_with_help(self):
        actual = parse_status(STATUS, parse_help(HELP))
        self.assertEqual(actual.mac, MAC)
        self.assertEqual(actual.relays, {0: True})
        self.assertEqual(actual.relay_names, {0: "Licht"})
        self.assertEqual(actual.dimmers, {1: 15})
        self.assertEqual(actual.dimmer_names, {1: "Nachtlicht"})
        self.assertEqual(set(actual.shutters), {0})
        shutter = actual.shutters[0]
        self.assertEqual(shutter.time_up, 61.0)
        self.assertEqual(shutter.time_tilt_close, 1.3)
        self.assertEqual(shutter.commands, {"up", "down", "stop"})
        self.assertEqual(actual.thermostat.current_temperature, 24.26)
        self.assertEqual(actual.thermostat.target_temperature, 16)
        self.assertEqual(actual.thermostat.mode, "heat")
        self.assertEqual(actual.thermostat.modes, ("heat",))
        self.assertEqual(actual.thermostat.action, "idle")
        self.assertEqual(actual.central_commands, {"alloff"})

    def test_unknown_values_and_inactive_controls(self):
        raw = deepcopy(STATUS)
        raw['relais_0']['state'] = 'offline'
        raw['dimmer_1']['value'] = '150'
        raw['shutter_0'].update(act_pos='nan', act_lam='-1', state='something else')
        raw['director_0']['active'] = '0'
        actual = parse_status(raw, parse_help(HELP))
        self.assertIsNone(actual.relays[0])
        self.assertIsNone(actual.dimmers[1])
        self.assertIsNone(actual.shutters[0].position)
        self.assertIsNone(actual.shutters[0].tilt)
        self.assertIsNone(actual.shutters[0].state)
        self.assertIsNone(actual.thermostat)


class RestClientTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = CelloClient(None, '192.0.2.1', expected_mac=MAC)
        self.data = deepcopy(STATUS)
        self.visited = []
        async def request(path, *, action=False, read_action_body=False):
            self.visited.append((path, action))
            if path == 'rest':
                return json.dumps(self.data).encode()
            if path == 'help':
                return HELP.encode()
            return b''
        self.client._request = AsyncMock(side_effect=request)

    async def test_commands_verify_identity_then_report_actual_readback(self):
        result = await self.client.async_set_relay(0, False)
        self.assertIs(result.relays[0], True)  # Hardware has not reported a change yet.
        self.assertEqual(self.visited, [
            ('rest', False), ('help', False), ('rest?relais_0=off', True), ('rest', False),
        ])
        await self.client.async_set_dimmer(1, 42)
        await self.client.async_shutter(0, 'stop')
        await self.client.async_set_temperature(20.5)
        await self.client.async_press_central('alloff')
        self.assertEqual([path for path, action in self.visited if action], [
            'rest?relais_0=off', 'rest?dimmer_1=42', 'rest?shutter_0=stop',
            'rest?settemp=20.5', 'rest?central=alloff',
        ])
        self.assertEqual(self.visited.count(('help', False)), 1)

    async def test_complete_light_command_response_confirms_all_reported_state(self):
        prior = await self.client.async_read()
        updated = deepcopy(STATUS)
        updated["relais_0"]["state"] = "off"
        updated["dimmer_1"]["value"] = "42"
        updated["director_0"]["isvalue"] = "25"
        for command, args, path in (
            (self.client.async_set_relay, (0, False), "rest?relais_0=off"),
            (self.client.async_set_dimmer, (1, 42), "rest?dimmer_1=42"),
        ):
            with self.subTest(path=path):
                request = self.client._request = AsyncMock(return_value=json.dumps(updated).encode())
                result = await command(*args, status=prior)
                request.assert_awaited_once_with(path, action=True, read_action_body=True)
                self.assertIs(result.relays[0], False)
                self.assertEqual(result.dimmers[1], 42)
                self.assertEqual(result.thermostat.current_temperature, 25)

    async def test_incomplete_or_stale_light_response_reads_status_without_replaying(self):
        self.data["meteo_3"] = {"type": "hum", "name": "humidity", "value": "42"}
        prior = await self.client.async_read()
        partial = {key: STATUS[key] for key in ("device_type", "device_subtype", "device_id", "sw_version")}
        missing_channel = dict(STATUS)
        del missing_channel["relais_0"]
        for body in (
            b"", b"OK", b'{"device_type":',
            json.dumps(STATUS).encode(),  # Still "on" after we requested "off".
            json.dumps(missing_channel).encode(),
            json.dumps({**STATUS, "relais_0": {"state": "off"}}).encode(),  # Missing the sensor.
            json.dumps({**partial, "relais_0": {"state": "off"}}).encode(),
        ):
            with self.subTest(body=body[:35]):
                request = self.client._request = AsyncMock(side_effect=[body, json.dumps(STATUS).encode()])
                result = await self.client.async_set_relay(0, False, status=prior)
                self.assertIs(result.relays[0], True)  # Fresh device report wins.
                self.assertEqual([call.args[0] for call in request.await_args_list],
                                 ["rest?relais_0=off", "rest"])

        request = self.client._request = AsyncMock(side_effect=[json.dumps(STATUS).encode()] * 2)
        result = await self.client.async_set_dimmer(1, 42, status=prior)
        self.assertEqual(result.dimmers[1], 15)
        self.assertEqual([call.args[0] for call in request.await_args_list],
                         ["rest?dimmer_1=42", "rest"])

    async def test_wrong_device_in_command_response_fails_closed_before_fallback(self):
        prior = await self.client.async_read()
        for changed_identity in ({"device_id": "iBC2G114335C111111"}, {"device_subtype": "2S"}):
            with self.subTest(changed_identity=changed_identity):
                body = json.dumps({**STATUS, **changed_identity}).encode()
                request = self.client._request = AsyncMock(return_value=body)
                with self.assertRaises(NotCelloError):
                    await self.client.async_set_relay(0, False, status=prior)
                self.assertEqual([call.args[0] for call in request.await_args_list], ["rest?relais_0=off"])

    async def test_address_ownership_rechecked_before_accepting_command_response(self):
        prior = await self.client.async_read()
        updated = deepcopy(STATUS)
        updated["relais_0"]["state"] = "off"
        self.client._request = AsyncMock(return_value=json.dumps(updated).encode())

        def validate_address(status):
            if self.client._request.await_count:
                raise NotCelloError("IP reassigned while waiting for the reply")

        with self.assertRaisesRegex(NotCelloError, "reassigned"):
            await self.client.async_set_relay(0, False, status=prior, check_identity=validate_address)
        self.assertEqual([call.args[0] for call in self.client._request.await_args_list],
                         ["rest?relais_0=off"])

    async def test_light_action_cancellation_or_unconfirmed_delivery_is_not_retried(self):
        prior = await self.client.async_read()
        for error in (CancelledError(), CelloError("unconfirmed")):
            with self.subTest(error=type(error).__name__):
                request = self.client._request = AsyncMock(side_effect=error)
                with self.assertRaises(type(error)):
                    await self.client.async_set_relay(0, False, status=prior)
                self.assertEqual([call.args[0] for call in request.await_args_list], ["rest?relais_0=off"])

    async def test_moving_state_readback_does_not_repeat_the_shutter_command(self):
        idle = deepcopy(STATUS)
        idle["sw_version"] = "1.2.9999"
        moving = deepcopy(idle)
        moving["shutter_0"] = {"state": "up", "active": "1", "act_pos": "31.24"}
        readback = json.dumps(moving).replace('"state": "up",', '"state": "up"').encode()
        request = self.client._request = AsyncMock(side_effect=[
            json.dumps(idle).encode(), HELP.encode(), b"", readback,
        ])
        result = await self.client.async_shutter(0, "up")
        self.assertEqual(result.shutters[0].state, "up")
        self.assertEqual(result.shutters[0].position, 31)
        self.assertEqual([call.args[0] for call in request.await_args_list],
                         ["rest", "help", "rest?shutter_0=up", "rest"])
        self.client._request = AsyncMock(return_value=readback.replace(
            b"iBC2G114335C000008", b"iBC2G114335C111111"
        ))
        with self.assertRaisesRegex(NotCelloError, "MAC"):
            await self.client.async_shutter(0, "stop")
        self.client._request.assert_awaited_once_with("rest")

    async def test_no_command_to_wrong_owner_or_unsupported_channel(self):
        for task in (self.client.async_shutter(1,'up'), self.client.async_set_relay(1,True),
                     self.client.async_set_mode('cool'), self.client.async_set_dimmer(0,100),
                     self.client.async_press_central('allup')):
            with self.assertRaises(UnsupportedControlError):
                await task
        self.data['device_id'] = 'iBC2G114335C111111'
        with self.assertRaises(NotCelloError):
            await self.client.async_shutter(0,'up')
        self.assertFalse(any(write for _, write in self.visited))

    async def test_new_dhcp_conflict_aborts_dispatch(self):
        status = await self.client.async_read()
        def changed_owner(_):
            raise NotCelloError('IP reassigned')
        with self.assertRaises(NotCelloError):
            await self.client.async_send_shutter(0, 'up', status=status, check_identity=changed_owner)
        self.assertFalse(any(write for _, write in self.visited))

    async def test_help_does_not_execute_links(self):
        with self.assertRaises(CelloError):
            parse_help('<a href="/other?relais_0=on">click</a>')


class RestTransportTest(unittest.IsolatedAsyncioTestCase):
    async def test_acknowledged_light_action_with_unusable_body_can_be_read_back(self):
        session = MagicMock()
        response = MagicMock(status=200)
        session.get.return_value.__aenter__.return_value = response
        client = CelloClient(session, "192.0.2.1", expected_mac=MAC)

        async def oversized_chunks(size):
            for _ in range(17):
                yield b" " * size
            self.fail("Transport should stop reading at the 128 KiB limit")

        async def truncated_chunks(size):
            yield b"{"
            raise ClientPayloadError("truncated response")

        for chunks in (oversized_chunks, truncated_chunks):
            with self.subTest(chunks=chunks.__name__):
                session.get.reset_mock()
                response.content.iter_chunked.side_effect = chunks
                self.assertEqual(await client._request(
                    "rest?relais_0=off", action=True, read_action_body=True,
                ), b"")
                session.get.assert_called_once()
                self.assertEqual(session.get.call_args.kwargs["middlewares"], (_send_once,))

    async def test_action_get_cannot_redirect_or_automatically_retry(self):
        session = MagicMock()
        response = MagicMock(status=200)
        session.get.return_value.__aenter__.return_value = response
        client = CelloClient(session, '192.0.2.1', expected_mac=MAC)
        await client._write('shutter_0', 'stop')
        called = session.get.call_args
        self.assertEqual(called.args, ('http://192.0.2.1/rest?shutter_0=stop',))
        self.assertFalse(called.kwargs['allow_redirects'])
        self.assertEqual(called.kwargs['middlewares'], (_send_once,))
        handler = AsyncMock(side_effect=ServerDisconnectedError())
        with self.assertRaisesRegex(CelloError, 'unconfirmed'):
            await _send_once(MagicMock(), handler)
        handler.assert_awaited_once()
