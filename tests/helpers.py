"""Shared test helpers: a fake EVNHCMC server returning the real response format."""
from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime, timedelta
from http.cookies import SimpleCookie
import json

from multidict import CIMultiDict
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.util import dt as dt_util

from custom_components.evn_power_insights.const import DOMAIN
from custom_components.evn_power_insights.types import VIETNAM_EVN_AREA

HCMC_AREA = asdict(next(a for a in VIETNAM_EVN_AREA if a.name == "EVNHCMC"))
CUSTOMER_ID = "PE0000000001"
ENTRY_ID = "test_entry_id"


class FakeResp:
    def __init__(self, body="", status=200, set_cookies=()):
        self.status = status
        self._body = body
        self.headers = CIMultiDict()
        self.cookies = SimpleCookie()
        for cookie in set_cookies:
            self.headers.add("Set-Cookie", cookie)
            try:
                self.cookies.load(cookie)
            except Exception:
                pass

    async def text(self):
        return self._body


def _fmt(value: float) -> str:
    """EVNHCMC number format, e.g. 6,913.16"""
    return f"{value:,.2f}"


def make_record(reading_day: date, reading: float, consumption: float) -> dict:
    """One element of data.sanluong_tungngay, same fields as the real API."""
    return {
        "ngay": reading_day.strftime("%d/%m"),
        "ngayFull": reading_day.strftime("%d/%m/%Y"),
        "TD": 0,
        "BT": consumption,
        "CD": 0,
        "Tong": consumption,
        "sanluong_TD": "0.00",
        "sanluong_BT": f"{consumption:.2f}",
        "sanluong_CD": "0.00",
        "sanluong_tong": f"{consumption:.2f}",
        "hsn": 1,
        "p_giao_bt": _fmt(reading),
        "p_giao_td": "0.00",
        "p_giao_cd": "0.00",
        "tong_p_giao": _fmt(reading),
        "tong_q_giao": "0.00",
        "thoidiemdo": reading_day.strftime("%d/%m/%Y"),
        "isChotHoaDon": 0,
    }


def synthetic_readings(today: date, days: int = 45, start: float = 4512.30) -> dict[date, float]:
    """Meter reading at 00:00 of each day (synthetic values, not real data)."""
    pattern = [2.10, 1.95, 2.40, 1.80, 6.35, 7.05, 2.25]
    readings, value = {}, start
    for i in range(days, -1, -1):
        day = today - timedelta(days=i)
        readings[day] = round(value, 2)
        value += pattern[i % len(pattern)]
    return readings


def consumption(readings: dict[date, float], day: date) -> float:
    """kWh consumed during `day` = reading(day+1) - reading(day)."""
    return round(readings[day + timedelta(days=1)] - readings[day], 2)


class FakeEVNServer:
    """Answers EVNHCMC login / daily-consumption / payment requests."""

    def __init__(self, readings: dict[date, float]):
        self.readings = readings
        self.published_until: date | None = None  # last reading day available
        self.accept_credentials = True
        self.session_valid = True
        self.data_requests: list[dict] = []
        self.logins = 0

    async def post(self, url=None, data=None, **kwargs):
        if url == HCMC_AREA["evn_login_url"]:
            self.logins += 1
            if not self.accept_credentials:
                return FakeResp('{"state": "error"}')
            self.session_valid = True
            expires = (dt_util.utcnow() + timedelta(hours=2)).strftime(
                "%a, %d-%b-%Y %H:%M:%S GMT"
            )
            return FakeResp(
                '{"state": "success"}',
                set_cookies=["ci_session=x; path=/", f"evn_session=s{self.logins}; expires={expires}; path=/"],
            )

        if url == HCMC_AREA["evn_data_url"]:
            self.data_requests.append(dict(data))
            if not self.session_valid or not self.accept_credentials:
                return FakeResp('{"state": "error_login"}')
            start = datetime.strptime(data["input_tungay"], "%d/%m/%Y").date()
            end = datetime.strptime(data["input_denngay"], "%d/%m/%Y").date()
            last = min(end, self.published_until or end)
            days = sorted(d for d in self.readings if start <= d <= last)
            records = []
            for day in days:
                nxt = day + timedelta(days=1)
                tong = consumption(self.readings, day) if nxt in self.readings and nxt <= last else 0
                records.append(make_record(day, self.readings[day], tong))
            body = {
                "state": "success",
                "alert": "Sản lượng điện sử dụng",
                "data": {"soNgay": len(records), "tieude": "...", "sanluong_tungngay": records},
            }
            return FakeResp(json.dumps(body))

        if url == HCMC_AREA["evn_payment_url"]:
            return FakeResp('{"data": {"isNo": 0}}')

        raise AssertionError(f"Unexpected URL {url}")


def make_entry(area=None, entry_id=ENTRY_ID, **data) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        entry_id=entry_id,
        unique_id=CUSTOMER_ID,
        title=CUSTOMER_ID,
        data={
            "customer_id": CUSTOMER_ID,
            "area": dict(area or HCMC_AREA),
            "username": "u",
            "password": "p",
            "monthly_start": 24,
            **data,
        },
    )
