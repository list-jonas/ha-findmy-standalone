"""Last seen and battery."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import FindMyConfigEntry
from .entity import FindMyEntity

PARALLEL_UPDATES = 0
BATTERY_LEVELS = ["full", "medium", "low", "very_low"]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FindMyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors."""
    coordinator = entry.runtime_data
    for key in coordinator.accessories:
        async_add_entities(
            [LastSeen(coordinator, key, "last_seen"), Battery(coordinator, key, "battery")]
        )


class LastSeen(FindMyEntity, SensorEntity):
    """When the location was reported."""

    _attr_translation_key = "last_seen"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self) -> datetime | None:
        """Report time."""
        return self.location.seen if self.location else None


class Battery(FindMyEntity, SensorEntity):
    """Battery band, as the tracker broadcasts it in the top two status bits."""

    _attr_translation_key = "battery"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = BATTERY_LEVELS
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> str | None:
        """Battery band."""
        return BATTERY_LEVELS[self.location.status >> 6 & 3] if self.location else None
