"""Everything that talks to Apple.

FindMy.py derives keys on the CPU and the emulated Mac runs a subprocess, both of which would
stall Home Assistant's event loop. So all of it runs on one worker thread with its own loop, one
operation at a time (the SRP library also keeps process-global state).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
import string
import sys
import threading
import time
from collections.abc import Callable, Coroutine
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .const import VENDOR

# Bundled so that starting Home Assistant needs no downloads. The library imports itself by its
# absolute name, hence the path entry.
if VENDOR not in sys.path:
    sys.path.insert(0, VENDOR)

from findmy import AsyncAppleAccount, FindMyAccessory, LoginState
from findmy.accessory import RollingKeyPairSource
from findmy.errors import (
    GrandSlamRefusedError,
    InvalidCredentialsError,
    MobileMeDelegateError,
    UnauthorizedError,
)
from findmy.keys import KeyPair, KeyPairType
from findmy.util import crypto

from .machine import EmulatedMac, EmulatedMacAnisetteProvider

if TYPE_CHECKING:
    from findmy.icloud import AsyncFindMyClient

_LOGGER = logging.getLogger(__name__)

TIMEOUT = 30
DEVICE_NAME = "Home Assistant"
# Since 2026-12-25 Apple answers sign-ins that do not name the calling app with -20970.
APP_HEADERS = {
    "X-Apple-Client-App-Name": "Home Assistant Find My Standalone",
    "X-Apple-I-Client-Bundle-Id": "io.github.list-jonas.ha-findmy-standalone",
}
# Apple's answer when it wants the machine to resync before it signs in again.
RESYNC_HSC, RESYNC_EC = 434, -22421

# A key lasts 15 minutes. Without a cap, a tag unseen for a year means 35,000 keys per poll.
KEYS_PER_DAY = 96
MAX_KEYS_BACK = 30 * KEYS_PER_DAY
# Second generation AirTags can run ahead of the index computed from their last alignment.
KEYS_AHEAD = KEYS_PER_DAY
# Seconds of key derivation between pauses.
BURST = 0.002


class AppleError(Exception):
    """Apple or the connection failed; trying again later may help."""


class AuthError(AppleError):
    """Apple did not accept the sign-in. `reason` is a config flow error key.

    `final` means only the user can fix it, rather than Apple refusing for now.
    """

    def __init__(self, reason: str, detail: str, *, final: bool = True) -> None:
        """Keep the reason."""
        super().__init__(detail)
        self.reason = reason
        self.final = final


@dataclass(frozen=True)
class Location:
    """One decrypted report."""

    latitude: float
    longitude: float
    accuracy: int
    timestamp: float
    confidence: int
    status: int

    @property
    def seen(self) -> datetime:
        """When a device reported the tag."""
        return datetime.fromtimestamp(self.timestamp, UTC)

    def as_dict(self) -> dict[str, Any]:
        """For storage."""
        return asdict(self)


class Worker:
    """The thread all Apple work runs on."""

    def __init__(self) -> None:
        """Start it."""
        self._loop = asyncio.new_event_loop()
        self._lock = asyncio.Lock()
        threading.Thread(target=self._loop.run_forever, name="findmy", daemon=True).start()

    async def run[T](self, func: Callable[[], Coroutine[Any, Any, T]]) -> T:
        """Run one operation there and wait for it here."""

        async def locked() -> T:
            async with self._lock:
                return await func()

        return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(locked(), self._loop))


class _Key(KeyPair):
    """A key that remembers its hash and only becomes an EC key again to decrypt a report."""

    def __init__(self, private_key: bytes, key_type: KeyPairType) -> None:
        self._private = private_key
        self._key_type = key_type
        self._name = None
        self._hashed = KeyPair(private_key).hashed_adv_key_bytes

    @cached_property
    def _priv_key(self) -> Any:
        return KeyPair(self._private)._priv_key

    @property
    def hashed_adv_key_bytes(self) -> bytes:
        return self._hashed


_last_pause = 0.0


def _yield() -> None:
    """Hand Home Assistant the interpreter instead of making it wait for its turn."""
    global _last_pause
    if time.perf_counter() - _last_pause > BURST:
        time.sleep(0.0005)
        _last_pause = time.perf_counter()


class _Chain:
    """The secrets keys are made from. Each is the hash of the one before it."""

    _INFO = (1).to_bytes(4, "big") + b"update"

    def __init__(self, first: bytes) -> None:
        self._starts = [first]  # The first secret of every day.
        self._day = -1
        self._secrets: list[bytes] = []

    def _walk(self, secret: bytes) -> list[bytes]:
        sha256, info = hashlib.sha256, self._INFO
        secrets = [secret]
        for _ in range(KEYS_PER_DAY):
            secret = sha256(secret + info).digest()
            secrets.append(secret)
        return secrets

    def secret(self, ind: int) -> bytes:
        """The secret at an index. Walks from the start only the first time."""
        day, offset = divmod(ind, KEYS_PER_DAY)
        while len(self._starts) <= day:
            self._starts.append(self._walk(self._starts[-1])[-1])
            _yield()
        if day != self._day:
            self._day, self._secrets = day, self._walk(self._starts[day])
        return self._secrets[offset]


class _Source(RollingKeyPairSource):
    """An accessory with a bounded key search that keeps its keys between polls.

    The library derives three keys per 15 minutes on every poll. Two of them only change once
    a day, and all of them stay the same between polls.
    """

    def __init__(self, accessory: FindMyAccessory) -> None:
        self.accessory = self._accessory = accessory
        self._keys: dict[tuple[KeyPairType, int], _Key] = {}
        self._chains = {
            KeyPairType.PRIMARY: _Chain(accessory.skn),
            KeyPairType.SECONDARY: _Chain(accessory.sks),
        }

    def forget_old_keys(self) -> None:
        """Drop keys below the range the next poll can search."""
        oldest = self.get_min_index(datetime.now(UTC) - timedelta(days=8))
        limits = {KeyPairType.PRIMARY: oldest, KeyPairType.SECONDARY: oldest // KEYS_PER_DAY}
        self._keys = {k: v for k, v in self._keys.items() if k[1] >= limits[k[0]]}

    def _key(self, kind: KeyPairType, ind: int) -> _Key:
        if (key := self._keys.get((kind, ind))) is None:
            sk = self._chains[kind].secret(ind)
            key = _Key(crypto.derive_ps_key(self._accessory.master_key, sk), kind)
            self._keys[kind, ind] = key
            _yield()
        return key

    @property
    def interval(self) -> Any:
        return self._accessory.interval

    def get_max_index(self, dt: datetime) -> int:
        return self._accessory.get_max_index(dt) + KEYS_AHEAD

    def get_min_index(self, dt: datetime) -> int:
        newest = self._accessory.get_max_index(datetime.now(UTC))
        return max(0, self._accessory.get_min_index(dt), newest - MAX_KEYS_BACK)

    def update_alignment(self, dt: datetime, index: int) -> None:
        self._accessory.update_alignment(dt, index)

    def keys_at(self, ind: int) -> Any:
        day = ind // KEYS_PER_DAY
        return {
            self._key(KeyPairType.PRIMARY, ind),
            self._key(KeyPairType.SECONDARY, day + 1),
            self._key(KeyPairType.SECONDARY, day + 2),
        }


class _CloudKitAccount:
    """The account under an ID CloudKit can parse. A Mac's own device ID is not a UUID.

    Only for the keychain and CloudKit clients: sign-in must keep sending the real ID.
    """

    def __init__(self, account: AsyncAppleAccount, device_uuid: str) -> None:
        self._account = account
        self.device_uuid = device_uuid

    def __getattr__(self, name: str) -> Any:
        return getattr(self._account, name)


def _new_serial() -> str:
    """The serial Apple shows for Home Assistant in the account's device list."""
    alphabet = string.ascii_uppercase + string.digits
    return "0HAFM" + "".join(secrets.choice(alphabet) for _ in range(7))


def translate(err: Exception) -> AppleError:
    """Turn a library error into one of ours."""
    if isinstance(err, AppleError):
        return err
    detail = str(err) or type(err).__name__
    if isinstance(err, GrandSlamRefusedError):
        if err.ec == -20209:
            return AuthError("account_locked", detail)
        if err.before_password:
            return AuthError("apple_refused", detail, final=False)
        return AuthError("invalid_auth", detail)
    if isinstance(err, MobileMeDelegateError):
        return AuthError("icloud_refused", detail, final=False)
    if isinstance(err, (InvalidCredentialsError, UnauthorizedError)):
        return AuthError("invalid_auth", detail)
    return AppleError(detail)


class AppleClient:
    """One Apple account."""

    def __init__(self, worker: Worker, root: Path, session: dict[str, Any] | None = None) -> None:
        """Create it without contacting Apple. `root` holds the emulated Mac."""
        self._worker = worker
        self._root = root
        self._session = session
        self._account: AsyncAppleAccount | None = None
        self._cloudkit_uuid = ""
        self._methods: list[Any] = []
        self._method: Any = None
        self._icloud: AsyncFindMyClient | None = None
        self._records: list[Any] = []
        self._sources: dict[str, _Source] = {}

    async def _run[T](self, func: Callable[[], Coroutine[Any, Any, T]]) -> T:
        try:
            return await self._worker.run(func)
        except Exception as err:
            _LOGGER.debug("Apple operation failed", exc_info=True)
            raise translate(err) from err

    def _open(self, session: dict[str, Any] | None) -> AsyncAppleAccount:
        """Build the account. Worker thread only."""
        self._root.mkdir(parents=True, exist_ok=True)
        self._root.chmod(0o700)
        provider = EmulatedMacAnisetteProvider(EmulatedMac.open(self._root, _new_serial()))
        self._cloudkit_uuid = provider.cloudkit_device_uuid
        if session and session["ids"] == {"uid": provider.uid, "devid": provider.devid}:
            account = AsyncAppleAccount(
                provider,
                state_info={**session, "type": "account", "anisette": provider.to_json()},
                timeout=TIMEOUT,
            )
        elif session:
            raise AuthError("invalid_auth", "The stored session belongs to another machine")
        else:
            account = AsyncAppleAccount(
                provider,
                uid=provider.uid,
                devid=provider.devid,
                device_name=DEVICE_NAME,
                timeout=TIMEOUT,
            )

        http = account._http
        post = http.post

        async def named_post(url: str, **kwargs: Any) -> Any:
            if url == account._ENDPOINT_GSA:
                kwargs["headers"] = {**kwargs.get("headers", {}), **APP_HEADERS}
            return await post(url, **kwargs)

        http.post = named_post

        gsa_request = account._gsa_request

        async def synced_request(parameters: dict[str, Any]) -> dict[str, Any]:
            response = await gsa_request(parameters)
            status = response.get("Status", {})
            refused = status.get("hsc") == RESYNC_HSC or status.get("ec") == RESYNC_EC
            if refused and (sim := status.get("X-Apple-I-MD-DATA")):
                _LOGGER.info("Apple asked the emulated Mac to resync")
                provider.sync(sim)
                response = await gsa_request(parameters)
            return response

        account._gsa_request = synced_request
        return account

    async def login(self, username: str, password: str) -> bool:
        """Sign in. False means a verification code is needed."""

        async def run() -> bool:
            await self._close()
            self._account = self._open(None)
            state = await self._account.login(username, password)
            if state != LoginState.REQUIRE_2FA:
                return True
            self._methods = list(await self._account.get_2fa_methods())
            return False

        return await self._run(run)

    @property
    def code_methods(self) -> list[str | None]:
        """Ways to get a code: a phone number, or None for a trusted Apple device."""
        return [getattr(method, "phone_number", None) for method in self._methods]

    async def request_code(self, index: int) -> None:
        """Have Apple send a verification code."""
        self._method = self._methods[index]
        await self._run(self._method.request)

    async def submit_code(self, code: str) -> None:
        """Finish signing in."""
        await self._run(lambda: self._method.submit(code))

    async def recovery_devices(self) -> list[str]:
        """Devices whose passcode can unlock the tracker keys."""

        async def run() -> list[str]:
            if self._account is None:
                self._account = self._open(self._session)
            if self._icloud is None:
                # Only setup needs the keychain code, so it is not kept in memory otherwise.
                from findmy.icloud import AsyncFindMyClient

                self._icloud = await AsyncFindMyClient.open(
                    _CloudKitAccount(self._account, self._cloudkit_uuid)
                )
            self._records = (await self._icloud.recovery_options()).recoverable
            return [record.describe() for record in self._records]

        return await self._run(run)

    async def unlock(self, index: int, passcode: str) -> list[dict[str, Any]]:
        """Recover the keys and return the trackers. Makes exactly one passcode attempt."""

        async def run() -> list[dict[str, Any]]:
            assert self._icloud
            await self._icloud.unlock(self._records[index], passcode)
            return [dict(item.to_json()) for item in await self._icloud.accessories()]

        return await self._run(run)

    async def locate(self, accessory: dict[str, Any]) -> tuple[Location | None, dict[str, Any]]:
        """Fetch one tracker. Returns its location and the accessory with updated alignment."""

        async def run() -> tuple[Location | None, dict[str, Any]]:
            # An interrupted renewal leaves the account half signed in; start from what was stored.
            if self._account and self._account.login_state != LoginState.LOGGED_IN:
                await self._close()
            if self._account is None:
                self._account = self._open(self._session)
            key = accessory["identifier"]
            if (source := self._sources.get(key)) is None:
                source = self._sources[key] = _Source(FindMyAccessory.from_json(accessory))
            reports = await self._account.fetch_location_history(source)
            source.forget_old_keys()
            if not reports:
                return None, accessory
            report = max(reports)
            return Location(
                latitude=report.latitude,
                longitude=report.longitude,
                accuracy=report.horizontal_accuracy,
                timestamp=report.timestamp.timestamp(),
                confidence=report.confidence,
                status=report.status,
            ), dict(source.accessory.to_json())

        return await self._run(run)

    def export_session(self, *, keep_password: bool) -> dict[str, Any]:
        """What a restart needs to stay signed in."""
        assert self._account
        state = self._account.to_json()
        account = dict(state["account"])
        if not keep_password:
            account["password"] = None
        return {"ids": dict(state["ids"]), "account": account, "login": dict(state["login"])}

    def use_session(self, session: dict[str, Any]) -> None:
        """Start from this one the next time the account has to be reopened."""
        self._session = session

    @property
    def is_open(self) -> bool:
        """Whether there is an account to export."""
        return self._account is not None

    async def _close(self) -> None:
        if self._icloud:
            await self._icloud.close()
        if self._account:
            await self._account.close()
        self._icloud = self._account = None

    async def close(self) -> None:
        """Release connections."""
        await self._run(self._close)
