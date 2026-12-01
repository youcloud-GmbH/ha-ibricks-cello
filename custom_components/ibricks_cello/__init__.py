"""Local Home Assistant integration for iBricks Cello modules."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_MAC, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .client import CelloClient
from .const import DOMAIN, MANAGER_ID
from .coordinator import CelloCoordinator
from .discovery import DiscoveryManager
from .legacy import has_yaml_relays, remember_yaml_relays
from .migration import disable_existing_night_light, migrate_controls

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.LIGHT, Platform.SWITCH, Platform.CLIMATE, Platform.COVER, Platform.SENSOR]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Identify relays already managed by the existing YAML package."""
    remember_yaml_relays(hass, config)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Apply the new night-light default to entries from earlier versions."""
    if entry.version != 1 or entry.minor_version > 4:
        return False
    if entry.minor_version < 4:
        disable_existing_night_light(hass, entry)
        hass.config_entries.async_update_entry(entry, minor_version=4)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Start discovery or set up one Cello."""
    if entry.unique_id == MANAGER_ID:
        manager = DiscoveryManager(hass, entry)
        entry.runtime_data = manager
        manager.start()
        return True

    if has_yaml_relays(hass, entry.data[CONF_MAC]):
        # Keep the device and entity registry IDs. HA restores its unloaded
        # entities as unavailable while the YAML controls this device.
        entry.runtime_data = None
        return True

    client = CelloClient(
        async_get_clientsession(hass),
        entry.data[CONF_HOST],
        expected_mac=entry.data[CONF_MAC],
    )
    coordinator = CelloCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    await migrate_controls(hass, entry, coordinator.data)
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload this entry's platforms and registered callbacks."""
    if entry.unique_id == MANAGER_ID or entry.runtime_data is None:
        return True
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
