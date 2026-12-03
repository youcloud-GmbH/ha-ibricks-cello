"""Read and operate the documented local REST interface of an iBricks Cello."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from html import unescape
from ipaddress import IPv4Address
import json
import math
import re
from time import monotonic

from aiohttp import (
    ClientError,
    ClientHandlerType,
    ClientOSError,
    ClientRequest,
    ClientResponse,
    ClientSession,
    ClientTimeout,
    ServerDisconnectedError,
)

CENTRAL_COMMANDS = ("alloff", "allup", "alldown")
MIN_TEMPERATURE = 16
MAX_TEMPERATURE = 28
TEMPERATURE_STEP = 0.5
_SHUTTER_COMMANDS = frozenset({"up", "down", "stop", "upstop", "downstop"})
_CHANNEL = re.compile(r"(relais|dimmer|shutter)_(0|[1-9][0-9]?)")
_METEO_CHANNEL = re.compile(r"meteo_(0|[1-9][0-9]?)")
_ROOM_MEASUREMENTS = {
    ("temp", "temperature1"): ("temperature", -50, 100),
    ("hum", "humidity"): ("humidity", 0, 100),
    ("lum", "luminosity"): ("brightness", 0, 1_000_000),
}
_COMMAND_EXAMPLE = re.compile(
    r"/rest\?([a-z][a-z0-9_]{0,40})=([a-z0-9.\-]{1,20})(?=[\s<>\"']|$)"
)
_DEVICE_ID = re.compile(r"iBC2G1([0-9a-f]{12})", re.I)
_MODEL = re.compile(r"[a-z0-9][a-z0-9._/-]{0,31}", re.I)
_ACTIVE_MEMBER = re.compile(r'"active"\s*:\s*"[01]"(?=\s*[,}])')
_MAX_BYTES = 128 * 1024
_TIMEOUT = ClientTimeout(total=5)
_HELP_INTERVAL = 300


class CelloError(Exception):
    """The module could not be reached or verified."""


class NotCelloError(CelloError):
    """The response does not identify this Cello."""


class IncompleteStatusError(NotCelloError):
    """An unreadable status document does not identify a different device."""


class UnsupportedControlError(CelloError):
    """The requested command is absent or cannot be applied to this channel."""


async def _send_once(request: ClientRequest, handler: ClientHandlerType) -> ClientResponse:
    # Actuators use GET. Prevent aiohttp's automatic retry of a disconnected GET.
    try:
        return await handler(request)
    except (ClientOSError, ServerDisconnectedError) as err:
        raise CelloError("Cello command delivery is unconfirmed. The action may have run.") from err


@dataclass(frozen=True)
class ThermostatStatus:
    target_temperature: float | None
    current_temperature: float | None
    mode: str | None
    modes: tuple[str, ...]
    can_set_temperature: bool
    action: str | None


@dataclass(frozen=True)
class ShutterStatus:
    name: str | None
    position: int | None
    tilt: int | None
    state: str | None
    commands: frozenset[str]
    time_up: float | None
    time_down: float | None
    time_tilt_open: float | None
    time_tilt_close: float | None

    @property
    def has_slats(self) -> bool:
        """Shades can report a placeholder act_lam even without calibrated slats."""
        return (
            self.tilt is not None
            and (self.time_tilt_open or 0) > 0
            and (self.time_tilt_close or 0) > 0
        )


@dataclass(frozen=True)
class CelloStatus:
    model: str
    mac: str
    relays: dict[int, bool | None]
    relay_names: dict[int, str]
    dimmers: dict[int, int | None]
    dimmer_names: dict[int, str]
    shutters: dict[int, ShutterStatus]
    thermostat: ThermostatStatus | None
    central_commands: frozenset[str]
    measurements: dict[str, float] = field(default_factory=dict)


Commands = dict[str, frozenset[str]]
IdentityCheck = Callable[[CelloStatus], None]


def parse_help(text: str) -> Commands:
    """Read command examples from the manufacturer's /help page. Never follow its links."""
    commands: dict[str, set[str]] = {}
    text = unescape(text)
    for name, value in _COMMAND_EXAMPLE.findall(text):
        commands.setdefault(name, set()).add(value)
    if not commands and not re.search(r"(?:^|[\s>\"'])/rest(?=[\s<\"']|$)", text):
        raise CelloError("The Cello /help response contains no REST command examples")
    return {name: frozenset(values) for name, values in commands.items()}


def _number(value: object) -> float | None:
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _percent(value: object, *, inverted: bool = False) -> int | None:
    number = _number(value)
    if number is None or not 0 <= number <= 100:
        return None
    return math.floor((100 - number if inverted else number) + 0.5)


def _duration(value: object) -> float | None:
    number = _number(value)
    return number if number is not None and number > 0 else None


def _temperature(value: object) -> float | None:
    number = _number(value)
    return number if number is not None and -50 <= number <= 100 else None


def _name(block: dict) -> str | None:
    text = block.get("text")
    if not isinstance(text, str):
        return None
    return text.strip() or None


def _identity(data: dict) -> tuple[str, str]:
    model, device_id = data.get("device_subtype"), data.get("device_id")
    if (
        data.get("device_type") != "CELLO"
        or not isinstance(model, str)
        or not _MODEL.fullmatch(model)
        or not isinstance(device_id, str)
        or not (match := _DEVICE_ID.fullmatch(device_id))
    ):
        raise NotCelloError("Missing or invalid Cello REST identity")
    return model, bytes.fromhex(match[1]).hex(":")


def _thermostat(data: dict, commands: Commands) -> ThermostatStatus | None:
    director = data.get("director_0")
    if not isinstance(director, dict) or director.get("active") not in ("1", 1):
        return None
    mode = director.get("function")
    if mode not in ("heat", "cool"):
        return None
    examples = commands.get("director_0_function", frozenset())
    modes = tuple(
        value
        for value, flag in (("heat", "mayheating"), ("cool", "maycooling"))
        if mode == value or (value in examples and director.get(flag) in ("1", 1))
    )
    digital_state = director.get("digital_state")
    if digital_state == "on":
        action = "heating" if mode == "heat" else "cooling"
    elif digital_state == "off":
        action = "idle"
    else:
        action = None
    return ThermostatStatus(
        target_temperature=_temperature(director.get("setvalue")),
        current_temperature=_temperature(director.get("isvalue")),
        mode=mode,
        modes=modes,
        can_set_temperature=any(_number(v) is not None for v in commands.get("settemp", ())),
        action=action,
    )


def parse_status(data: dict, commands: Commands) -> CelloStatus:
    """Intersect actual JSON channels with advertised commands; discard unrelated metadata."""
    model, mac = _identity(data)
    # On 1.1.2920, opening decreases both raw percentages toward zero.
    # The up/down commands and motion states already match physical travel.
    reports_closure = data.get("sw_version") == "1.1.2920" and model in ("2S", "1R1S1H")
    relays: dict[int, bool | None] = {}
    dimmers: dict[int, int | None] = {}
    relay_names: dict[int, str] = {}
    dimmer_names: dict[int, str] = {}
    shutters: dict[int, ShutterStatus] = {}
    measurements: dict[str, float] = {}
    for key, block in data.items():
        if not isinstance(block, dict):
            continue
        if _METEO_CHANNEL.fullmatch(key):
            kind, name = block.get("type"), block.get("name")
            if not isinstance(kind, str) or not isinstance(name, str):
                continue
            if definition := _ROOM_MEASUREMENTS.get((kind, name)):
                measurement, minimum, maximum = definition
                value = _number(block.get("value"))
                if value is not None and minimum <= value <= maximum:
                    measurements[measurement] = value
            continue
        if not (match := _CHANNEL.fullmatch(key)):
            continue
        kind, channel = match[1], int(match[2])
        examples = commands.get(key, frozenset())
        name = _name(block)
        if kind == "relais" and {"on", "off"} <= examples:
            state = block.get("state")
            relays[channel] = state == "on" if state in ("on", "off") else None
            if name:
                relay_names[channel] = name
        elif kind == "dimmer" and {"0", "100"} <= examples:
            # Firmware also serializes a blank, untyped placeholder for absent dimmers.
            if not (name or block.get("type")):
                continue
            dimmers[channel] = _percent(block.get("value"))
            if name:
                dimmer_names[channel] = name
        elif kind == "shutter" and block.get("active") in ("1", 1):
            direction = block.get("state")
            shutters[channel] = ShutterStatus(
                name=name,
                position=_percent(block.get("act_pos"), inverted=reports_closure),
                tilt=_percent(block.get("act_lam"), inverted=reports_closure),
                state=direction if direction in ("up", "down", "stop") else None,
                commands=_SHUTTER_COMMANDS & examples,
                time_up=_duration(block.get("time_up")),
                time_down=_duration(block.get("time_dn")),
                time_tilt_open=_duration(block.get("time_lam_open")),
                time_tilt_close=_duration(block.get("time_lam_close")),
            )
    return CelloStatus(
        model, mac, relays, relay_names, dimmers, dimmer_names, shutters,
        _thermostat(data, commands),
        frozenset(CENTRAL_COMMANDS) & commands.get("central", frozenset()), measurements,
    )


def _object_without_duplicates(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise NotCelloError("Cello JSON contains ambiguous duplicate fields")
    return result


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def _missing_shutter_comma(text: str, pos: int) -> bool:
    """Recognize the Cello 2S's missing separator after a moving shutter state."""
    if not _ACTIVE_MEMBER.match(text, pos):
        return False
    # Closing the two open objects at the decoder's failure point lets the
    # JSON parser identify the exact channel even with quoted braces in names.
    try:
        prefix = json.loads(text[:pos] + "}}", object_pairs_hook=_object_without_duplicates)
    except (ValueError, RecursionError):
        return False
    if not isinstance(prefix, dict) or not prefix:
        return False
    key = next(reversed(prefix))
    channel = _CHANNEL.fullmatch(key)
    block = prefix[key]
    return (
        channel is not None and channel[1] == "shutter"
        and isinstance(block, dict) and bool(block) and next(reversed(block)) == "state"
        and block["state"] in ("up", "down")
    )


def _status_document(body: bytes) -> dict:
    text = _decode(body)
    error = "Malformed Cello REST JSON"
    for _ in range(8):
        try:
            data = json.loads(text, object_pairs_hook=_object_without_duplicates)
        except json.JSONDecodeError as err:
            error = f"Malformed Cello REST JSON at line {err.lineno}, column {err.colno}"
            if err.msg == "Expecting ',' delimiter" and _missing_shutter_comma(text, err.pos):
                text = text[:err.pos] + "," + text[err.pos:]
                continue
            # The S36TX writes a trailing comma after the last object member.
            comma = err.pos
            if (
                err.msg == "Expecting property name enclosed in double quotes"
                and text[comma : comma + 1] == "}"
            ):
                # Pre-3.13 decoders point at the closing brace instead.
                comma = len(text[:comma].rstrip(" \t\n\r")) - 1
            elif err.msg != "Illegal trailing comma before end of object":
                break
            before = text[:comma].rstrip(" \t\n\r")
            if (
                comma < 0
                or text[comma : comma + 1] != ","
                or not text[comma + 1 :].lstrip(" \t\n\r").startswith("}")
                or not before
                or before[-1] in "{[,:"
            ):
                break
            text = text[:comma] + text[comma + 1 :]
            continue
        except (ValueError, RecursionError):
            break
        if isinstance(data, dict):
            return data
        break
    if text.lstrip().startswith("{") or not text.strip():
        raise IncompleteStatusError(error)
    raise NotCelloError(error)


class CelloClient:
    def __init__(self, session: ClientSession, host: str, *, expected_mac: str | None = None) -> None:
        try:
            ip = IPv4Address(host)
        except ValueError as err:
            raise CelloError("Expected a local IPv4 address") from err
        if not ip.is_private or any((ip.is_loopback, ip.is_unspecified, ip.is_reserved, ip.is_multicast)):
            raise CelloError("Expected a local unicast IPv4 address")
        self.host = str(ip)
        self.expected_mac = expected_mac.lower() if expected_mac else None
        self._session = session
        self._help_key: tuple | None = None
        self._commands: Commands = {}
        self._help_until = 0.0

    async def _request(
        self, path: str, *, action: bool = False, read_action_body: bool = False
    ) -> bytes:
        accepted = False
        try:
            async with self._session.get(
                f"http://{self.host}/{path}",
                timeout=_TIMEOUT,
                allow_redirects=False,
                middlewares=(_send_once,) if action else None,
            ) as response:
                if response.status != 200:
                    raise CelloError(f"Cello returned HTTP {response.status}")
                accepted = True
                if action and not read_action_body:
                    # Accept headers without waiting for a full JSON/HTML body before a timed stop.
                    return b""
                body = bytearray()
                async for chunk in response.content.iter_chunked(8192):
                    if len(body) + len(chunk) > _MAX_BYTES:
                        if read_action_body:
                            return b""
                        raise CelloError("Cello response exceeds size limit")
                    body.extend(chunk)
                return bytes(body)
        except (ClientError, asyncio.TimeoutError) as err:
            if accepted and read_action_body:
                # The device accepted the write. Confirm a broken body with a read only.
                return b""
            if action:
                raise CelloError(
                    "Cello command delivery is unconfirmed. The action may have run."
                ) from err
            raise CelloError(f"Cannot read Cello at {self.host}") from err

    async def async_read(self) -> CelloStatus:
        data = _status_document(await self._request("rest"))
        model, mac = _identity(data)
        if self.expected_mac and self.expected_mac != mac:
            raise NotCelloError("Cello MAC does not match the configured device")
        key = (model, mac, data.get("sw_version"))
        if self._help_key != key or monotonic() >= self._help_until:
            self._commands = parse_help(_decode(await self._request("help")))
            self._help_key = key
            self._help_until = monotonic() + _HELP_INTERVAL
        return parse_status(data, self._commands)

    async def _verified(
        self, check_identity: IdentityCheck | None, status: CelloStatus | None = None
    ) -> CelloStatus:
        if status is None:
            status = await self.async_read()
        elif self.expected_mac and self.expected_mac != status.mac:
            raise NotCelloError("Cello MAC does not match the configured device")
        if check_identity:
            check_identity(status)
        return status

    async def _write(self, name: str, value: str) -> None:
        # Callers construct a single allowlisted parameter from verified local channels.
        await self._request(f"rest?{name}={value}", action=True)

    async def _write_and_read(
        self, name: str, value: str, check_identity: IdentityCheck | None
    ) -> CelloStatus:
        await self._write(name, value)
        return await self._verified(check_identity)

    def _light_response(self, body: bytes, before: CelloStatus) -> CelloStatus | None:
        """Recognise a full status document returned by a light command."""
        try:
            data = _status_document(body)
        except NotCelloError:
            return None
        if not {"device_type", "device_subtype", "device_id"} <= data.keys():
            return None
        model, mac = _identity(data)
        if (model, mac) != (before.model, before.mac):
            raise NotCelloError("Cello model or MAC changed in the command response")
        firmware = data.get("sw_version")
        if (
            not isinstance(firmware, str) or not firmware
            or self._help_key != (model, mac, firmware) or monotonic() >= self._help_until
        ):
            return None
        status = parse_status(data, self._commands)
        if (
            not before.relays.keys() <= status.relays.keys()
            or not before.dimmers.keys() <= status.dimmers.keys()
            or not before.shutters.keys() <= status.shutters.keys()
            or not before.measurements.keys() <= status.measurements.keys()
            or (before.thermostat is not None and status.thermostat is None)
        ):
            return None
        return status

    async def _write_light(
        self, name: str, value: str, before: CelloStatus, check_identity: IdentityCheck | None,
        matches: Callable[[CelloStatus], bool],
    ) -> CelloStatus:
        body = await self._request(f"rest?{name}={value}", action=True, read_action_body=True)
        status = self._light_response(body, before)
        if status is None or not matches(status):
            status = await self.async_read()
            if (status.model, status.mac) != (before.model, before.mac):
                raise NotCelloError("Cello model or MAC changed during the command")
        return await self._verified(check_identity, status)

    async def async_set_relay(
        self, channel: int, on: bool, *, check_identity: IdentityCheck | None = None,
        status: CelloStatus | None = None,
    ) -> CelloStatus:
        status = await self._verified(check_identity, status)
        if type(channel) is not int or type(on) is not bool or channel not in status.relays:
            raise UnsupportedControlError("The requested relay is unavailable")
        return await self._write_light(
            f"relais_{channel}", "on" if on else "off", status, check_identity,
            lambda reply: reply.relays.get(channel) is on,
        )

    async def async_set_dimmer(
        self, channel: int, percent: int, *, check_identity: IdentityCheck | None = None,
        status: CelloStatus | None = None,
    ) -> CelloStatus:
        status = await self._verified(check_identity, status)
        if (
            type(channel) is not int or channel not in status.dimmers
            or type(percent) is not int or not 0 <= percent <= 100
        ):
            raise UnsupportedControlError("Invalid dimmer channel or brightness")
        return await self._write_light(
            f"dimmer_{channel}", str(percent), status, check_identity,
            lambda reply: reply.dimmers.get(channel) == percent,
        )

    async def async_send_shutter(
        self, channel: int, direction: str, *, status: CelloStatus,
        check_identity: IdentityCheck | None = None,
    ) -> None:
        """Dispatch once against a verified snapshot, including the coordinator's timely stop."""
        if self.expected_mac and status.mac != self.expected_mac:
            raise NotCelloError("Cello MAC does not match the configured device")
        if check_identity:
            check_identity(status)
        if (
            type(channel) is not int
            or not (shutter := status.shutters.get(channel))
            or direction not in shutter.commands
        ):
            raise UnsupportedControlError("The requested shutter command is unavailable")
        await self._write(f"shutter_{channel}", direction)

    async def async_shutter(
        self, channel: int, direction: str, *, check_identity: IdentityCheck | None = None,
        status: CelloStatus | None = None,
    ) -> CelloStatus:
        status = await self._verified(check_identity, status)
        await self.async_send_shutter(channel, direction, status=status, check_identity=check_identity)
        return await self._verified(check_identity)

    async def async_press_central(
        self, command: str, *, check_identity: IdentityCheck | None = None
    ) -> CelloStatus:
        status = await self._verified(check_identity)
        if command not in status.central_commands:
            raise UnsupportedControlError("The requested central command is unavailable")
        return await self._write_and_read("central", command, check_identity)

    async def async_set_mode(
        self, mode: str, *, check_identity: IdentityCheck | None = None
    ) -> CelloStatus:
        status = await self._verified(check_identity)
        thermostat = status.thermostat
        if not thermostat or mode not in thermostat.modes:
            raise UnsupportedControlError("Cello does not offer this thermostat mode")
        if mode == thermostat.mode:
            return status
        return await self._write_and_read("director_0_function", mode, check_identity)

    async def async_set_temperature(
        self, value: float, mode: str | None = None, *, check_identity: IdentityCheck | None = None
    ) -> CelloStatus:
        if (
            type(value) not in (int, float)
            or not MIN_TEMPERATURE <= value <= MAX_TEMPERATURE
            or value % TEMPERATURE_STEP
        ):
            raise UnsupportedControlError("Choose a temperature from 16 to 28 °C in 0.5 °C steps")
        status = await self._verified(check_identity)
        thermostat = status.thermostat
        if not thermostat or not thermostat.can_set_temperature:
            raise UnsupportedControlError("The Cello thermostat cannot accept a setpoint")
        if mode is not None and mode not in thermostat.modes:
            raise UnsupportedControlError("Cello does not offer this thermostat mode")
        if mode is not None and mode != thermostat.mode:
            status = await self._write_and_read("director_0_function", mode, check_identity)
            thermostat = status.thermostat
            if not thermostat or thermostat.mode != mode or not thermostat.can_set_temperature:
                raise UnsupportedControlError("The requested thermostat mode was not confirmed")
        return await self._write_and_read("settemp", f"{value:g}", check_identity)
