"""Trackers on the map."""

from __future__ import annotations

from typing import Any

from homeassistant.components.device_tracker import SourceType, TrackerEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import FindMyConfigEntry
from .entity import FindMyEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FindMyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the trackers."""
    coordinator = entry.runtime_data
    async_add_entities(
        FindMyTracker(coordinator, key, "tracker") for key in coordinator.accessories
    )


class FindMyTracker(FindMyEntity, TrackerEntity):
    """Where a tracker was last seen."""

    _attr_name = None
    _attr_source_type = SourceType.GPS
    _attr_icon = "mdi:tag"
    _unrecorded_attributes = frozenset({"last_seen", "confidence"})

    @property
    def latitude(self) -> float | None:
        """Latitude."""
        return self.location.latitude if self.location else None

    @property
    def longitude(self) -> float | None:
        """Longitude."""
        return self.location.longitude if self.location else None

    @property
    def location_accuracy(self) -> float:
        """Radius in metres."""
        return self.location.accuracy if self.location else 0

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Report details."""
        if not self.location:
            return None
        return {
            "last_seen": self.location.seen.isoformat(),
            "confidence": self.location.confidence,
        }
