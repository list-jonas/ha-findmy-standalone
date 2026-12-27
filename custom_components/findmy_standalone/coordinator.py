"""Polling."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import AppleClient, AppleError, AuthError, Location, Worker
from .const import CONF_ACCESSORIES, CONF_INTERVAL, CONF_SESSION, DEFAULT_INTERVAL, DOMAIN

_LOGGER = logging.getLogger(__name__)

# A tag nobody has seen for a week costs a long key search, so it is looked for less often.
LOST_AFTER = 7 * 86400
LOST_RETRY = 6 * 3600
# Apple sometimes refuses a renewal that works later. Try rarely, as attempts can lock the
# account, and only ask for a new sign-in once it has gone on for two days.
REFUSED_RETRY = 6 * 3600
MAX_REFUSALS = 8

type FindMyConfigEntry = ConfigEntry[FindMyCoordinator]


def get_worker(hass: HomeAssistant) -> Worker:
    """The one worker thread."""
    if DOMAIN not in hass.data:
        hass.data[DOMAIN] = Worker()
    return hass.data[DOMAIN]


def machine_path(hass: HomeAssistant) -> Path:
    """Where the emulated Mac lives."""
    return Path(hass.config.path(".storage", DOMAIN))


def _store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    return Store(hass, 1, f"{DOMAIN}.{entry_id}", private=True)


async def async_remove_store(hass: HomeAssistant, entry_id: str) -> None:
    """Forget an entry's locations."""
    await _store(hass, entry_id).async_remove()


class FindMyCoordinator(DataUpdateCoordinator[dict[str, Location]]):
    """Fetches every tracker of one account."""

    config_entry: FindMyConfigEntry

    def __init__(self, hass: HomeAssistant, entry: FindMyConfigEntry) -> None:
        """Prepare, without contacting Apple."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name="Find My",
            always_update=False,
            update_interval=timedelta(minutes=entry.options.get(CONF_INTERVAL, DEFAULT_INTERVAL)),
        )
        self.client = AppleClient(get_worker(hass), machine_path(hass), entry.data[CONF_SESSION])
        self.accessories: dict[str, dict[str, Any]] = {
            item["identifier"]: dict(item) for item in entry.data[CONF_ACCESSORIES]
        }
        self.data = {}
        self._storage = _store(hass, entry.entry_id)
        self._tried: dict[str, float] = {}
        self._last_poll = 0.0
        self._refusals = 0
        self._paused_until = 0.0

    async def async_load(self) -> None:
        """Restore the last locations and key alignments."""
        stored = await self._storage.async_load() or {}
        self._last_poll = stored.get("last_poll", 0.0)
        self._refusals = stored.get("refusals", 0)
        for key, item in stored.get("trackers", {}).items():
            if not (accessory := self.accessories.get(key)):
                continue
            # A fresh import from iCloud may carry a newer alignment than ours.
            if item["alignment_index"] > (accessory.get("alignment_index") or 0):
                accessory["alignment_date"] = item["alignment_date"]
                accessory["alignment_index"] = item["alignment_index"]
            self._tried[key] = item["tried"]
            if item["location"]:
                self.data[key] = Location(**item["location"])

    @property
    def is_due(self) -> bool:
        """Whether to poll now, so that restarting repeatedly does not poll repeatedly."""
        assert self.update_interval
        return time.time() - self._last_poll >= self.update_interval.total_seconds()

    async def _save(self) -> None:
        await self._storage.async_save(
            {
                "last_poll": self._last_poll,
                "refusals": self._refusals,
                "trackers": {
                    key: {
                        "alignment_date": item.get("alignment_date"),
                        "alignment_index": item.get("alignment_index") or 0,
                        "tried": self._tried.get(key, 0.0),
                        "location": self.data[key].as_dict() if key in self.data else None,
                    }
                    for key, item in self.accessories.items()
                },
            }
        )

    def _skip(self, key: str, now: float) -> bool:
        location = self.data.get(key)
        lost = location is None or now - location.timestamp > LOST_AFTER
        return lost and now - self._tried.get(key, 0.0) < LOST_RETRY

    async def _async_update_data(self) -> dict[str, Location]:
        previous, now = self._last_poll, time.time()
        if now < self._paused_until:
            raise UpdateFailed("Apple refused to renew the sign-in; trying again later")
        self._last_poll = now
        failure: AppleError | None = None
        try:
            for key, accessory in self.accessories.items():
                if self._skip(key, now):
                    continue
                try:
                    location, updated = await self.client.locate(accessory)
                except AuthError as err:
                    self._refusals += 1
                    if err.final or self._refusals >= MAX_REFUSALS:
                        self._refusals = 0
                        raise ConfigEntryAuthFailed(str(err)) from err
                    self._paused_until = now + REFUSED_RETRY
                    raise UpdateFailed(f"Apple refused to renew the sign-in: {err}") from err
                except AppleError as err:
                    failure = err
                    continue
                self._refusals = 0
                self._tried[key] = now
                self.accessories[key] = updated
                known = self.data.get(key)
                if location and (known is None or location.timestamp >= known.timestamp):
                    self.data = {**self.data, key: location}
        except asyncio.CancelledError:
            # Interrupted by a restart, so the next start should poll again.
            self._last_poll = previous
            raise
        finally:
            await self._save()
            self._keep_session()
        if failure:
            raise UpdateFailed(f"Could not fetch every tracker: {failure}") from failure
        return self.data

    def _keep_session(self) -> None:
        """Store the session if the library renewed it."""
        if not self.client.is_open:
            return
        old = self.config_entry.data[CONF_SESSION]
        new = self.client.export_session(keep_password=bool(old["account"]["password"]))
        # A failed renewal leaves a signed-out session, which must not replace the stored one.
        if new != old and new["login"]["state"] == old["login"]["state"]:
            self.client.use_session(new)
            self.hass.config_entries.async_update_entry(
                self.config_entry, data={**self.config_entry.data, CONF_SESSION: new}
            )
