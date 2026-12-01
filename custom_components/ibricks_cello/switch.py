"""Optional momentary switches for apartment-wide Cello commands."""

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .entity import CelloEntity, add_channels


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    add_channels(
        entry,
        async_add_entities,
        lambda status: status.central_commands,
        lambda command: [CelloCentralSwitch(entry, command)],
    )
    # A custom helper (e.g. a relay used as a fan) still needs its original
    # source switch. Ordinary relays are registered solely as native lights.
    registry = er.async_get(hass)
    sources = {helper.options.get("entity_id") for helper in hass.config_entries.async_entries("switch_as_x")}
    for channel in entry.runtime_data.data.relays:
        unique_id = f"{entry.data['mac'].replace(':', '')}_relais_{channel}"
        if entity_id := registry.async_get_entity_id("switch", DOMAIN, unique_id):
            source = registry.async_get(entity_id)
            if source.config_entry_id == entry.entry_id and (source.entity_id in sources or source.id in sources):
                async_add_entities([LegacyHelperSource(entry, channel)])


class LegacyHelperSource(CelloEntity, SwitchEntity):
    """A pre-existing switch used by a helper that cannot become a Cello light."""

    def __init__(self, entry: ConfigEntry, channel: int) -> None:
        super().__init__(entry, channel, f"relais_{channel}")
        self._attr_name = self.coordinator.data.relay_names.get(channel) or f"Relais {channel + 1}"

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


class CelloCentralSwitch(CelloEntity, SwitchEntity):
    """A single activation sends one command. Switching off is local."""

    _attr_entity_registry_enabled_default = False
    _attr_is_on = False

    def __init__(self, entry: ConfigEntry, command: str) -> None:
        super().__init__(entry, None, f"central_{command}")
        self._command = command
        self._attr_translation_key = f"central_{command}"

    @property
    def available(self) -> bool:
        return super().available and self._command in self.coordinator.data.central_commands

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._attr_is_on = True
        self.async_write_ha_state()
        try:
            await self.coordinator.async_press_central(self._command)
        finally:
            self._attr_is_on = False
            self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Release the momentary switch without sending a central command."""
        self._attr_is_on = False
