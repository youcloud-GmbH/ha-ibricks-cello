"""Device REST contract, including firmware quirks and command delivery."""

from copy import deepcopy
import json
import unittest
from unittest.mock import AsyncMock, MagicMock

from aiohttp import ServerDisconnectedError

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
        async def request(path, *, action=False):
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
