"""Recognise the active MAC-based YAML package when both integrations are used."""

from homeassistant.config import config_per_platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import slugify

_YAML_MACS = "ibricks_cello_yaml_macs"


@callback
def remember_yaml_relays(hass: HomeAssistant, config: ConfigType) -> None:
    """Match the package's relay actions to their MAC-backed address sensors."""
    address_sensors: dict[str, str] = {}
    used_sensors: set[str] = set()
    for _, block in config_per_platform(config, "template"):
        if not isinstance(block, dict):
            continue
        variables = block.get("variables")
        if isinstance(variables, dict) and isinstance(mac := variables.get("cello_mac"), str):
            mac = format_mac(mac)
            expected_id = f"ibricks_cello_{mac.replace(':', '')}_ip"
            for sensor in _items(block.get("sensor")):
                if sensor.get("unique_id") == expected_id and isinstance(sensor.get("name"), str):
                    sensor_id = sensor.get("default_entity_id") or f"sensor.{slugify(sensor['name'])}"
                    address_sensors[sensor_id] = mac
        for domain in ("switch", "light"):
            for entity in _items(block.get(domain)):
                for action in _items(entity.get("turn_on")):
                    if action.get("action") == "rest_command.ibricks_cello_relais":
                        data = action.get("data")
                        if isinstance(data, dict) and isinstance(data.get("ip_sensor"), str):
                            used_sensors.add(data["ip_sensor"])
    hass.data[_YAML_MACS] = {address_sensors[key] for key in used_sensors & address_sensors.keys()}


def _items(value):
    """Template sections and actions can each be a single mapping or a list."""
    if isinstance(value, dict):
        return (value,)
    if isinstance(value, list):
        return (item for item in value if isinstance(item, dict))
    return ()


@callback
def has_yaml_relays(hass: HomeAssistant, mac: str) -> bool:
    return format_mac(mac) in hass.data.get(_YAML_MACS, ())
