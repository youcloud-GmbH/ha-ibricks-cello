"""Migrate Cello controls in the Home Assistant entity registry."""

import re

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_ENTITY_ID, CONF_MAC, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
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


async def migrate_controls(hass: HomeAssistant, entry: ConfigEntry, status: CelloStatus) -> None:
    """Only touch 1.x rows belonging to this verified hardware and config entry."""
    registry = er.async_get(hass)
    prefix = entry.data[CONF_MAC].replace(":", "") + "_"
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
                await _migrate_relay(hass, registry, entry, source)


async def _migrate_relay(hass, registry, entry, source) -> None:
    """Preserve the ID, room, name and HomeKit identity of an existing light helper."""
    wrappers = [
        helper for helper in hass.config_entries.async_entries("switch_as_x")
        if helper.options.get(CONF_ENTITY_ID) in (source.entity_id, source.id)
    ]
    native = registry.async_get_entity_id(Platform.LIGHT, DOMAIN, source.unique_id)
    if wrappers:
        if len(wrappers) != 1:
            return
        helper = wrappers[0]
        if helper.options.get("target_domain") != Platform.LIGHT or helper.options.get("invert"):
            return
        rows = er.async_entries_for_config_entry(registry, helper.entry_id)
        if native and not rows:
            # Resume after the light was adopted but its empty helper still exists.
            await hass.config_entries.async_remove(helper.entry_id)
        elif len(rows) == 1 and not native:
            light = rows[0]
            if light.domain != Platform.LIGHT or light.platform != "switch_as_x" or helper.disabled_by:
                return
            if helper.state != ConfigEntryState.NOT_LOADED:
                if not helper.state.recoverable or not await hass.config_entries.async_unload(helper.entry_id):
                    raise ConfigEntryNotReady("Waiting for the existing Cello light helper to unload")
            registry.async_update_entity_platform(
                light.entity_id, DOMAIN, new_config_entry_id=entry.entry_id,
                new_unique_id=source.unique_id, new_device_id=source.device_id,
            )
            await hass.config_entries.async_remove(helper.entry_id)
        else:
            # Keep a source used by a custom helper; the new native light is independent.
            return
    elif not native:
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
    registry.async_remove(source.entity_id)
