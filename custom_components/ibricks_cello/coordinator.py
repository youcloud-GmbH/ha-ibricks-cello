"""Poll one Cello and drive its documented REST controls."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import (
    CelloClient,
    CelloError,
    CelloStatus,
    IncompleteStatusError,
    NotCelloError,
    ShutterStatus,
    UnsupportedControlError,
)
from .const import DOMAIN
from .discovery import address_matches

_LOGGER = logging.getLogger(__name__)
_IDLE_INTERVAL = timedelta(seconds=2)
_MOVING_INTERVAL = timedelta(seconds=1)
_COMMAND_STATUS_MAX_AGE = 3.0
_FEEDBACK_INTERVAL = 0.5
_STOP_ATTEMPTS = 3
_STOP_IO_TIMEOUT = 1.5
_MAX_SLAT_SECONDS = 10
_MAX_TRAVEL_SECONDS = 15 * 60


@dataclass
class _Movement:
    """State of a locally started, interruptible move to an intermediate position."""

    status: CelloStatus
    direction: str
    target: int
    tilt: bool
    travel: float
    deadline: float
    halt: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None


class CelloCoordinator(DataUpdateCoordinator[CelloStatus]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: CelloClient) -> None:
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=entry.title,
            update_interval=_IDLE_INTERVAL, always_update=False,
        )
        self.client = client
        self._mac = entry.data["mac"]
        self._model = entry.data["model"]
        self._lock = asyncio.Lock()
        self._movements: dict[int, _Movement] = {}
        self._identity_lost = False
        self._last_observation = 0.0
        self._observed_host: str | None = None
        # Central commands affect other Cellos. Serialize new starts against the
        # cancellation of their pending stops; ordinary polling remains concurrent.
        self._admission = hass.data.setdefault(f"{DOMAIN}_shutter_control_lock", asyncio.Lock())
        self._closing = False
        entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, self._on_stop))

    def _check_address(self) -> bool | None:
        owner_matches = address_matches(self.hass, self._mac, self.client.host)
        if owner_matches is False:
            raise NotCelloError("The configured Cello no longer owns this address")
        return owner_matches

    def _check_identity(self, status: CelloStatus) -> None:
        self._check_address()
        if status.mac != self._mac or status.model != self._model:
            raise NotCelloError("The REST response does not identify the configured Cello")

    def _record_observation(self, status: CelloStatus) -> None:
        self._observed_host = self.client.host
        self._last_observation = self.hass.loop.time()
        self._identity_lost = False
        moving = any(s.state in ("up", "down") for s in status.shutters.values())
        self.update_interval = _MOVING_INTERVAL if moving else _IDLE_INTERVAL

    async def _read(self) -> CelloStatus:
        self._observed_host = None
        try:
            self._check_address()
            status = await self.client.async_read()
            self._check_identity(status)
        except NotCelloError as err:
            if not isinstance(err, IncompleteStatusError):
                self._identity_lost = True
            raise
        self._record_observation(status)
        return status

    async def _async_update_data(self) -> CelloStatus:
        async with self._lock:
            try:
                return await self._read()
            except CelloError as err:
                raise UpdateFailed(str(err)) from err

    async def _read_and_publish(self) -> CelloStatus:
        async with self._lock:
            status = await self._read()
            self.async_set_updated_data(status)
            return status

    async def _async_command(
        self, command: Callable[..., Awaitable[CelloStatus]], *args, reuse_status: bool = False
    ) -> None:
        async with self._lock:
            if self._closing:
                raise HomeAssistantError("Die Integration wird beendet.")
            observed_host = self._observed_host
            # Only a completed readback can make this observation reusable again.
            self._observed_host = None
            try:
                owner_matches = self._check_address()
                if (
                    reuse_status and owner_matches is True and self.last_update_success
                    and observed_host == self.client.host
                    and self.hass.loop.time() - self._last_observation <= _COMMAND_STATUS_MAX_AGE
                ):
                    status = await command(*args, status=self.data, check_identity=self._check_identity)
                else:
                    status = await command(*args, check_identity=self._check_identity)
                self._check_identity(status)
            except UnsupportedControlError as err:
                raise ServiceValidationError(str(err)) from err
            except CelloError as err:
                if isinstance(err, NotCelloError) and not isinstance(err, IncompleteStatusError):
                    self._identity_lost = True
                self.async_set_update_error(err)
                raise HomeAssistantError(str(err)) from err
            self._record_observation(status)
            self.async_set_updated_data(status)

    async def async_set_relay(self, channel: int, on: bool) -> None:
        await self._async_command(self.client.async_set_relay, channel, on, reuse_status=True)

    async def async_set_dimmer(self, channel: int, percent: int) -> None:
        await self._async_command(self.client.async_set_dimmer, channel, percent, reuse_status=True)

    async def async_set_temperature(self, value: float, mode: str | None = None) -> None:
        await self._async_command(self.client.async_set_temperature, value, mode)

    async def async_set_mode(self, mode: str) -> None:
        await self._async_command(self.client.async_set_mode, mode)

    def _can_target(self, shutter: ShutterStatus | None, tilt: bool) -> bool:
        if not shutter or not {"up", "down", "stop"} <= shutter.commands:
            return False
        if tilt:
            longest_stroke = max(shutter.time_tilt_open or 0, shutter.time_tilt_close or 0)
            return shutter.has_slats and longest_stroke <= _MAX_SLAT_SECONDS
        # Uncalibrated or corrupt timing must not create an unbounded motor timer.
        return (
            shutter.position is not None
            and 0 < (shutter.time_up or 0) <= _MAX_TRAVEL_SECONDS
            and 0 < (shutter.time_down or 0) <= _MAX_TRAVEL_SECONDS
        )

    def supports_position(self, channel: int) -> bool:
        return self._can_target(self.data.shutters.get(channel), False)

    def supports_tilt(self, channel: int) -> bool:
        return self._can_target(self.data.shutters.get(channel), True)

    async def _interrupt(self, channel: int) -> bool:
        if movement := self._movements.get(channel):
            movement.halt.set()
            await asyncio.shield(movement.task)
            return True
        return False

    async def async_shutter(self, channel: int, direction: str) -> None:
        if direction not in ("up", "down", "stop"):
            raise ServiceValidationError("Ungültiger Storenbefehl.")
        async with self._admission:
            interrupted = await self._interrupt(channel)
            shutter = self.data.shutters.get(channel)
            if (interrupted and self.last_update_success and direction == "stop"
                    and shutter and shutter.state == "stop"):
                return
            await self._async_command(self.client.async_shutter, channel, direction, reuse_status=True)

    async def async_press_central(self, command: str) -> None:
        if command not in {"allup", "alldown"}:
            await self._async_command(self.client.async_press_central, command)
            return
        async with self._admission:
            pending = [
                peer._interrupt(channel)
                for entry in self.hass.config_entries.async_entries(DOMAIN)
                if isinstance(peer := getattr(entry, "runtime_data", None), CelloCoordinator)
                for channel in list(peer._movements)
            ]
            await asyncio.gather(*pending)
            await self._async_command(self.client.async_press_central, command)

    async def async_set_position(self, channel: int, position: int) -> None:
        await self._set_target(channel, position, tilt=False)

    async def async_set_tilt(self, channel: int, position: int) -> None:
        await self._set_target(channel, position, tilt=True)

    def _target_shutter(self, status: CelloStatus, channel: int, tilt: bool) -> ShutterStatus:
        shutter = status.shutters.get(channel)
        if shutter is None or not self._can_target(shutter, tilt):
            raise UnsupportedControlError("Rückmeldung, Fahrzeit oder Stoppbefehl fehlen.")
        return shutter

    async def _read_start_position(self) -> CelloStatus:
        # A partial reply or network error before dispatch is safe to read again.
        try:
            return await self._read_and_publish()
        except IncompleteStatusError:
            pass
        except NotCelloError:
            raise
        except CelloError:
            pass
        return await self._read_and_publish()

    async def _set_target(self, channel: int, target: int, *, tilt: bool) -> None:
        if type(target) is not int or not 0 <= target <= 100:
            raise ServiceValidationError("Die Zielposition muss zwischen 0 und 100 liegen.")
        if not tilt and target in (0, 100):
            await self.async_shutter(channel, "up" if target == 100 else "down")
            return
        async with self._admission:
            if self._closing:
                raise HomeAssistantError("Die Integration wird beendet.")
            try:
                status = await self._read_start_position()
                shutter = self._target_shutter(status, channel, tilt)
                pending = self._movements.get(channel)
                if (pending and not pending.halt.is_set() and shutter.state == pending.direction
                        and (pending.target, pending.tilt) == (target, tilt)):
                    return
                # An unsupported tilt request must not stop a valid height move.
                if await self._interrupt(channel):
                    status = await self._read_start_position()
                    shutter = self._target_shutter(status, channel, tilt)
                if not tilt and shutter.state in ("up", "down"):
                    # A height request supersedes e.g. a previous full-open command.
                    # A slat request is only valid for an already stationary blind.
                    await self._async_command(self.client.async_shutter, channel, "stop")
                    status = self.data
                    shutter = self._target_shutter(status, channel, tilt)
                # Some Cellos keep reporting the last direction at an end stop.
                at_end_stop = (shutter.state, shutter.position) in (("down", 0), ("up", 100))
                if shutter.state != "stop" and (tilt or not at_end_stop):
                    raise UnsupportedControlError("Die Store muss vor der Zieleinstellung stillstehen.")
                current = shutter.tilt if tilt else shutter.position
                if target == current:
                    return
                up = target > current
                if tilt:
                    travel = shutter.time_tilt_open if up else shutter.time_tilt_close
                    allowance = 0
                else:
                    travel = shutter.time_up if up else shutter.time_down
                    # The initial motion can first adjust the slats before height changes.
                    slat_time = (shutter.time_tilt_open if up else shutter.time_tilt_close) or 0
                    allowance = 0
                    if shutter.has_slats and slat_time <= _MAX_SLAT_SECONDS:
                        remaining_tilt = 100 - shutter.tilt if up else shutter.tilt
                        allowance = slat_time * remaining_tilt / 100
                duration = travel * abs(target - current) / 100
                deadline = self.hass.loop.time() + duration + allowance
                move = _Movement(status, "up" if up else "down", target, tilt, travel, deadline)
                try:
                    # A slow initial HTTP response must not postpone the scheduled STOP.
                    async with asyncio.timeout_at(deadline):
                        await self._send(channel, move.direction, status)
                except (UnsupportedControlError, NotCelloError):
                    raise
                except (TimeoutError, CelloError, asyncio.CancelledError):
                    await self._stop_and_read(channel, move)
                    raise
                self._movements[channel] = move
                move.task = self.hass.async_create_background_task(
                    self._finish_move(channel, move), f"Cello {self._mac} shutter {channel} stop"
                )
            except UnsupportedControlError as err:
                raise ServiceValidationError(str(err)) from err
            except (CelloError, TimeoutError) as err:
                self.async_set_update_error(err)
                raise HomeAssistantError("Die Storenfahrt konnte nicht bestätigt werden.") from err

    async def _send(self, channel: int, direction: str, status: CelloStatus) -> None:
        await self.client.async_send_shutter(
            channel, direction, status=status, check_identity=self._check_identity
        )

    async def _stop_and_read(self, channel: int, move: _Movement) -> None:
        # STOP is idempotent. Read back even after a lost acknowledgement, so
        # delivery uncertainty never causes a second movement command.
        error = None
        for attempt in range(_STOP_ATTEMPTS):
            if attempt:
                await asyncio.sleep(0.1 * attempt)
            try:
                owner = self._check_address()
                stale = self.hass.loop.time() - self._last_observation > _FEEDBACK_INTERVAL
                if self._identity_lost or (owner is None and (stale or self._observed_host != self.client.host)):
                    async with asyncio.timeout(_STOP_IO_TIMEOUT):
                        move.status = await self._read_and_publish()
                acknowledged = False
                try:
                    async with asyncio.timeout(_STOP_IO_TIMEOUT):
                        await self._send(channel, "stop", move.status)
                    acknowledged = True
                except (NotCelloError, UnsupportedControlError):
                    raise
                except (TimeoutError, CelloError):
                    pass  # The device may already have stopped.
                async with asyncio.timeout(_STOP_IO_TIMEOUT):
                    move.status = await self._read_and_publish()
                shutter = move.status.shutters.get(channel)
                if shutter and shutter.state == "stop" and acknowledged:
                    return
                if shutter and shutter.state in ("stop", "up", "down") and shutter.state != move.direction:
                    # A lost STOP followed by a stale "stop" or opposite direction
                    # is indistinguishable from a new wall command in one sample.
                    await asyncio.sleep(0.1)
                    async with asyncio.timeout(_STOP_IO_TIMEOUT):
                        move.status = await self._read_and_publish()
                    follow_up = move.status.shutters.get(channel)
                    if follow_up and follow_up.state == shutter.state:
                        return
            except IncompleteStatusError as err:
                error = err
            except (NotCelloError, UnsupportedControlError):
                raise
            except (TimeoutError, CelloError) as err:
                error = err
        raise CelloError("The Cello did not confirm the shutter stop") from error

    async def _finish_move(self, channel: int, move: _Movement) -> None:
        send_stop = True
        try:
            try:
                send_stop = await self._wait_for_target(channel, move)
            except NotCelloError:
                send_stop = False
                raise
            finally:
                if send_stop:
                    await self._stop_and_read(channel, move)
        except CelloError as err:
            self.async_set_update_error(err)
            _LOGGER.warning("Could not confirm shutter %s on %s after movement: %s", channel, self._mac, err)
        finally:
            self._movements.pop(channel, None)

    async def _wait_for_target(self, channel: int, move: _Movement) -> bool:
        """Preserve the stop deadline across failed reads or stale motion reports."""
        opposite_seen = False
        observed_moving = False
        stopped_at = None
        while not move.halt.is_set():
            remaining = move.deadline - self.hass.loop.time()
            if remaining <= 0:
                break
            shutter = move.status.shutters[channel]
            current = shutter.tilt if move.tilt else shutter.position
            eta = move.travel * abs(move.target - current) / 100
            wait = min(_FEEDBACK_INTERVAL, remaining, eta or _FEEDBACK_INTERVAL)
            if opposite_seen or stopped_at is not None:
                wait = min(wait, 0.1)
            try:
                async with asyncio.timeout(wait):
                    await move.halt.wait()
            except TimeoutError:
                pass
            if move.halt.is_set() or self.hass.loop.time() >= move.deadline:
                break
            try:
                async with asyncio.timeout_at(min(move.deadline, self.hass.loop.time() + 1)):
                    status = await self._read_and_publish()
            except IncompleteStatusError:
                continue
            except NotCelloError:
                raise
            except (TimeoutError, CelloError):
                continue
            shutter = status.shutters.get(channel)
            if not shutter or shutter.state is None or (move.tilt and not shutter.has_slats):
                break
            actual = shutter.tilt if move.tilt else shutter.position
            if actual is None:
                break
            move.status = status
            if shutter.state in ("up", "down") and shutter.state != move.direction:
                # One delayed sample can still describe the preceding command.
                if opposite_seen:
                    return False
                opposite_seen = True
                stopped_at = None
                continue
            opposite_seen = False
            if shutter.state == move.direction:
                observed_moving = True
                stopped_at = None
            elif observed_moving:
                # A wall stop ends this target. Preserve an explicit STOP in
                # case stationary readings lag a physically moving drive.
                if stopped_at == actual:
                    break
                stopped_at = actual
            if ((move.direction == "up" and actual >= move.target)
                    or (move.direction == "down" and actual <= move.target)):
                break
        return True

    async def _on_stop(self, _event) -> None:
        await self.async_shutdown()

    async def async_shutdown(self) -> None:
        self._closing = True
        async with self._admission:
            await asyncio.gather(*(self._interrupt(ch) for ch in list(self._movements)))
        await super().async_shutdown()
