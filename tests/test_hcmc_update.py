"""Tests for EVNHCMC update path, login cookie parsing and coordinator error handling."""
from dataclasses import asdict
from datetime import date, datetime, timedelta
from http.cookies import SimpleCookie
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest
from multidict import CIMultiDict

from homeassistant.config_entries import ConfigEntryState
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.evn_power_insights import evn_power_insights as api_mod
from custom_components.evn_power_insights.const import DOMAIN, DEFAULT_SCAN_INTERVAL
from custom_components.evn_power_insights.types import VIETNAM_EVN_AREA

HCMC_AREA = asdict(next(a for a in VIETNAM_EVN_AREA if a.name == "EVNHCMC"))
CUSTOMER_ID = "PE0000000001"


class FakeResp:
    def __init__(self, body="", status=200, set_cookies=()):
        self.status = status
        self._body = body
        self.headers = CIMultiDict()
        self.cookies = SimpleCookie()
        for c in set_cookies:
            self.headers.add("Set-Cookie", c)
            try:
                self.cookies.load(c)
            except Exception:
                pass

    async def text(self):
        return self._body


# ---------- extract_cookie ----------
def test_extract_cookie_not_first_header():
    resp = FakeResp(set_cookies=[
        "ci_session=zzz; path=/; HttpOnly",
        "evn_session=abc123; expires=Thu, 10-Dec-2026 10:00:00 GMT; Max-Age=7200; path=/",
    ])
    assert api_mod.extract_cookie(resp, "evn_session") == ("abc123", "Thu, 10-Dec-2026 10:00:00 GMT")


def test_extract_cookie_fallback_when_parser_fails():
    resp = FakeResp()
    resp.headers.add("Set-Cookie", "evn_session=xyz; expires=Thu, 10-Dec-2026 10:00:00 GMT")
    resp.cookies = SimpleCookie()  # simulate aiohttp failing to parse
    assert api_mod.extract_cookie(resp, "evn_session") == ("xyz", "Thu, 10-Dec-2026 10:00:00 GMT")


def test_extract_cookie_missing():
    assert api_mod.extract_cookie(FakeResp(set_cookies=["a=b"]), "evn_session") == (None, None)


# ---------- login_evnhcmc ----------
async def test_login_hcmc_with_expiry(hass):
    api = api_mod.EVNAPI(hass, True)
    api._evn_area = dict(HCMC_AREA)
    resp = FakeResp('{"state": "success"}', set_cookies=[
        "ci_session=zzz; path=/",
        "evn_session=abc123; expires=Thu, 10-Dec-2026 10:00:00 GMT; path=/",
    ])
    with patch.object(api._session, "post", AsyncMock(return_value=resp)):
        assert await api.login_evnhcmc("u", "p") == "success"
    assert api._evn_area["evn_session"] == "abc123"
    assert api._evn_area["expires"].tzinfo is not None
    assert api._evn_area["expires"].year == 2026


async def test_login_hcmc_without_expiry_uses_default(hass):
    api = api_mod.EVNAPI(hass, True)
    api._evn_area = dict(HCMC_AREA)
    resp = FakeResp('{"state": "login"}', set_cookies=["evn_session=abc; path=/"])
    with patch.object(api._session, "post", AsyncMock(return_value=resp)):
        assert await api.login_evnhcmc("u", "p") == "success"
    delta = api._evn_area["expires"] - dt_util.utcnow()
    assert timedelta(minutes=50) < delta <= timedelta(hours=1)


async def test_login_hcmc_bad_credentials(hass):
    api = api_mod.EVNAPI(hass, True)
    api._evn_area = dict(HCMC_AREA)
    resp = FakeResp('{"state": "error"}')
    with patch.object(api._session, "post", AsyncMock(return_value=resp)):
        assert await api.login_evnhcmc("u", "p") == "invalid_auth"


# ---------- request_update_evnhcmc ----------
def _records():
    today = dt_util.now().date()
    days = [today - timedelta(days=i) for i in (3, 2, 1, 0)]
    vals = [1000.0, 1010.5, 1020.0, 1031.25]
    return [
        {"thoidiemdo": d.strftime("%d/%m/%Y"), "p_giao_bt": str(v)}
        for d, v in zip(days, vals)
    ]


def _data_body(records):
    import json
    return json.dumps({"state": "success", "data": {"sanluong_tungngay": records}})


def _logged_in_api(hass):
    api = api_mod.EVNAPI(hass, True)
    api._evn_area = dict(HCMC_AREA)
    api._evn_area["evn_session"] = "abc"
    api._evn_area["expires"] = dt_util.utcnow() + timedelta(hours=1)
    return api


async def test_hcmc_payment_network_error_keeps_energy(hass):
    api = _logged_in_api(hass)
    post = AsyncMock(side_effect=[FakeResp(_data_body(_records())), aiohttp.ClientError("boom")])
    with patch.object(api._session, "post", post):
        res = await api.request_update_evnhcmc("u", "p", CUSTOMER_ID, "01/12/2026", "04/12/2026")
    assert res["status"] == "success"
    assert res["econ_total_new"] == 1031.25
    assert res["econ_daily_new"] == 11.25
    assert res["to_date"] == dt_util.now().date() - timedelta(days=1)
    assert res["payment_needed"] == "unknown"


async def test_hcmc_payment_malformed_keeps_energy(hass):
    api = _logged_in_api(hass)
    post = AsyncMock(side_effect=[
        FakeResp(_data_body(_records())),
        FakeResp('{"data": {"isNo": 1, "info_no": {"TONG_TIEN": null}}}'),
    ])
    with patch.object(api._session, "post", post):
        res = await api.request_update_evnhcmc("u", "p", CUSTOMER_ID, "01/12/2026", "04/12/2026")
    assert res["status"] == "success"
    assert res["payment_needed"] == "Chưa thanh toán"
    assert res["m_payment_needed"] == 0


async def test_hcmc_payment_ok(hass):
    api = _logged_in_api(hass)
    post = AsyncMock(side_effect=[
        FakeResp(_data_body(_records())),
        FakeResp('{"data": {"isNo": 1, "info_no": {"TONG_TIEN": "123.456"}}}'),
    ])
    with patch.object(api._session, "post", post):
        res = await api.request_update_evnhcmc("u", "p", CUSTOMER_ID, "01/12/2026", "04/12/2026")
    assert res["m_payment_needed"] == 123456


async def test_hcmc_empty_records(hass):
    api = _logged_in_api(hass)
    with patch.object(api._session, "post", AsyncMock(return_value=FakeResp(_data_body([])))):
        res = await api.request_update_evnhcmc("u", "p", CUSTOMER_ID, "01/12/2026", "04/12/2026")
    assert res["status"] == "empty"


async def test_hcmc_login_failure_returns_status_not_raise(hass):
    api = api_mod.EVNAPI(hass, True)
    api._evn_area = dict(HCMC_AREA)
    with patch.object(api, "login_evnhcmc", AsyncMock(return_value="invalid_auth")):
        res = await api.request_update_evnhcmc("u", "p", CUSTOMER_ID, "01/12/2026", "04/12/2026")
    assert res["status"] == "invalid_auth"


async def test_hcmc_expires_as_string_triggers_login(hass):
    """Persisted entry.data stores expires as an ISO string after restart."""
    api = api_mod.EVNAPI(hass, True)
    api._evn_area = dict(HCMC_AREA)
    api._evn_area["expires"] = "2026-12-10T10:00:00+00:00"
    with patch.object(api, "login_evnhcmc", AsyncMock(return_value="invalid_auth")) as login:
        await api.request_update_evnhcmc("u", "p", CUSTOMER_ID, "01/12/2026", "04/12/2026")
    login.assert_awaited_once()


# ---------- generate_datetime uses HA timezone ----------
async def test_generate_datetime_uses_ha_timezone(hass):
    await hass.config.async_set_time_zone("Asia/Ho_Chi_Minh")
    # 2026-12-04 18:30 UTC == 2026-12-05 01:30 in Vietnam
    fake_now = datetime(2026, 12, 4, 18, 30, tzinfo=dt_util.UTC).astimezone(
        dt_util.get_default_time_zone()
    )
    with patch.object(api_mod.dt_util, "now", return_value=fake_now):
        from_date, to_date = api_mod.generate_datetime(24, offset=1)
    assert to_date == "05/12/2026"
    assert from_date == "24/11/2026"


# ---------- full setup through Home Assistant ----------
def _raw_success():
    today = dt_util.now().date()
    return {
        "status": "success",
        "econ_total_old": 1000.0,
        "econ_total_new": 1031.25,
        "econ_daily_new": 11.25,
        "econ_daily_old": 9.5,
        "econ_monthly_new": 31.25,
        "to_date": today - timedelta(days=1),
        "from_date": today - timedelta(days=4),
        "previous_date": today - timedelta(days=2),
        "payment_needed": "unknown",
        "m_payment_needed": 0,
    }


def _entry():
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=CUSTOMER_ID,
        title=CUSTOMER_ID,
        data={
            "customer_id": CUSTOMER_ID,
            "area": dict(HCMC_AREA),
            "username": "u",
            "password": "p",
            "monthly_start": 24,
        },
    )


async def test_setup_retry_then_recover(recorder_mock, enable_custom_integrations, hass):
    entry = _entry()
    entry.add_to_hass(hass)
    fetch = AsyncMock(return_value={"status": "cannot_connect", "data": 503})
    with patch.object(api_mod.EVNAPI, "request_update_evnhcmc", fetch):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    # Before the fix: entry LOADED with no/unavailable sensors and a 24h wait.
    assert entry.state is ConfigEntryState.SETUP_RETRY

    fetch.return_value = _raw_success()
    with patch.object(api_mod.EVNAPI, "request_update_evnhcmc", fetch):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    state = hass.states.get(f"sensor.{CUSTOMER_ID.lower()}_energy_total")
    assert state is not None and float(state.state) == 1031.25

    # Later update fails -> unavailable, old data kept internally
    fetch.return_value = {"status": "cannot_connect", "data": 503}
    with patch.object(api_mod.EVNAPI, "request_update_evnhcmc", fetch):
        async_fire_time_changed(hass, dt_util.utcnow() + DEFAULT_SCAN_INTERVAL + timedelta(seconds=1))
        await hass.async_block_till_done()
    assert hass.states.get(f"sensor.{CUSTOMER_ID.lower()}_energy_total").state == "unavailable"
    device = hass.data[DOMAIN][entry.entry_id]
    assert device._data["econ_total_new"]["value"] == 1031.25

    # Recovers on next interval
    fetch.return_value = _raw_success()
    with patch.object(api_mod.EVNAPI, "request_update_evnhcmc", fetch):
        async_fire_time_changed(hass, dt_util.utcnow() + 2 * DEFAULT_SCAN_INTERVAL + timedelta(seconds=2))
        await hass.async_block_till_done()
    assert float(hass.states.get(f"sensor.{CUSTOMER_ID.lower()}_energy_total").state) == 1031.25

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_setup_writes_statistics(recorder_mock, enable_custom_integrations, hass):
    from homeassistant.components.recorder.statistics import statistics_during_period
    from pytest_homeassistant_custom_component.components.recorder.common import (
        async_wait_recording_done,
    )

    await hass.config.async_set_time_zone("Asia/Ho_Chi_Minh")
    entry = _entry()
    entry.add_to_hass(hass)
    with patch.object(api_mod.EVNAPI, "request_update_evnhcmc", AsyncMock(return_value=_raw_success())):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    await async_wait_recording_done(hass)

    stat_id = f"{DOMAIN}:{CUSTOMER_ID.lower()}_energy_backdate"
    stats = await hass.async_add_executor_job(
        statistics_during_period, hass, dt_util.utcnow() - timedelta(days=10), None,
        {stat_id}, "hour", None, {"sum"},
    )
    sums = [round(r["sum"], 2) for r in stats[stat_id]]
    assert sums[-1] == 1031.25
    assert 1020.0 in sums  # previous measurement day


async def test_entry_data_not_mutated_by_tokens(recorder_mock, enable_custom_integrations, hass):
    entry = _entry()
    entry.add_to_hass(hass)

    async def fake_fetch(self, *args, **kwargs):
        self._evn_area["evn_session"] = "secret"
        return _raw_success()

    with patch.object(api_mod.EVNAPI, "request_update_evnhcmc", fake_fetch):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert "evn_session" not in entry.data["area"]
