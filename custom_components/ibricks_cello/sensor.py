"""Room measurements reported by the Cello's local REST interface."""

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import CelloEntity, add_channels

SENSORS = {
    "temperature": SensorEntityDescription(
        key="temperature",
        translation_key="temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    "humidity": SensorEntityDescription(
        key="humidity",
        translation_key="humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    "brightness": SensorEntityDescription(
        key="brightness",
        translation_key="brightness",
        icon="mdi:brightness-6",
        # The REST field has no documented unit.
        state_class=SensorStateClass.MEASUREMENT,
    ),
}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    add_channels(
        entry, async_add_entities, lambda status: status.measurements,
        lambda key: [CelloSensor(entry, SENSORS[key])],
    )


class CelloSensor(CelloEntity, SensorEntity):
    _attr_entity_registry_enabled_default = False

    def __init__(self, entry: ConfigEntry, description: SensorEntityDescription) -> None:
        super().__init__(entry, None, f"meteo_{description.key}")
        self.entity_description = description

    @property
    def available(self) -> bool:
        return super().available and self.entity_description.key in self.coordinator.data.measurements

    @property
    def native_value(self) -> float | None:
        return self.coordinator.data.measurements.get(self.entity_description.key)
