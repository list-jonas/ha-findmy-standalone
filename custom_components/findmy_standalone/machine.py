"""The machine Home Assistant signs in as: Apple's macOS CoreADI in an emulator.

Adapted from OpenTagViewer's exporter/macadi.py (MIT, see THIRD_PARTY.md). The engine
(`machoadi`, GPL-2.0) runs in its own process. Apple's library is downloaded from Apple and
checked against pinned hashes. Everything here blocks: call it from the worker thread only.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import shutil
import struct
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from findmy.reports.anisette import BaseAnisetteProvider, DeviceIdentity
from findmy.util.tls import apple_trust_context
from typing_extensions import override

from .const import VENDOR

logger = logging.getLogger(__name__)

IDENTITY = DeviceIdentity(
    model="MacBookPro13,2",
    os_name="Mac OS X",
    os_version="13.1",
    os_build="22C65",
    cfnetwork="1404.0.5",
    darwin="22.2.0",
)
"""Must match what `machoadi` provisions under, or sign-in describes a second machine."""

WINDOW_SECONDS = 30
"""The OTP changes only at multiples of 30 seconds of Unix time, so one engine run serves a window."""

NICE = ["nice", "-n", "10"] if shutil.which("nice") else []
"""The engine is a burst of CPU nobody waits for, so it yields to Home Assistant."""

ENGINE_TIMEOUT_SECONDS = 180
"""Provisioning is two round trips to Apple plus emulation; headers alone take a few seconds."""

DMG_URL = (
    "https://secure-appldnld.apple.com/itunes12/"
    "041-56365-20210413-79A5AC6D-6B0A-46EC-B399-5A381183E3BE/iTunes12.8.3.dmg"
)
PAYLOAD_OFFSET = 184_678_769
PAYLOAD_LENGTH = 3_471_595
PAYLOAD_SHA256 = "8a6c068c95036326eb2d2885fa60912ed0f7229d0939ae92934a70a3bb6cf025"
LIBRARY_SHA256 = "2eafc3c79c7f41a8afbfbeaaf23ee5dab5ad5bda55ec8e54dbc0ddf1d20ce630"
"""The x86_64 slice of CoreADI 4.19 - the build `machoadi` knows the dispatcher offset of."""

FRAMEWORK_PATH = "System/Library/PrivateFrameworks/CoreADI.framework/Versions/A/CoreADI"
_CPU_TYPE_X86_64 = 0x01000007


class EmulatedMacError(RuntimeError):
    """The emulated Mac could not be fetched, provisioned or asked for headers."""


# -- Apple's library ---------------------------------------------------------------------------


def ensure_library(target: Path, url: str = DMG_URL) -> Path:
    """Make sure `target` holds Apple's x86_64 CoreADI, fetching it if not."""
    if target.is_file() and _sha256(target.read_bytes()) == LIBRARY_SHA256:
        return target

    logger.info("Fetching Apple's macOS CoreADI from Apple (3.5 MB of the iTunes 12.8.3 installer)")
    library = extract(_fetch_payload(url))

    target.parent.mkdir(parents=True, exist_ok=True)
    # Written beside and renamed over, so an interrupted write never leaves a truncated library.
    partial = target.with_name(target.name + ".partial")
    partial.write_bytes(library)
    partial.replace(target)
    return target


def _fetch_payload(url: str) -> bytes:
    request = urllib.request.Request(
        url, headers={"Range": f"bytes={PAYLOAD_OFFSET}-{PAYLOAD_OFFSET + PAYLOAD_LENGTH - 1}"}
    )
    try:
        with urllib.request.urlopen(request, timeout=60, context=apple_trust_context()) as response:
            # Anything but a partial answer means the range was ignored, and reading on would
            # download the whole 291 MB image to throw nearly all of it away.
            if response.status != 206:
                msg = f"Apple answered HTTP {response.status} to the range request; expected 206"
                raise EmulatedMacError(msg)
            payload = response.read(PAYLOAD_LENGTH + 1)
    except OSError as e:
        msg = f"Could not download Apple's CoreADI: {e}"
        raise EmulatedMacError(msg) from e

    if len(payload) != PAYLOAD_LENGTH:
        msg = f"Expected {PAYLOAD_LENGTH} bytes of the installer, got {len(payload)}"
        raise EmulatedMacError(msg)
    return payload


def extract(payload: bytes) -> bytes:
    """The x86_64 library out of the installer's payload. Bytes in, bytes out, no network."""
    if _sha256(payload) != PAYLOAD_SHA256:
        msg = f"The installer bytes are not the expected ones (sha256 {_sha256(payload)})"
        raise EmulatedMacError(msg)

    library = _slice(_file_from_cpio(gzip.decompress(payload), FRAMEWORK_PATH), _CPU_TYPE_X86_64)
    if _sha256(library) != LIBRARY_SHA256:
        msg = f"The library is not the expected build (sha256 {_sha256(library)})"
        raise EmulatedMacError(msg)
    return library


def _file_from_cpio(cpio: bytes, wanted: str) -> bytes:
    """
    One file from an "odc" cpio archive, which Apple's package payloads are.

    Each entry is the magic `070707`, six-digit octal fields up to the name size at offset 59 and
    an eleven-digit file size at 65 - 76 bytes - then the name with its NUL, then the data.
    """
    pos = 0
    while pos + 76 <= len(cpio):
        if cpio[pos : pos + 6] != b"070707":
            msg = f"Not an odc cpio archive at offset {pos}"
            raise EmulatedMacError(msg)
        name_size = int(cpio[pos + 59 : pos + 65], 8)
        file_size = int(cpio[pos + 65 : pos + 76], 8)
        data = pos + 76 + name_size
        name = cpio[pos + 76 : data - 1].decode("utf-8").removeprefix("./")
        if name == "TRAILER!!!":
            break
        # A hard link's twins carry no data; the entry that matters is the one that does.
        if name == wanted and file_size:
            return cpio[data : data + file_size]
        pos = data + file_size
    msg = f"{wanted} is not in the installer payload"
    raise EmulatedMacError(msg)


def _slice(fat: bytes, cpu_type: int) -> bytes:
    """The slice for `cpu_type` out of a Mach-O universal binary."""
    if fat[:4] != b"\xca\xfe\xba\xbe":
        msg = "The library is not a universal binary"
        raise EmulatedMacError(msg)
    (count,) = struct.unpack(">I", fat[4:8])
    for i in range(count):
        cpu, _, offset, size, _ = struct.unpack(">5I", fat[8 + 20 * i : 28 + 20 * i])
        if cpu == cpu_type:
            return fat[offset : offset + size]
    msg = "The library has no x86_64 slice"
    raise EmulatedMacError(msg)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# -- the engine, in its own process ------------------------------------------------------------


def _engine(command: str, state: Path, library: Path, *extra: str) -> str:
    """Run one `machoadi` command in its own process and return what it printed."""
    args = [command, "--state", str(state), *extra]
    env = {**os.environ, "COREADI_PATH": str(library), "PYTHONPATH": VENDOR}
    try:
        done = subprocess.run(
            [*NICE, sys.executable, "-m", "machoadi.mac_anisette", *args],
            capture_output=True,
            text=True,
            timeout=ENGINE_TIMEOUT_SECONDS,
            env=env,
            check=False,
        )
        code, stdout, stderr = done.returncode, done.stdout, done.stderr
    except subprocess.TimeoutExpired as e:
        msg = f"The emulated Mac did not answer `{command}` within {ENGINE_TIMEOUT_SECONDS}s"
        raise EmulatedMacError(msg) from e

    if code != 0:
        detail = (stderr or stdout).strip().splitlines()
        msg = f"The emulated Mac failed `{command}`: {detail[-1] if detail else code}"
        raise EmulatedMacError(msg)
    return stdout


class EmulatedMac:
    """One provisioned machine: its state directory, and Apple's library to run it with."""

    def __init__(self, root: Path) -> None:
        self.state = root / "machine"
        self.library = root / "CoreADI.x86_64"

    @classmethod
    def open(cls, root: Path, serial: str) -> EmulatedMac:
        """
        The machine kept under `root`, provisioning one first if there is none.

        :param serial: What a machine provisioned now presents. A stored machine keeps its own:
            changing it would be a second entry in the account's device list.
        """
        mac = cls(root)
        ensure_library(mac.library)

        if not mac.provisioned:
            logger.info("Provisioning the emulated Mac with Apple (no account is involved)")
            _engine("provision", mac.state, mac.library, "--serial", serial)
        return mac

    @property
    def provisioned(self) -> bool:
        """Read from its files, as asking the engine costs a whole engine run."""
        try:
            stored = any((self.state / "store").glob("adi-*.pb"))
            return stored and "provisioned_at" in self.identity
        except FileNotFoundError:
            return False

    @property
    def identity(self) -> dict[str, Any]:
        """`machoadi`'s `identity.json`: device id, local user id, client info, host UUID, serial."""
        return json.loads((self.state / "identity.json").read_text(encoding="utf-8"))

    def headers(self) -> dict[str, str]:
        return json.loads(_engine("headers", self.state, self.library))

    def sync(self, sim: str) -> None:
        """Answer Apple's request to resync, without which it refuses every later sign-in."""
        _engine("sync", self.state, self.library, "--sim", sim)


class EmulatedMacAnisetteProvider(BaseAnisetteProvider):
    """Anisette from the emulated Mac, asked once per OTP window."""

    def __init__(self, mac: EmulatedMac) -> None:
        self._mac = mac
        self._machine = mac.identity
        super().__init__(serial=self._machine["serial"], identity=IDENTITY)

        self._window: int | None = None
        self._headers: dict[str, str] | None = None

    @property
    def uid(self) -> str:
        """The local user id the machine was provisioned with. FindMy.py sends `base64(uid)`."""
        return self._machine["local_user_uuid"]

    @property
    def devid(self) -> str:
        """The machine's provisioning UDID, `00006000-` and sixteen hex. Not a UUID."""
        return self._machine["device_id"]

    @property
    def cloudkit_device_uuid(self) -> str:
        """
        A UUID for CloudKit, which parses the device id as one and cannot parse a Mac's.

        The host UUID, as os-findmy-e's `tag_keys.CloudKitIdentity` used: stable for exactly as
        long as the machine is. CloudKit's identifier is a different field from `X-Mme-Device-Id`.
        """
        return str(uuid.UUID(self._machine["host_uuid"])).upper()

    def sync(self, sim: str) -> None:
        """Resync the machine and stop using the headers Apple just refused."""
        self._mac.sync(sim)
        self._headers = None

    def _fetch(self) -> dict[str, str]:
        window = int(time.time()) // WINDOW_SECONDS
        if self._headers is None or window != self._window:
            self._headers = self._mac.headers()
            self._window = window
        return self._headers

    @property
    @override
    def otp(self) -> str:
        return self._fetch()["X-Apple-I-MD"]

    @property
    @override
    def machine(self) -> str:
        return self._fetch()["X-Apple-I-MD-M"]

    @property
    @override
    def router(self) -> str:
        # The routing Apple handed back at provisioning, which is what the machine is registered
        # under - not one of the library's constants.
        return str(self._fetch()["X-Apple-I-MD-RINFO"])

    @property
    @override
    def timestamp(self) -> str:
        # From the same run as the OTP, so it cannot describe a different window.
        return self._fetch()["X-Apple-I-Client-Time"]

    @override
    def to_json(self, dst: str | Path | None = None, /) -> Any:
        # The state directory is the machine; a second copy of it here would drift. This only says
        # which kind of machine the stored ids belong to.
        return {"type": "aniEmulatedMac"}

    @classmethod
    @override
    def from_json(cls, val: Any) -> EmulatedMacAnisetteProvider:
        msg = "An emulated Mac is restored from its state directory, not from JSON"
        raise NotImplementedError(msg)

    @override
    async def close(self) -> None:
        self._headers = None
        self._window = None
