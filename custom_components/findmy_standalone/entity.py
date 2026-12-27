"""Shared entity code."""

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .client import Location
from .const import DOMAIN
from .coordinator import FindMyCoordinator


def tracker_name(accessory: dict) -> str:
    """What to call a tracker."""
    return accessory.get("name") or accessory.get("model") or "Find My tracker"


class FindMyEntity(CoordinatorEntity[FindMyCoordinator]):
    """An entity of one tracker."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: FindMyCoordinator, key: str, suffix: str) -> None:
        """Attach to a tracker."""
        super().__init__(coordinator)
        self._key = key
        self._attr_unique_id = f"{key}_{suffix}"
        accessory = coordinator.accessories[key]
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, key)},
            name=tracker_name(accessory),
            model=accessory.get("model"),
            serial_number=accessory.get("serial_number"),
        )

    @property
    def location(self) -> Location | None:
        """The newest report."""
        return self.coordinator.data.get(self._key)

    @property
    def available(self) -> bool:
        """An old location beats none, so a failed poll does not hide it."""
        return True
