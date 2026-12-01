"""Resolve observed addresses and revisit candidates after Wi-Fi association."""

from collections import Counter, defaultdict
from datetime import timedelta
from ipaddress import IPv4Address
import re
from time import monotonic

from homeassistant import config_entries
from homeassistant.components.dhcp import async_discovered_service_info
from homeassistant.const import CONF_HOST, STATE_HOME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from .const import DOMAIN, MANAGER_ID
from .legacy import has_yaml_relays


def normalized_mac(value: str | None) -> str | None:
    """Return a registry-format MAC only for a complete hardware address."""
    if isinstance(value, str) and re.fullmatch(
        r"(?:[0-9a-fA-F]{12}|(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2})", value
    ):
        return format_mac(value)
    return None


def is_candidate(info: DhcpServiceInfo) -> bool:
    """Recognise the observed Cello prefix, product names and ESP factory names."""
    hostname = info.hostname.lower().split(".", 1)[0]
    return (
        info.macaddress.replace(":", "").upper().startswith("14335C")
        or hostname.startswith(("ibricks", "cello"))
        or re.fullmatch(r"esp[-_][a-f0-9]{6}", hostname) is not None
    )


def _is_lan_host(address: str | None) -> bool:
    if not isinstance(address, str):
        return False
    try:
        ip = IPv4Address(address)
    except ValueError:
        return False
    return ip.is_private and not (
        ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_reserved
    )


def _address_book(
    hass: HomeAssistant,
) -> tuple[dict[str, DhcpServiceInfo], set[str], set[str]]:
    """Resolve MACs to unique LAN addresses from DHCP and enabled UniFi trackers."""
    records = {}
    for info in async_discovered_service_info(hass):
        if (mac := normalized_mac(info.macaddress)) and _is_lan_host(info.ip):
            records[mac] = info

    # A configured UniFi tracker gives live updates even when HA cannot see
    # DHCP broadcasts across VLANs. An offline tracker can retain an old IP.
    registry = er.async_get(hass)
    tracked: dict[str, dict[str, DhcpServiceInfo]] = defaultdict(dict)
    for state in hass.states.async_all("device_tracker"):
        entry = registry.async_get(state.entity_id)
        if entry is None or entry.platform != "unifi":
            continue
        # The entity may temporarily expose no attributes when disconnected.
        # UniFi's client tracker unique ID is "<site>-<colon-delimited MAC>".
        mac = normalized_mac(state.attributes.get("mac")) or normalized_mac(
            entry.unique_id.rsplit("-", 1)[-1]
        )
        if mac is None:
            continue
        host = state.attributes.get("ip")
        active = tracked[mac]
        if state.state == STATE_HOME and _is_lan_host(host):
            cached = records.get(mac)
            hostname = state.attributes.get("host_name") or (
                cached.hostname if cached else ""
            )
            active[host] = DhcpServiceInfo(ip=host, hostname=hostname, macaddress=mac)

    for mac, active in tracked.items():
        records.pop(mac, None)
        if len(active) == 1:
            records[mac] = next(iter(active.values()))

    owners = Counter(info.ip for info in records.values())
    for active in tracked.values():
        if len(active) > 1:
            owners.update(active.keys())
    unique = {mac: info for mac, info in records.items() if owners[info.ip] == 1}
    return unique, set(records) | set(tracked), set(owners)


@callback
def observed_devices(hass: HomeAssistant) -> dict[str, DhcpServiceInfo]:
    """Return only unambiguous, addressable devices."""
    return _address_book(hass)[0]


@callback
def address_matches(hass: HomeAssistant, mac: str, host: str) -> bool | None:
    """Return None only when neither the MAC nor target has a known owner."""
    if not _is_lan_host(host):
        return False
    devices, known_macs, known_hosts = _address_book(hass)
    if info := devices.get(mac):
        return info.ip == host
    if mac in known_macs or host in known_hosts:
        return False
    return None


@callback
def has_current_address(hass: HomeAssistant, mac: str, host: str) -> bool:
    """Check the network's current owner just before using an address."""
    return address_matches(hass, mac, host) is True


class DiscoveryManager:
    """Retry eligible observed devices; never enumerate a network range."""

    def __init__(self, hass: HomeAssistant, entry: config_entries.ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.retry_after: dict[tuple[str, str], float] = {}
        self.running = False

    @callback
    def start(self) -> None:
        self.entry.async_on_unload(
            async_track_time_interval(self.hass, self.schedule, timedelta(seconds=30))
        )
        self.schedule()

    @callback
    def schedule(self, _now=None) -> None:
        if not self.running:
            self.running = True
            self.entry.async_create_background_task(
                self.hass, self._reconcile(), "Discover iBricks Cellos"
            )

    async def _reconcile(self) -> None:
        try:
            await async_reconcile(self.hass)
        finally:
            self.running = False


@callback
def get_manager(hass: HomeAssistant) -> DiscoveryManager | None:
    """Get the active opt-in instance."""
    entry = hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, MANAGER_ID)
    if entry is None or entry.disabled_by or entry.state not in (
        config_entries.ConfigEntryState.SETUP_IN_PROGRESS,
        config_entries.ConfigEntryState.LOADED,
    ):
        return None
    return getattr(entry, "runtime_data", None)


async def async_reconcile(hass: HomeAssistant) -> None:
    """Reconcile the current snapshot as well as events missed during startup."""
    if (manager := get_manager(hass)) is None:
        return
    devices = observed_devices(hass)
    keys = {(mac, info.ip) for mac, info in devices.items()}
    now = monotonic()
    manager.retry_after = {
        key: until
        for key, until in manager.retry_after.items()
        if key in keys and until > now
    }
    for mac, info in devices.items():
        entry = hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, mac)
        if entry and (
            entry.disabled_by
            or entry.source == config_entries.SOURCE_IGNORE
            or entry.data.get(CONF_HOST) == info.ip
        ):
            continue
        if (
            (not entry and not is_candidate(info))
            or (mac, info.ip) in manager.retry_after
            or has_yaml_relays(hass, mac)
        ):
            continue
        await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_DHCP}, data=info
        )
