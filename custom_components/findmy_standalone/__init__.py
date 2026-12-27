"""Find My trackers without a Mac."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.start import async_at_started

from .coordinator import FindMyConfigEntry, FindMyCoordinator, async_remove_store

PLATFORMS = [Platform.DEVICE_TRACKER, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: FindMyConfigEntry) -> bool:
    """Set up an account. Polling starts in the background so Apple cannot delay startup."""
    coordinator = FindMyCoordinator(hass, entry)
    await coordinator.async_load()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    async def first_poll(hass: HomeAssistant) -> None:
        if coordinator.is_due:
            entry.async_create_background_task(
                hass, coordinator.async_refresh(), "findmy first poll"
            )

    # Startup is when the CPU is busiest, so polling waits for the end of it.
    entry.async_on_unload(async_at_started(hass, first_poll))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: FindMyConfigEntry) -> bool:
    """Unload."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.client.close()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: FindMyConfigEntry) -> None:
    """Delete stored locations. The machine is kept so signing in again adds no new device."""
    await async_remove_store(hass, entry.entry_id)
