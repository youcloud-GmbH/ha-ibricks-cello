"""Shared identity and discovery of controls on one Cello."""

from collections.abc import Callable, Iterable
from typing import TypeVar

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_MAC
from homeassistant.core import callback
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo, format_mac
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .client import CelloStatus
from .const import DOMAIN
from .coordinator import CelloCoordinator

_ControlKey = TypeVar("_ControlKey", int, str)


class CelloEntity(CoordinatorEntity[CelloCoordinator]):
    """An action or relay belonging to a specific Cello MAC and channel."""

    _attr_has_entity_name = True

    def __init__(self, entry: ConfigEntry, channel: int | None, suffix: str) -> None:
        super().__init__(entry.runtime_data, context=channel)
        if channel is not None:
            self.channel = channel
            self._attr_translation_placeholders = {"number": str(channel + 1)}
        mac = format_mac(entry.data[CONF_MAC])
        self._attr_unique_id = f"{mac.replace(':', '')}_{suffix}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, mac)},
            connections={(CONNECTION_NETWORK_MAC, mac)},
            name=entry.title,
            manufacturer="iBricks",
            model=entry.data["model"],
            configuration_url=f"http://{entry.data[CONF_HOST]}/",
        )


def add_channels(
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    channels: Callable[[CelloStatus], Iterable[_ControlKey]],
    create_entities: Callable[[_ControlKey], Iterable[Entity]],
) -> None:
    """Add newly advertised controls once, including after a configuration change."""
    coordinator: CelloCoordinator = entry.runtime_data
    added: set[_ControlKey] = set()

    @callback
    def add_new() -> None:
        if coordinator.last_update_success:
            new = set(channels(coordinator.data)) - added
            if new:
                added.update(new)
                entities = [
                    entity for channel in sorted(new) for entity in create_entities(channel)
                ]
                async_add_entities(entities)

    add_new()
    entry.async_on_unload(coordinator.async_add_listener(add_new))
