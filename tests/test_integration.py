"""Setup, polling and renewal against a fake Apple."""

import asyncio
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.findmy_standalone import client as c
from custom_components.findmy_standalone.const import DOMAIN

BASE = "custom_components.findmy_standalone"


def accessory(key="A", name="Keys", index=10):
    return {
        "type": "accessory", "master_key": "11" * 28, "skn": "22" * 32, "sks": "33" * 32,
        "paired_at": "2026-01-01T00:00:00+00:00", "name": name, "model": "AirTag",
        "identifier": key, "group_identifier": None, "serial_number": "S1",
        "alignment_date": "2026-12-01T00:00:00+00:00", "alignment_index": index,
    }


def session(password="pw", token="t1"):
    return {
        "ids": {"uid": "u", "devid": "d"},
        "account": {"username": "me@example.com", "password": password, "info": None},
        "login": {"state": 3, "data": {"token": token}},
    }


class FakeClient:
    """Stands in for AppleClient."""

    located = ()
    result = None
    error = None
    code = True
    passcode_error = None
    token = "t1"
    opened = False

    def __init__(self, worker, root, stored=None):
        self.is_open = False

    async def login(self, username, password):
        type(self).username = username
        if password == "bad":
            raise c.AuthError("invalid_auth", "wrong")
        return not self.code

    code_methods = (None, "+43 ***12")

    async def request_code(self, index):
        type(self).method = index

    async def submit_code(self, code):
        if code == "000000":
            raise c.AppleError("nope")

    async def recovery_devices(self):
        return ["iPhone"]

    async def unlock(self, index, passcode):
        if passcode == "bad":
            raise c.AppleError("wrong passcode")
        return [accessory("A", "Keys"), accessory("B", None)]

    def export_session(self, *, keep_password):
        return session("pw" if keep_password else None, self.token)

    async def locate(self, item):
        self.is_open = True
        type(self).located = (*self.located, item["identifier"])
        if self.error:
            raise self.error
        return self.result, {**item, "alignment_index": 99}

    def use_session(self, stored):
        type(self).used = stored

    async def close(self):
        pass


def location(age=0, status=0x80):
    return c.Location(47.1, 15.4, 12, time.time() - age, 2, status)


def fakes(**attrs):
    fake = type("Fake", (FakeClient,), {"located": (), **attrs})
    return fake, (
        patch(f"{BASE}.config_flow.AppleClient", fake),
        patch(f"{BASE}.coordinator.AppleClient", fake),
    )


def entry(items=None, password="pw"):
    return MockConfigEntry(
        domain=DOMAIN, unique_id="me@example.com",
        data={"username": "me@example.com", "session": session(password),
              "accessories": items or [accessory()]},
    )


async def start(hass, item):
    item.add_to_hass(hass)
    assert await hass.config_entries.async_setup(item.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_full_setup(hass):
    fake, (one, two) = fakes(result=location())
    with one, two:
        flow = hass.config_entries.flow
        r = await flow.async_init(DOMAIN, context={"source": "user"})
        login = {"username": " Me@Example.com", "password": "bad", "remember_password": True}
        r = await flow.async_configure(r["flow_id"], login)
        assert r["errors"] == {"base": "invalid_auth"}
        r = await flow.async_configure(r["flow_id"], {**login, "password": "pw"})
        assert fake.username == "me@example.com"
        assert r["step_id"] == "method"
        r = await flow.async_configure(r["flow_id"], {"method": "1"})
        assert (r["step_id"], fake.method) == ("code", 1)
        r = await flow.async_configure(r["flow_id"], {"code": "000000"})
        assert r["errors"] == {"base": "code_failed"}
        r = await flow.async_configure(r["flow_id"], {"code": "123456"})
        assert r["step_id"] == "passcode"
        r = await flow.async_configure(r["flow_id"], {"device": "0", "passcode": "bad"})
        assert r["errors"] == {"base": "passcode_failed"}
        r = await flow.async_configure(r["flow_id"], {"device": "0", "passcode": "1234"})
        assert r["step_id"] == "trackers"
        r = await flow.async_configure(r["flow_id"], {"accessories": ["A"]})
        assert r["type"] is FlowResultType.CREATE_ENTRY
        assert "1234" not in str(r["data"])
        await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get("device_tracker.keys")
    assert (state.attributes["latitude"], state.attributes["gps_accuracy"]) == (47.1, 12)
    assert hass.states.get("sensor.keys_battery").state == "low"
    assert hass.states.get("sensor.keys_last_seen").state != "unknown"


async def test_password_not_kept_when_declined(hass):
    _, (one, two) = fakes(code=False)
    with one, two:
        flow = hass.config_entries.flow
        r = await flow.async_init(DOMAIN, context={"source": "user"})
        r = await flow.async_configure(
            r["flow_id"], {"username": "a@b.c", "password": "pw", "remember_password": False})
        r = await flow.async_configure(r["flow_id"], {"device": "0", "passcode": "1"})
        r = await flow.async_configure(r["flow_id"], {"accessories": ["A"]})
        await hass.async_block_till_done(wait_background_tasks=True)
    assert r["data"]["session"]["account"]["password"] is None


async def test_failed_poll_keeps_location_and_restart_does_not_poll(hass):
    fake, (one, two) = fakes(result=location())
    with one, two:
        item = entry()
        await start(hass, item)
        fake.error = c.AppleError("503")
        async_fire_time_changed(hass, datetime.now(UTC) + timedelta(minutes=31))
        await hass.async_block_till_done(wait_background_tasks=True)
        assert len(fake.located) == 2
        assert hass.states.get("device_tracker.keys").attributes["latitude"] == 47.1

        await hass.config_entries.async_reload(item.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert len(fake.located) == 2
        assert hass.states.get("device_tracker.keys").attributes["latitude"] == 47.1
        assert item.runtime_data.accessories["A"]["alignment_index"] == 99


async def test_interrupted_poll_runs_again(hass):
    fake, (one, two) = fakes(result=location())
    with one, two:
        item = entry()
        with patch.object(fake, "locate", side_effect=asyncio.CancelledError):
            await start(hass, item)
        assert hass.states.get("device_tracker.keys").state == "unknown"
        await hass.config_entries.async_reload(item.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get("device_tracker.keys").attributes["latitude"] == 47.1


async def test_unseen_tracker_backs_off(hass):
    fake, (one, two) = fakes(result=None)
    with one, two:
        item = entry()
        await start(hass, item)
        assert hass.states.get("device_tracker.keys").state == "unknown"
        await item.runtime_data.async_refresh()
        assert fake.located == ("A",)


async def test_expired_session_asks_once(hass):
    fake, (one, two) = fakes(error=c.AuthError("invalid_auth", "401"), code=False)
    with one, two:
        item = entry()
        await start(hass, item)
        async_fire_time_changed(hass, datetime.now(UTC) + timedelta(hours=5))
        await hass.async_block_till_done(wait_background_tasks=True)
        assert len(fake.located) == 1
        (flow,) = hass.config_entries.flow.async_progress()
        assert flow["context"]["source"] == SOURCE_REAUTH
        fake.error, fake.result, fake.token = None, location(), "t2"
        r = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {"password": "pw", "remember_password": True})
        assert r["reason"] == "reauth_successful"
        await hass.async_block_till_done(wait_background_tasks=True)
        assert item.state is ConfigEntryState.LOADED
        assert item.data["session"]["login"]["data"]["token"] == "t2"
        assert item.data["accessories"] == [accessory()]


async def test_renewed_session_is_stored_without_adding_password(hass):
    fake, (one, two) = fakes(result=location(), token="t2")
    with one, two:
        item = entry(password=None)
        await start(hass, item)
        assert item.data["session"] == fake.used == session(None, "t2")


async def test_temporary_refusal_does_not_ask_to_sign_in(hass, freezer):
    fake, (one, two) = fakes(error=c.AuthError("apple_refused", "later", final=False))

    async def after(hours):
        freezer.tick(timedelta(hours=hours))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    with one, two:
        item = entry()
        await start(hass, item)
        await after(1)
        assert len(fake.located) == 1  # Not hammering Apple.
        for _ in range(6):
            await after(7)
        assert len(fake.located) == 7
        assert not hass.config_entries.flow.async_progress()

        fake.error, fake.result = None, location()
        await after(7)
        assert item.runtime_data.last_update_success
        fake.error = c.AuthError("apple_refused", "later", final=False)
        for _ in range(8):
            assert not hass.config_entries.flow.async_progress()
            await after(7)
        assert len(hass.config_entries.flow.async_progress()) == 1


async def test_reconfigure_reuses_the_sign_in(hass):
    _, (one, two) = fakes(result=location())
    with one, two:
        item = entry()
        await start(hass, item)
        r = await item.start_reconfigure_flow(hass)
        assert r["step_id"] == "passcode"
        flow = hass.config_entries.flow
        r = await flow.async_configure(r["flow_id"], {"device": "0", "passcode": "1"})
        assert r["data_schema"]({}) == {"accessories": ["A"]}
        r = await flow.async_configure(r["flow_id"], {"accessories": ["A", "B"]})
        assert r["reason"] == "reconfigure_successful"
        await hass.async_block_till_done(wait_background_tasks=True)
    assert [a["identifier"] for a in item.data["accessories"]] == ["A", "B"]
    assert item.data["username"] == "me@example.com"
    assert item.data["session"]["account"]["password"] == "pw"


async def test_reconfigure_signs_in_when_it_must(hass):
    fake, (one, two) = fakes(result=location())
    with one, two:
        item = entry(password=None)
        await start(hass, item)
        assert (await item.start_reconfigure_flow(hass))["step_id"] == "user"
        hass.config_entries.async_update_entry(item, data={**item.data, "session": session()})
        with patch.object(fake, "recovery_devices", side_effect=c.AuthError("invalid_auth", "x")):
            assert (await item.start_reconfigure_flow(hass))["step_id"] == "user"


async def test_phones_and_computers_start_unticked(hass):
    items = [accessory("A"), {**accessory("B"), "model": "iPhone18,2"},
             {**accessory("C"), "model": "MacBookPro18,1"}, {**accessory("D"), "model": None}]
    fake, (one, two) = fakes(code=False)
    with one, two, patch.object(fake, "unlock", return_value=items):
        flow = hass.config_entries.flow
        r = await flow.async_init(DOMAIN, context={"source": "user"})
        r = await flow.async_configure(
            r["flow_id"], {"username": "a@b.c", "password": "pw", "remember_password": True})
        r = await flow.async_configure(r["flow_id"], {"device": "0", "passcode": "1"})
        assert r["data_schema"]({}) == {"accessories": ["A", "D"]}


async def test_keychain_failure_keeps_the_sign_in(hass):
    fake, (one, two) = fakes(code=False)
    with one, two:
        flow = hass.config_entries.flow
        with patch.object(fake, "recovery_devices", side_effect=c.AppleError("503")):
            r = await flow.async_init(DOMAIN, context={"source": "user"})
            r = await flow.async_configure(
                r["flow_id"], {"username": "a@b.c", "password": "pw", "remember_password": True})
            assert (r["step_id"], r["errors"]) == ("keychain", {"base": "keychain_failed"})
        r = await flow.async_configure(r["flow_id"], {})
        assert r["step_id"] == "passcode"


async def test_resync_is_answered_once(tmp_path):
    synced = []
    mac = type("Mac", (), {
        "identity": {"device_id": "D", "host_uuid": "0" * 32, "local_user_uuid": "A",
                     "serial": "0HAFM0000000"},
        "sync": lambda self, sim: synced.append(sim)})()
    answers = [{"Status": {"hsc": 434, "ec": -22421, "X-Apple-I-MD-DATA": "SIM"}},
               {"Status": {"ec": 0}}]
    client = c.AppleClient(None, tmp_path)
    with (patch.object(c.EmulatedMac, "open", return_value=mac),
          patch.object(c.AsyncAppleAccount, "_gsa_request", side_effect=answers)):
        account = client._open(None)
        assert await account._gsa_request({"o": "init"}) == {"Status": {"ec": 0}}
    assert synced == ["SIM"]
    await account.close()


async def test_cloudkit_accepts_the_emulated_mac(tmp_path):
    """The real library, up to the point where it would send the request."""
    udid, host = "00006000-0011223344556677", "0b0e4c1e-5d55-4f0a-9a3c-0123456789ab"
    machine = {
        "device_id": udid, "host_uuid": host, "local_user_uuid": "AA", "serial": "0HAFM0000000",
    }
    mac = type("Mac", (), {"identity": machine, "headers": lambda self: {
        "X-Apple-I-MD": "a", "X-Apple-I-MD-M": "b", "X-Apple-I-MD-RINFO": "1",
        "X-Apple-I-Client-Time": "2026-12-27T00:00:00Z"}})()
    client = c.AppleClient(None, tmp_path)
    with patch.object(c.EmulatedMac, "open", return_value=mac):
        account = client._open(None)
    from findmy.cloudkit.client import AsyncCloudKitClient
    from findmy.keychain.cuttlefish import make_cuttlefish_client
    from findmy.keychain.items import make_securityd_client

    view = c._CloudKitAccount(account, client._cloudkit_uuid)
    for make in (AsyncCloudKitClient, make_cuttlefish_client, make_securityd_client):
        cloudkit = make(view)
        header = cloudkit._build_header()
        assert header.device_identifier.name == host.upper()
        assert header.device_hardware_id == host.replace("-", "").upper()
        assert header.device_serial == machine["serial"]
        await cloudkit.close()
    assert account.device_uuid == udid
    await account.close()


def test_cached_keys_match_the_library():
    item = c.FindMyAccessory.from_json(accessory())
    source = c._Source(item)
    for ind in (9700, 300, 96, 95, 0):
        ours, theirs = source.keys_at(ind), item.keys_at(ind)
        assert ours == theirs
        assert {(k.key_type, k.private_key_b64) for k in ours} == {
            (k.key_type, k.private_key_b64) for k in theirs
        }
    assert source.keys_at(0) == ours


def test_heavy_libraries_stay_unloaded():
    code = (
        "import sys; import custom_components.findmy_standalone.client;"
        "print([m for m in ('unicorn','anisette','bs4','findmy.icloud') if m in sys.modules])"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


def test_key_search_is_bounded():
    old = {**accessory(), "alignment_date": "2024-01-01T00:00:00+00:00"}
    source = c._Source(c.FindMyAccessory.from_json(old))
    now = datetime.now(UTC)
    span = source.get_max_index(now) - source.get_min_index(now - timedelta(days=7))
    assert span == c.MAX_KEYS_BACK + c.KEYS_AHEAD
    assert source.keys_at(5)
