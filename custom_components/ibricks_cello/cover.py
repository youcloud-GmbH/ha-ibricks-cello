"""Cello blinds and shades with device-reported position and tilt."""

from typing import Any

from homeassistant.components.cover import (
    ATTR_POSITION,
    ATTR_TILT_POSITION,
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .client import ShutterStatus
from .entity import CelloEntity, add_channels


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    add_channels(
        entry,
        async_add_entities,
        lambda status: status.shutters,
        lambda channel: [CelloBlind(entry, channel)],
    )


class CelloBlind(CelloEntity, CoverEntity):
    """A cover using the Cello's reported travel and slat positions."""

    _attr_translation_key = "blind"

    def __init__(self, entry: ConfigEntry, channel: int) -> None:
        super().__init__(entry, channel, f"shutter_{channel}")
        if name := self.coordinator.data.shutters[channel].name:
            self._attr_name = name

    @property
    def _shutter(self) -> ShutterStatus | None:
        return self.coordinator.data.shutters.get(self.channel)

    @property
    def device_class(self) -> CoverDeviceClass | None:
        if (shutter := self._shutter) is None:
            return None
        return CoverDeviceClass.BLIND if shutter.has_slats else CoverDeviceClass.SHADE

    @property
    def available(self) -> bool:
        return super().available and self._shutter is not None

    @property
    def supported_features(self) -> CoverEntityFeature:
        flags = CoverEntityFeature(0)
        if (shutter := self._shutter) is None:
            return flags
        if "up" in shutter.commands:
            flags |= CoverEntityFeature.OPEN
        if "down" in shutter.commands:
            flags |= CoverEntityFeature.CLOSE
        if "stop" in shutter.commands:
            flags |= CoverEntityFeature.STOP
        if self.coordinator.supports_position(self.channel):
            flags |= CoverEntityFeature.SET_POSITION
        if self.coordinator.supports_tilt(self.channel):
            flags |= CoverEntityFeature.SET_TILT_POSITION
        return flags

    @property
    def current_cover_position(self) -> int | None:
        return shutter.position if (shutter := self._shutter) else None

    @property
    def current_cover_tilt_position(self) -> int | None:
        if (shutter := self._shutter) and shutter.has_slats:
            return shutter.tilt
        return None

    @property
    def is_closed(self) -> bool | None:
        position = self.current_cover_position
        return position == 0 if position is not None else None

    @property
    def is_opening(self) -> bool | None:
        if (shutter := self._shutter) is None or shutter.state is None:
            return None
        return shutter.state == "up" and shutter.position != 100

    @property
    def is_closing(self) -> bool | None:
        if (shutter := self._shutter) is None or shutter.state is None:
            return None
        return shutter.state == "down" and shutter.position != 0

    async def async_open_cover(self, **kwargs: Any) -> None:
        await self.coordinator.async_shutter(self.channel, "up")

    async def async_close_cover(self, **kwargs: Any) -> None:
        await self.coordinator.async_shutter(self.channel, "down")

    async def async_stop_cover(self, **kwargs: Any) -> None:
        await self.coordinator.async_shutter(self.channel, "stop")

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_position(self.channel, kwargs[ATTR_POSITION])

    async def async_set_cover_tilt_position(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_tilt(self.channel, kwargs[ATTR_TILT_POSITION])
