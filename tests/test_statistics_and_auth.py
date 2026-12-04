"""Daily-series statistics (EVNHCMC), re-authentication and setup clean-ups."""
from __future__ import annotations

from datetime import datetime, time, timedelta
from unittest.mock import patch

import pytest

from homeassistant.components.recorder.statistics import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
    async_add_external_statistics,
    statistics_during_period,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)

from custom_components.evn_power_insights import evn_power_insights as api_mod
from custom_components.evn_power_insights.const import DOMAIN, HCMC_HISTORY_DAYS

from .helpers import (
    CUSTOMER_ID,
    ENTRY_ID,
    HCMC_AREA,
    FakeEVNServer,
    consumption,
    make_entry,
    synthetic_readings,
)

STAT_ID = f"{DOMAIN}:{CUSTOMER_ID.lower()}_energy_backdate"


@pytest.fixture
async def vn_today(hass):
    await hass.config.async_set_time_zone("Asia/Ho_Chi_Minh")
    return dt_util.now().date()


@pytest.fixture
def server(vn_today):
    srv = FakeEVNServer(synthetic_readings(vn_today))
    with patch.object(api_mod, "async_create_clientsession", return_value=srv):
        yield srv


async def _setup(hass, entry):
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await async_wait_recording_done(hass)


async def _daily(hass, start_day, end_day):
    """{day: (sum, change)} from the recorder, as the Energy Dashboard reads it."""
    tz = dt_util.get_default_time_zone()
    start = dt_util.as_utc(datetime.combine(start_day, time.min, tzinfo=tz))
    end = dt_util.as_utc(datetime.combine(end_day + timedelta(days=1), time.min, tzinfo=tz))
    res = await hass.async_add_executor_job(
        statistics_during_period, hass, start, end, {STAT_ID}, "day", None, {"sum", "change"}
    )
    return {
        dt_util.utc_from_timestamp(r["start"]).astimezone(tz).date(): (round(r["sum"], 2), round(r["change"], 2))
        for r in res.get(STAT_ID, [])
    }


def _meta():
    return StatisticMetaData(
        has_mean=False, has_sum=True, mean_type=StatisticMeanType.NONE, name="old",
        source=DOMAIN, statistic_id=STAT_ID, unit_of_measurement="kWh", unit_class="energy",
    )


def _midnight(day):
    tz = dt_util.get_default_time_zone()
    return dt_util.as_utc(datetime.combine(day, time.min, tzinfo=tz))


# ---------------------------------------------------------------- parsing
async def test_parser_series_and_fetch_window(hass, server, vn_today):
    api = api_mod.EVNAPI(hass, True)
    api._evn_area = dict(HCMC_AREA)
    billing_from = (vn_today - timedelta(days=10)).strftime("%d/%m/%Y")
    res = await api.request_update_evnhcmc(
        "u", "p", CUSTOMER_ID, billing_from, vn_today.strftime("%d/%m/%Y")
    )

    # Window covers HCMC_HISTORY_DAYS even though the billing period is shorter
    assert server.data_requests[-1]["input_tungay"] == (
        vn_today - timedelta(days=HCMC_HISTORY_DAYS)
    ).strftime("%d/%m/%Y")

    readings = server.readings
    series = dict(res["daily_series"])
    yesterday = vn_today - timedelta(days=1)
    # reading at 00:00 of day X is the cumulative total at the end of X-1
    assert series[yesterday] == readings[vn_today]
    assert min(series) == vn_today - timedelta(days=HCMC_HISTORY_DAYS + 1)
    assert res["to_date"] == yesterday
    assert res["econ_daily_new"] == consumption(readings, yesterday)
    # econ_total_old / from_date still refer to the billing period start
    assert res["from_date"] == vn_today - timedelta(days=10)
    assert res["econ_total_old"] == readings[vn_today - timedelta(days=10)]


async def test_parser_prefers_total_over_normal_hours(hass, vn_today):
    api = api_mod.EVNAPI(hass, True)
    api._evn_area = dict(HCMC_AREA)
    api._evn_area["evn_session"] = "s"
    api._evn_area["expires"] = dt_util.utcnow() + timedelta(hours=1)
    from .helpers import FakeResp, make_record
    import json

    rec = [make_record(vn_today - timedelta(days=1), 1000, 5), make_record(vn_today, 1005, 0)]
    for r, bt in zip(rec, ("600.00", "602.00")):  # 3-price meter: BT is only a part
        r["p_giao_bt"] = bt
    body = json.dumps({"state": "success", "data": {"sanluong_tungngay": rec}})

    async def post(url=None, **kw):
        return FakeResp(body) if url == HCMC_AREA["evn_data_url"] else FakeResp('{"data": {}}')

    with patch.object(api._session, "post", post):
        res = await api.request_update_evnhcmc("u", "p", CUSTOMER_ID, "01/12/2026", "04/12/2026")
    assert res["econ_total_new"] == 1005.0
    assert res["econ_daily_new"] == 5.0


# ------------------------------------------------------------- statistics
async def test_new_install_statistics_match_daily_consumption(recorder_mock, enable_custom_integrations, hass, server, vn_today):
    await _setup(hass, make_entry())

    first_day = vn_today - timedelta(days=HCMC_HISTORY_DAYS + 1)
    daily = await _daily(hass, first_day - timedelta(days=3), vn_today)
    readings = server.readings

    # First row starts at 0: no spike equal to the whole meter reading
    assert daily[first_day] == (0.0, 0.0)
    # Every following day equals the real consumption of that day
    for day in sorted(daily)[1:]:
        assert daily[day][1] == consumption(readings, day), day
    assert max(daily) == vn_today - timedelta(days=1)


async def test_continues_legacy_absolute_statistics_and_fixes_zeroed_day(
    recorder_mock, enable_custom_integrations, hass, server, vn_today
):
    readings = server.readings
    old_days = [vn_today - timedelta(days=i) for i in range(12, 1, -1)]
    zeroed = vn_today - timedelta(days=8)  # old "billing_start" bug: change 0 on that day
    old_rows = [
        StatisticData(
            start=_midnight(d),
            sum=readings[d] if d == zeroed else readings[d + timedelta(days=1)],
        )
        for d in old_days
    ]
    async_add_external_statistics(hass, _meta(), old_rows)
    await async_wait_recording_done(hass)
    assert (await _daily(hass, zeroed, zeroed))[zeroed][1] != consumption(readings, zeroed)

    await _setup(hass, make_entry())
    daily = await _daily(hass, vn_today - timedelta(days=20), vn_today)

    yesterday = vn_today - timedelta(days=1)
    assert daily[yesterday][0] == readings[vn_today]  # still absolute values
    assert daily[zeroed][1] == consumption(readings, zeroed)  # fixed
    for day in sorted(daily)[1:]:
        assert daily[day][1] == consumption(readings, day), day


async def test_gap_is_backfilled_on_next_poll(recorder_mock, enable_custom_integrations, hass, server, vn_today):
    server.published_until = vn_today - timedelta(days=4)  # EVN late by a few days
    await _setup(hass, make_entry())

    server.published_until = None
    device = hass.data[DOMAIN][ENTRY_ID]
    await device.coordinator.async_refresh()
    await hass.async_block_till_done()
    await async_wait_recording_done(hass)

    daily = await _daily(hass, vn_today - timedelta(days=10), vn_today)
    for offset in (5, 4, 3, 2, 1):
        day = vn_today - timedelta(days=offset)
        assert daily[day][1] == consumption(server.readings, day), day


async def test_statistics_rewritten_once_after_upgrade(recorder_mock, enable_custom_integrations, hass, hass_storage, server, vn_today):
    # State left by v0.1.x: reading unchanged since the last poll, no stats_version
    hass_storage[f"{DOMAIN}.{ENTRY_ID}.energy_state"] = {
        "version": 1,
        "key": f"{DOMAIN}.{ENTRY_ID}.energy_state",
        "data": {"last_total": server.readings[vn_today], "derived_total": 12.0},
    }
    await _setup(hass, make_entry())
    daily = await _daily(hass, vn_today - timedelta(days=5), vn_today)
    assert vn_today - timedelta(days=1) in daily

    device = hass.data[DOMAIN][ENTRY_ID]
    assert device._energy_state["stats_version"] == 2
    assert "derived_total" not in device._energy_state


# ---------------------------------------------------------------- reauth
def _reauth_flows(hass):
    return [f for f in hass.config_entries.flow.async_progress() if f["context"]["source"] == SOURCE_REAUTH]


async def test_rejected_credentials_on_setup_start_reauth(recorder_mock, enable_custom_integrations, hass, server):
    server.accept_credentials = False
    entry = make_entry()
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert len(_reauth_flows(hass)) == 1


async def test_reauth_after_repeated_failures_then_flow_updates_credentials(
    recorder_mock, enable_custom_integrations, hass, server
):
    entry = make_entry()
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    device = hass.data[DOMAIN][ENTRY_ID]

    server.accept_credentials = False
    for attempt in range(1, 4):
        await device.coordinator.async_refresh()
        await hass.async_block_till_done()
        assert len(_reauth_flows(hass)) == (1 if attempt >= 3 else 0), attempt

    server.accept_credentials = True
    flow = _reauth_flows(hass)[0]
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"username": "new_user", "password": "new_pass"}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data["username"] == "new_user"
    assert entry.data["password"] == "new_pass"
    assert "evn_session" not in entry.data["area"]
    assert entry.state is ConfigEntryState.LOADED


async def test_transient_auth_failure_does_not_start_reauth(recorder_mock, enable_custom_integrations, hass, server):
    entry = make_entry()
    await _setup(hass, entry)
    device = hass.data[DOMAIN][ENTRY_ID]

    server.accept_credentials = False
    await device.coordinator.async_refresh()
    server.accept_credentials = True
    await device.coordinator.async_refresh()
    server.accept_credentials = False
    await device.coordinator.async_refresh()
    await device.coordinator.async_refresh()
    await hass.async_block_till_done()
    assert _reauth_flows(hass) == []  # counter reset by the success in between


# ------------------------------------------------------------- clean-ups
async def test_obsolete_sensors_removed_and_tokens_dropped(recorder_mock, enable_custom_integrations, hass, server):
    area = dict(HCMC_AREA, evn_session="old", expires="2026-01-01T00:00:00+00:00", access_token="t")
    entry = make_entry(area=area)
    entry.add_to_hass(hass)
    ent_reg = er.async_get(hass)
    for key in ("energy_total_derived", "energy_delta"):
        ent_reg.async_get_or_create("sensor", DOMAIN, f"{CUSTOMER_ID}_{key}".lower(), config_entry=entry)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    for key in ("energy_total_derived", "energy_delta"):
        assert ent_reg.async_get_entity_id("sensor", DOMAIN, f"{CUSTOMER_ID}_{key}".lower()) is None
    assert ent_reg.async_get_entity_id("sensor", DOMAIN, f"{CUSTOMER_ID}_energy_total".lower())
    assert {"evn_session", "expires", "access_token"}.isdisjoint(entry.data["area"])
    assert entry.data["area"]["name"] == "EVNHCMC"


async def test_config_flow_does_not_persist_tokens(recorder_mock, enable_custom_integrations, hass, server):
    with patch("custom_components.evn_power_insights.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"customer_id": CUSTOMER_ID})
        assert result["step_id"] == "evn_info"
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        assert result["step_id"] == "fulfill_data"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"username": "u", "password": "p", "monthly_start": 24}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["area"]["name"] == "EVNHCMC"
    assert {"evn_session", "expires"}.isdisjoint(result["data"]["area"])
