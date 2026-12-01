"""Room thermostat state and controls from the Cello REST interface."""

from math import floor
from typing import Any

from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACAction, HVACMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .client import MAX_TEMPERATURE, MIN_TEMPERATURE, TEMPERATURE_STEP
from .entity import CelloEntity, add_channels


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    add_channels(
        entry,
        async_add_entities,
        lambda status: (0,) if status.thermostat is not None else (),
        lambda channel: [CelloThermostat(entry, channel)],
    )


class CelloThermostat(CelloEntity, ClimateEntity):
    """Expose the controller's measured temperature, setpoint and operating mode."""

    _attr_translation_key = "thermostat"
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_min_temp = MIN_TEMPERATURE
    _attr_max_temp = MAX_TEMPERATURE
    _attr_target_temperature_step = TEMPERATURE_STEP

    def __init__(self, entry: ConfigEntry, channel: int) -> None:
        super().__init__(entry, channel, "thermostat")
        self._attr_hvac_modes = [HVACMode(mode) for mode in self.coordinator.data.thermostat.modes]

    @callback
    def _handle_coordinator_update(self) -> None:
        # HomeKit needs the supported modes even while a thermostat is unavailable.
        thermostat = self.coordinator.data.thermostat
        if thermostat:
            self._attr_hvac_modes = [HVACMode(mode) for mode in thermostat.modes]
        super()._handle_coordinator_update()

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data.thermostat is not None

    @property
    def hvac_mode(self) -> HVACMode | None:
        thermostat = self.coordinator.data.thermostat
        return HVACMode(thermostat.mode) if thermostat and thermostat.mode else None

    @property
    def hvac_action(self) -> HVACAction | None:
        thermostat = self.coordinator.data.thermostat
        return HVACAction(thermostat.action) if thermostat and thermostat.action else None

    @property
    def supported_features(self) -> ClimateEntityFeature:
        thermostat = self.coordinator.data.thermostat
        if thermostat and thermostat.can_set_temperature:
            return ClimateEntityFeature.TARGET_TEMPERATURE
        return ClimateEntityFeature(0)

    @property
    def native_current_temperature(self) -> float | None:
        thermostat = self.coordinator.data.thermostat
        return thermostat.current_temperature if thermostat else None

    @property
    def native_target_temperature(self) -> float | None:
        thermostat = self.coordinator.data.thermostat
        return thermostat.target_temperature if thermostat else None

    # HA versions predating the native-temperature API use these names.
    if not hasattr(ClimateEntity, "native_target_temperature"):
        _attr_temperature_unit = UnitOfTemperature.CELSIUS
        current_temperature = native_current_temperature
        target_temperature = native_target_temperature

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        await self.coordinator.async_set_mode(hvac_mode)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        target = kwargs[ATTR_TEMPERATURE]
        # Apple Home can request tenths of a degree even when HA advertises half degrees.
        if MIN_TEMPERATURE <= target <= MAX_TEMPERATURE:
            target = floor(target / TEMPERATURE_STEP + 0.5) * TEMPERATURE_STEP
        await self.coordinator.async_set_temperature(target, kwargs.get("hvac_mode"))
