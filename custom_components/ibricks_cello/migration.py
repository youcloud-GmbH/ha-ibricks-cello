"""Migrate Cello controls in the Home Assistant entity registry."""

import re

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ENTITY_ID, CONF_MAC, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .client import CENTRAL_COMMANDS, CelloStatus
from .const import DOMAIN, NIGHT_LIGHT_CHANNEL


def disable_existing_night_light(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Apply the new opt-in default once to previously registered night lights."""
    if not (mac := entry.data.get(CONF_MAC)):
        return
    registry = er.async_get(hass)
    unique_id = f"{mac.replace(':', '')}_dimmer_{NIGHT_LIGHT_CHANNEL}"
    entity_id = registry.async_get_entity_id(Platform.LIGHT, DOMAIN, unique_id)
    if entity_id is None:
        return
    row = registry.async_get(entity_id)
    if row.config_entry_id == entry.entry_id and row.disabled_by is None:
        registry.async_update_entity(entity_id, disabled_by=er.RegistryEntryDisabler.INTEGRATION)


def helper_sources(hass: HomeAssistant) -> set[str]:
    """Switch as X stores its source as a registry ID or an older entity ID."""
    return {
        source for helper in hass.config_entries.async_entries("switch_as_x")
        if isinstance(source := helper.options.get(CONF_ENTITY_ID), str)
    }


def migrate_controls(hass: HomeAssistant, entry: ConfigEntry, status: CelloStatus) -> None:
    """Only touch 1.x rows belonging to this verified hardware and config entry."""
    registry = er.async_get(hass)
    prefix = entry.data[CONF_MAC].replace(":", "") + "_"
    sources = helper_sources(hass)
    old_buttons = {f"central_{command}" for command in CENTRAL_COMMANDS}
    for source in er.async_entries_for_config_entry(registry, entry.entry_id):
        if source.platform != DOMAIN or not source.unique_id.startswith(prefix):
            continue
        suffix = source.unique_id.removeprefix(prefix)
        if source.domain == Platform.BUTTON and (
            suffix in old_buttons or re.fullmatch(r"shutter_\d+_(up|down)", suffix)
        ):
            registry.async_remove(source.entity_id)
        elif source.domain == Platform.SWITCH and (match := re.fullmatch(r"relais_(\d+)", suffix)):
            if int(match[1]) in status.relays:
                _ensure_native_light(registry, entry, source)
                if source.id not in sources and source.entity_id not in sources:
                    registry.async_remove(source.entity_id)


def _ensure_native_light(
    registry: er.EntityRegistry, entry: ConfigEntry, source: er.RegistryEntry
) -> None:
    """Carry the old Cello switch's customizations over to a new native light."""
    if registry.async_get_entity_id(Platform.LIGHT, DOMAIN, source.unique_id):
        return
    light = registry.async_get_or_create(
        Platform.LIGHT, DOMAIN, source.unique_id, config_entry=entry,
        suggested_object_id=source.entity_id.split(".", 1)[1], device_id=source.device_id,
        disabled_by=source.disabled_by, has_entity_name=True,
    )
    registry.async_update_entity(
        light.entity_id, name=source.name, icon=source.icon, area_id=source.area_id,
        aliases=list(source.aliases), labels=set(source.labels),
        hidden_by=source.hidden_by if source.hidden_by == er.RegistryEntryHider.USER else None,
    )
    for assistant in ("conversation", "cloud.alexa", "cloud.google_assistant"):
        if assistant in source.options:
            registry.async_update_entity_options(light.entity_id, assistant, source.options[assistant])
