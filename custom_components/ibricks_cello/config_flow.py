"""Opt in to automatic discovery and verify each Cello before adding it."""

from time import monotonic

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_MAC, CONF_MODEL
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from .client import CelloClient, CelloError, NotCelloError
from .const import DOMAIN, MANAGER_ID
from .discovery import (
    get_manager,
    has_current_address,
    is_candidate,
    normalized_mac,
    observed_devices,
)
from .legacy import has_yaml_relays


class CelloConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Configure discovery or one positively identified device."""

    VERSION = 1
    MINOR_VERSION = 4

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        """Start discovery once, or select another network device."""
        manager_entry = self.hass.config_entries.async_entry_for_domain_unique_id(
            DOMAIN, MANAGER_ID
        )
        if manager_entry:
            return await self.async_step_manual()
        await self.async_set_unique_id(MANAGER_ID)
        if user_input is None:
            return self.async_show_form(step_id="user", data_schema=vol.Schema({}))
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title="iBricks Cello Discovery", data={})

    async def async_step_manual(self, user_input=None) -> ConfigFlowResult:
        """An explicit MAC allows a Cello with unfamiliar DHCP identifiers."""
        if get_manager(self.hass) is None:
            return self.async_abort(reason="discovery_disabled")
        devices = observed_devices(self.hass)
        if user_input is not None:
            mac = normalized_mac(user_input[CONF_MAC])
            if info := devices.get(mac):
                return await self._identify(info, manual=True)
            return self.async_abort(reason="address_unconfirmed")
        known = {entry.unique_id for entry in self._async_current_entries()}
        choices = {
            mac: f"{info.hostname or info.ip} ({mac})"
            for mac, info in sorted(devices.items())
            if mac not in known and not has_yaml_relays(self.hass, mac)
        }
        if not choices:
            return self.async_abort(reason="no_candidates")
        return self.async_show_form(
            step_id="manual",
            data_schema=vol.Schema({vol.Required(CONF_MAC): vol.In(choices)}),
        )

    async def async_step_dhcp(self, discovery_info: DhcpServiceInfo) -> ConfigFlowResult:
        """Handle a new device or address reported by Home Assistant."""
        return await self._identify(discovery_info, manual=False)

    async def _identify(
        self, info: DhcpServiceInfo, *, manual: bool
    ) -> ConfigFlowResult:
        mac = normalized_mac(info.macaddress)
        if mac is None:
            return self.async_abort(reason="address_unconfirmed")
        existing = self.hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, mac)
        manager = get_manager(self.hass)
        if manager is None and not existing:
            return self.async_abort(reason="discovery_disabled")
        if has_yaml_relays(self.hass, mac):
            return self.async_abort(reason="uses_yaml")
        if existing and (
            existing.source == config_entries.SOURCE_IGNORE
            or existing.disabled_by
            or existing.data.get(CONF_HOST) == info.ip
        ):
            return self.async_abort(reason="already_configured")
        if not manual and not existing and not is_candidate(info):
            return self.async_abort(reason="not_cello")
        key = (mac, info.ip)
        if not manual and manager and manager.retry_after.get(key, 0) > monotonic():
            return self.async_abort(reason="retry_later")
        if not has_current_address(self.hass, mac, info.ip):
            return self.async_abort(reason="address_unconfirmed")
        await self.async_set_unique_id(mac)
        client = CelloClient(
            async_get_clientsession(self.hass), info.ip, expected_mac=mac
        )
        try:
            status = await client.async_read()
        except NotCelloError:
            if manager:
                manager.retry_after[key] = monotonic() + 1800
            return self.async_abort(reason="not_cello")
        except CelloError:
            if manager:
                manager.retry_after[key] = monotonic() + 30
            return self.async_abort(reason="cannot_connect")
        if not (
            status.relays or status.dimmers or status.shutters or status.thermostat
            or status.central_commands or status.measurements
        ):
            if manager:
                manager.retry_after[key] = monotonic() + 300
            return self.async_abort(reason="no_controls")
        # An IP may have changed hands during the read.
        if not has_current_address(self.hass, mac, info.ip):
            return self.async_abort(reason="address_unconfirmed")
        if not existing and get_manager(self.hass) is None:
            return self.async_abort(reason="discovery_disabled")

        data = {CONF_MAC: mac, CONF_HOST: info.ip, CONF_MODEL: status.model}
        self._abort_if_unique_id_configured(updates=data)
        suffix = mac.replace(":", "")[-6:].upper()
        return self.async_create_entry(title=f"Cello {status.model} · {suffix}", data=data)
