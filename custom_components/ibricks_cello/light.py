"""Lights controlled by Cello relay and dimmer outputs."""

from typing import Any

from homeassistant.components.light import ATTR_BRIGHTNESS, ColorMode, LightEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import NIGHT_LIGHT_CHANNEL
from .entity import CelloEntity, add_channels


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    add_channels(
        entry, async_add_entities, lambda status: status.relays,
        lambda channel: [CelloRelayLight(entry, channel)],
    )
    add_channels(
        entry, async_add_entities, lambda status: status.dimmers,
        lambda channel: [CelloDimmerLight(entry, channel)],
    )


class CelloRelayLight(CelloEntity, LightEntity):
    """A light with an independent physical relay."""

    _attr_translation_key = "relay"
    _attr_supported_color_modes = {ColorMode.ONOFF}
    _attr_color_mode = ColorMode.ONOFF

    def __init__(self, entry: ConfigEntry, channel: int) -> None:
        super().__init__(entry, channel, f"relais_{channel}")
        if name := self.coordinator.data.relay_names.get(channel):
            self._attr_name = name

    @property
    def available(self) -> bool:
        return super().available and self.channel in self.coordinator.data.relays

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.data.relays.get(self.channel)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_relay(self.channel, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_relay(self.channel, False)


class CelloDimmerLight(CelloEntity, LightEntity):
    """A dimmable light with a reported brightness from 0 to 100 percent."""

    _attr_translation_key = "dimmer"
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}
    _attr_color_mode = ColorMode.BRIGHTNESS

    def __init__(self, entry: ConfigEntry, channel: int) -> None:
        super().__init__(entry, channel, f"dimmer_{channel}")
        self._attr_entity_registry_enabled_default = channel != NIGHT_LIGHT_CHANNEL
        if name := self.coordinator.data.dimmer_names.get(channel):
            self._attr_name = name

    @property
    def available(self) -> bool:
        return super().available and self.channel in self.coordinator.data.dimmers

    @property
    def is_on(self) -> bool | None:
        level = self.coordinator.data.dimmers.get(self.channel)
        return level > 0 if level is not None else None

    @property
    def brightness(self) -> int | None:
        level = self.coordinator.data.dimmers.get(self.channel)
        return round(level * 255 / 100) if level is not None else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        if (brightness := kwargs.get(ATTR_BRIGHTNESS)) is None:
            level = self.coordinator.data.dimmers.get(self.channel) or 100
        else:
            level = max(1, round(brightness * 100 / 255)) if brightness else 0
        await self.coordinator.async_set_dimmer(self.channel, level)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_dimmer(self.channel, 0)
