"""Explicitly replace one user-selected Switch as X light with a native Cello light."""

import asyncio
from dataclasses import dataclass
import re

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_ENTITY_ID, CONF_MAC, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN

_HELPER = "switch_as_x"
_LOCK_KEY = f"{DOMAIN}_adopt_helper_lock"


@dataclass(frozen=True)
class AdoptionCandidate:
    """Identities shown in the confirmation, including IDs for stale-selection checks."""

    helper_entry_id: str
    helper_title: str
    helper_entity_id: str
    source_entity_id: str
    native_entity_id: str | None
    helper_registry_id: str
    helper_unique_id: str
    helper_device_id: str | None
    source_registry_id: str
    source_unique_id: str
    source_device_id: str | None
    native_registry_id: str | None


def _candidates(
    hass: HomeAssistant, entry: ConfigEntry, state: ConfigEntryState,
    channels: set[int],
) -> dict[str, AdoptionCandidate]:
    """Match only simple, unambiguous, enabled wrappers for a verified relay."""
    result = {}
    mac = entry.data.get(CONF_MAC)
    if (
        not mac or entry.disabled_by or entry.state != state
        or hass.config_entries.async_get_entry(entry.entry_id) is not entry
    ):
        return result
    registry = er.async_get(hass)
    helpers = hass.config_entries.async_entries(_HELPER)
    prefix = mac.replace(":", "") + "_relais_"
    for source in er.async_entries_for_config_entry(registry, entry.entry_id):
        if source.platform != DOMAIN or source.domain != Platform.SWITCH or source.disabled_by:
            continue
        if not (match := re.fullmatch(re.escape(prefix) + r"(\d+)", source.unique_id)):
            continue
        if int(match[1]) not in channels:
            continue
        wrappers = [
            helper for helper in helpers
            if helper.options.get(CONF_ENTITY_ID) in (source.entity_id, source.id)
        ]
        if len(wrappers) != 1:
            continue
        helper = wrappers[0]
        if (
            helper.state != state or helper.disabled_by
            or helper.options.get("target_domain") != Platform.LIGHT
            or helper.options.get("invert")
        ):
            continue
        rows = er.async_entries_for_config_entry(registry, helper.entry_id)
        if len(rows) != 1:
            continue
        light = rows[0]
        if (
            light.domain != Platform.LIGHT or light.platform != _HELPER or light.disabled_by
            or light.unique_id != helper.entry_id
        ):
            continue
        native_id = registry.async_get_entity_id(Platform.LIGHT, DOMAIN, source.unique_id)
        native = registry.async_get(native_id) if native_id else None
        if native and native.config_entry_id != entry.entry_id:
            continue
        result[helper.entry_id] = AdoptionCandidate(
            helper.entry_id, helper.title, light.entity_id, source.entity_id, native_id,
            light.id, light.unique_id, light.device_id, source.id, source.unique_id,
            source.device_id, native.id if native else None,
        )
    return result


def adoption_candidates(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, AdoptionCandidate]:
    """List confirmed relay/helper pairs for the options UI, without making changes."""
    if not entry.data.get(CONF_MAC) or entry.state != ConfigEntryState.LOADED:
        return {}
    coordinator = getattr(entry, "runtime_data", None)
    if coordinator is None or not coordinator.last_update_success or coordinator.data is None:
        return {}
    return _candidates(hass, entry, ConfigEntryState.LOADED, set(coordinator.data.relays))


async def async_adopt_helper(
    hass: HomeAssistant, entry: ConfigEntry, candidate: AdoptionCandidate,
) -> None:
    """Replace only the exact helper the user just confirmed in the options flow."""
    lock = hass.data.setdefault(_LOCK_KEY, asyncio.Lock())
    async with lock:
        if adoption_candidates(hass, entry).get(candidate.helper_entry_id) != candidate:
            raise HomeAssistantError("The selected Cello relay or light helper changed")
        helper = hass.config_entries.async_get_known_entry(candidate.helper_entry_id)
        channels = set(entry.runtime_data.data.relays)
        unloaded = []
        try:
            for item in (helper, entry):
                if not await hass.config_entries.async_unload(item.entry_id):
                    raise HomeAssistantError(f"Could not unload {item.title}")
                unloaded.append(item)
            if (
                entry.setup_lock.locked() or helper.setup_lock.locked()
                or _candidates(hass, entry, ConfigEntryState.NOT_LOADED, channels)
                .get(candidate.helper_entry_id) != candidate
            ):
                raise HomeAssistantError("The selected Cello relay or light helper changed")
            await _transfer(hass, entry, candidate)
        except HomeAssistantError:
            raise
        except Exception as err:
            raise HomeAssistantError("The selected entities could not be replaced") from err
        finally:
            # Bring back each entry we unloaded and that still exists. Restore the
            # Cello first so a retained helper can bind to its source switch.
            failed = []
            for item in reversed(unloaded):
                if (
                    hass.config_entries.async_get_entry(item.entry_id) is item
                    and item.state == ConfigEntryState.NOT_LOADED and not item.disabled_by
                ):
                    try:
                        if not await hass.config_entries.async_setup(item.entry_id):
                            failed.append(item.title)
                    except Exception:
                        failed.append(item.title)
            if failed:
                raise HomeAssistantError("Reload required for: " + ", ".join(failed))


async def _transfer(
    hass: HomeAssistant, entry: ConfigEntry, candidate: AdoptionCandidate,
) -> None:
    """Keep both rows reversible until Home Assistant removes the selected helper."""
    registry = er.async_get(hass)
    native_id = candidate.native_entity_id
    backup_unique_id = f"helper_adoption_{candidate.native_registry_id}"
    if native_id and registry.async_get_entity_id(Platform.LIGHT, DOMAIN, backup_unique_id):
        raise HomeAssistantError("Cannot reserve the native Cello light during replacement")
    if native_id:
        registry.async_update_entity(native_id, new_unique_id=backup_unique_id)
    try:
        registry.async_update_entity_platform(
            candidate.helper_entity_id, DOMAIN, new_config_entry_id=entry.entry_id,
            new_unique_id=candidate.source_unique_id, new_device_id=candidate.source_device_id,
        )
        try:
            await hass.config_entries.async_remove(candidate.helper_entry_id)
            if hass.config_entries.async_get_entry(candidate.helper_entry_id) is not None:
                raise HomeAssistantError("Home Assistant could not remove the selected light helper")
        finally:
            if hass.config_entries.async_get_entry(candidate.helper_entry_id) is not None:
                # The entity may have been renamed while HA was removing the
                # helper. Look it up by registry UUID so we never move another row.
                adopted = registry.async_get(candidate.helper_registry_id)
                if (
                    adopted is None or adopted.config_entry_id != entry.entry_id
                    or adopted.unique_id != candidate.source_unique_id or adopted.platform != DOMAIN
                ):
                    raise HomeAssistantError("The adopted entity changed during helper removal")
                registry.async_update_entity_platform(
                    adopted.entity_id, _HELPER, new_config_entry_id=candidate.helper_entry_id,
                    new_unique_id=candidate.helper_unique_id, new_device_id=candidate.helper_device_id,
                )
    finally:
        # A failed helper removal may have already committed. The registry is
        # authoritative. Delete only the matching parked native row on commit.
        if native_id and (parked_id := registry.async_get_entity_id(Platform.LIGHT, DOMAIN, backup_unique_id)):
            parked = registry.async_get(parked_id)
            if parked.id == candidate.native_registry_id and parked.config_entry_id == entry.entry_id:
                if hass.config_entries.async_get_entry(candidate.helper_entry_id) is None:
                    registry.async_remove(parked_id)
                else:
                    registry.async_update_entity(parked_id, new_unique_id=candidate.source_unique_id)
