"""Setup and manage the EVN API."""

import asyncio
import base64
from dataclasses import asdict, fields
from datetime import date, datetime, timedelta, timezone
import json
import logging
import os
import ssl
import time
from typing import Any

import aiohttp
from dateutil import parser

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import (
    async_create_clientsession,
    async_get_clientsession,
)
from homeassistant.util import dt as dt_util

from .const import (
    CONF_EMPTY,
    CONF_ERR_CANNOT_CONNECT,
    CONF_ERR_INVALID_AUTH,
    CONF_ERR_INVALID_ID,
    CONF_ERR_NO_MONITOR,
    CONF_ERR_NOT_SUPPORTED,
    CONF_ERR_UNKNOWN,
    CONF_SUCCESS,
    HCMC_HISTORY_DAYS,
    ID_DAILY_SERIES,
    ID_ECON_DAILY_NEW,
    ID_ECON_DAILY_OLD,
    ID_ECON_MONTHLY_NEW,
    ID_ECON_TOTAL_NEW,
    ID_ECON_TOTAL_OLD,
    ID_ENERGY_TOTAL,
    ID_ECOST_DAILY_NEW,
    ID_ECOST_DAILY_OLD,
    ID_ECOST_MONTHLY_NEW,
    ID_FROM_DATE,
    ID_LATEST_UPDATE,
    ID_M_PAYMENT_NEEDED,
    ID_PAYMENT_NEEDED,
    ID_LOADSHEDDING,    
    ID_TO_DATE,
    STATUS_N_PAYMENT_NEEDED,
    STATUS_PAYMENT_NEEDED,
    STATUS_LOADSHEDDING,    
    VIETNAM_ECOST_STAGES,
    VIETNAM_ECOST_VAT,
)
from .types import EVN_NAME, VIETNAM_EVN_AREA, Area

_LOGGER = logging.getLogger(__name__)

# Upper bound for a single EVN request (aiohttp default is 5 minutes)
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=60)

# Fallback lifetime when EVNHCMC does not send an explicit cookie expiry
HCMC_DEFAULT_SESSION_LIFETIME = timedelta(hours=1)

def create_ssl_context():
    """Create SSL context with cipher settings"""
    context = ssl.create_default_context()
    context.set_ciphers("ALL:@SECLEVEL=1")
    return context

def read_evn_branches_file(file_path):
    """Read EVN branches file synchronously"""
    with open(file_path) as f:
        return json.load(f)

class EVNAPI:
    def __init__(self, hass: HomeAssistant, is_new_session=False):
        """Construct EVNAPI wrapper."""
        self.hass = hass  # Store hass instance
        self._session = (
            async_create_clientsession(hass, timeout=REQUEST_TIMEOUT)
            if is_new_session
            else async_get_clientsession(hass)
        )
        self._evn_area = {}

    async def login(self, evn_area, username, password, customer_id) -> str:
        """Try login into EVN corresponding with different EVN areas"""

        self._evn_area = evn_area

        if (username is None) or (password is None):
            return CONF_ERR_UNKNOWN

        if evn_area.get("name") == EVN_NAME.HCMC:
            return await self.login_evnhcmc(username, password)

        elif evn_area.get("name") == EVN_NAME.HANOI:
            return await self.login_evnhanoi(username, password)

        elif evn_area.get("name") == EVN_NAME.CPC:
            return await self.login_evncpc(username, password)

        elif evn_area.get("name") == EVN_NAME.SPC:
            return await self.login_evnspc(username, password, customer_id)

        elif evn_area.get("name") == EVN_NAME.NPC:
            return await self.login_evnnpc(username, password)

        return CONF_ERR_UNKNOWN

    async def request_update(
        self, evn_area: Area, username, password, customer_id, monthly_start=None
    ) -> dict[str, Any]:
        """Request new update from EVN Server, corresponding with the last session"""

        self._evn_area = evn_area

        fetch_data = {}

        if evn_area.get("name") in (EVN_NAME.NPC, EVN_NAME.CPC, EVN_NAME.SPC):
            if self.is_token_expired():
                login_status = await self.login(evn_area, username, password, customer_id)
                if login_status != CONF_SUCCESS:
                    return {"status": login_status}

        from_date, to_date = generate_datetime(1 if evn_area.get("name") == EVN_NAME.CPC else monthly_start, offset=1)

        if evn_area.get("name") == EVN_NAME.CPC:
            fetch_data = await self.request_update_evncpc(customer_id)
            
        elif evn_area.get("name") == EVN_NAME.HANOI:            
            fetch_data = await self.request_update_evnhanoi(
                username, password, customer_id, from_date, to_date
            )

        elif evn_area.get("name") == EVN_NAME.SPC:
            fetch_data = await self.request_update_evnspc(
                customer_id, from_date, to_date
            )

        elif evn_area.get("name") == EVN_NAME.NPC:
            fetch_data = await self.request_update_evnnpc(
                customer_id, from_date, to_date
            )

        elif evn_area.get("name") == EVN_NAME.HCMC:
            fetch_data = await self.request_update_evnhcmc(
                username, password, customer_id, from_date, to_date
            )

        if fetch_data["status"] == CONF_SUCCESS:
            return formatted_result(fetch_data)

        return fetch_data

    async def login_evnhanoi(self, username, password) -> str:
        """Create EVN login session corresponding with EVNHANOI Endpoint"""

        headers = {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/104.0.0.0 Safari/537.36",
            "Accept": "application/json",
            "Connection": "keep-alive",
        }

        payload = {
            "username": username,
            "password": password,
            "client_id": "httplocalhost4500",
            "client_secret": "secret",
            "grant_type": "password",
        }

        resp = await self._session.post(
            url=self._evn_area.get("evn_login_url"), data=payload, headers=headers
        )

        status, resp_json = await json_processing(resp)
        if status != CONF_SUCCESS:
            return status

        if ("error" in resp_json) and (resp_json["error"] == "invalid_grant"):
            return CONF_ERR_INVALID_AUTH

        elif "access_token" in resp_json:
            self._evn_area["access_token"] = resp_json["access_token"]
            if "expires_in" in resp_json:
                expires_in = resp_json["expires_in"]
                self._evn_area["token_expiry"] = time.time() + expires_in
            return CONF_SUCCESS

        _LOGGER.error(f"Error while logging in EVN Endpoints: {resp_json}")
        return CONF_ERR_UNKNOWN

    async def login_evnhcmc(self, username, password) -> str:
        """Create EVN login session corresponding with EVNHCMC Endpoint"""

        headers = {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/104.0.0.0 Safari/537.36",
            "Accept": "application/json",
            "Accept-Encoding": "gzip, deflate, br",
            "Connection": "keep-alive",
        }

        payload = {"u": username, "p": password}

        ssl_context = await self.hass.async_add_executor_job(create_ssl_context)

        resp = await self._session.post(
            url=self._evn_area.get("evn_login_url"),
            data=payload,
            ssl=ssl_context,
            headers=headers,
        )

        status, resp_json = await json_processing(resp)
        if status != CONF_SUCCESS:
            return status

        login_state = resp_json.get("state")

        if login_state in (CONF_SUCCESS, "login"):
            evn_session, expires_str = extract_cookie(resp, "evn_session")

            if evn_session:
                expires = None
                if expires_str:
                    try:
                        expires = parser.parse(expires_str)
                    except (ValueError, OverflowError):
                        _LOGGER.debug("Cannot parse EVNHCMC cookie expiry: %s", expires_str)

                if expires is None:
                    expires = dt_util.utcnow() + HCMC_DEFAULT_SESSION_LIFETIME
                elif expires.tzinfo is None:
                    expires = expires.replace(tzinfo=timezone.utc)

                self._evn_area["evn_session"] = evn_session
                self._evn_area["expires"] = expires
                _LOGGER.debug("EVNHCMC login successful, session expires at %s", expires)
                return CONF_SUCCESS

        _LOGGER.error("Unable to login into EVNHCMC (state=%s)", login_state)
        return CONF_ERR_INVALID_AUTH

    async def login_evnnpc(self, username, password) -> str:
        """Create EVN login session corresponding with EVNNPC Endpoint"""

        payload = {"username": username, "password": password}

        auth_header = base64.b64encode(
            (
                "A21FA5C-34BE-42D7-AE70-8BF03C1EE540:026A64EF-2A91-4973-AA20-6E8A2B66D560"
            ).encode()
        ).decode()

        headers = {
            "User-Agent": "NPCApp/1 CFNetwork/1240.0.4 Darwin/20.6.0",
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "Accept-Encoding": "gzip, deflate, br",
            "Connection": "keep-alive",
            "Authorization": f"Basic {auth_header}",
        }

        ssl_context = await self.hass.async_add_executor_job(create_ssl_context)

        resp = await self._session.post(
            url=self._evn_area.get("evn_login_url"),
            data=payload,
            headers=headers,
            ssl=ssl_context,
        )

        status, resp_json = await json_processing(resp)
        if status != CONF_SUCCESS:
            return status

        if not (
            "message" in resp_json and resp_json["message"] == "Login successfully."
        ):
            return CONF_ERR_INVALID_AUTH

        self._evn_area["access_token"] = resp_json["access_token"]
        self._evn_area["token_expiry"] = time.time() + resp_json.get("expires_in", 3600)
        return CONF_SUCCESS

    async def login_evncpc(self, username, password) -> str:
        """Create EVN login session corresponding with EVNCPC Endpoint"""

        payload = {
            "username": username,
            "password": password,
            "scope": "CSKH",
            "grant_type": "password",
        }

        basic_auth = "CSKH_Swagger:1q2w3e*"
        auth_header = base64.b64encode(basic_auth.encode()).decode()

        headers = {
            "Authorization": f"Basic {auth_header}",
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/104.0.0.0 Safari/537.36",
            "Accept": "application/json",
            "Accept-Encoding": "gzip, deflate, br",
            "Connection": "keep-alive",
        }

        resp = await self._session.post(
            url=self._evn_area.get("evn_login_url"), data=payload, headers=headers
        )

        status, resp_json = await json_processing(resp)
        if status != CONF_SUCCESS:
            return status

        if ("error" in resp_json) and (resp_json["error"] == "invalid_grant"):
            return CONF_ERR_INVALID_AUTH

        elif "access_token" in resp_json:
            self._evn_area["access_token"] = resp_json["access_token"]
            self._evn_area["token_expiry"] = time.time() + resp_json.get("expires_in", 3600)
            return CONF_SUCCESS

        _LOGGER.error(f"Error while logging in EVN Endpoints: {resp_json}")
        return CONF_ERR_UNKNOWN

    async def login_evnspc(self, username, password, customer_id) -> str:
        """Create EVN login session corresponding with EVNSPC Endpoint"""

        payload = {
            "strUsername": username,
            "strPassword": password,
            "strDeviceID": customer_id,
        }

        headers = {
            "User-Agent": "evnapp/59 CFNetwork/1240.0.4 Darwin/20.6.0",
            "Accept-Language": "vi-vn",
            "Accept-Encoding": "gzip, deflate, br",
            "Connection": "keep-alive",
            "Content-Type": "application/json; charset=utf-8",
        }

        resp = await self._session.post(
            url=self._evn_area.get("evn_login_url"),
            data=json.dumps(payload),
            headers=headers,
            ssl=False,
        )

        status, resp_json = await json_processing(resp)

        if status != CONF_SUCCESS:
            return status

        if not ("maKH" in resp_json and "token" in resp_json):
            return CONF_ERR_UNKNOWN

        if resp_json["maKH"] == "":
            return CONF_ERR_INVALID_AUTH

        self._evn_area["access_token"] = resp_json["token"]
        self._evn_area["token_expiry"] = time.time() + resp_json.get("expires_in", 3600)
        return CONF_SUCCESS

    async def request_update_evnhanoi(
        self, username, password, customer_id, from_date, to_date, last_index="001"
    ):
        """Request new update from EVNHANOI Server"""

        if self.is_token_expired():
            login_status = await self.login_evnhanoi(username, password)
            if login_status != CONF_SUCCESS:
                return {"status": login_status, "data": "Token expired and failed to reauthenticate"}

        headers = {
            "Authorization": f"Bearer {self._evn_area.get('access_token')}",
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/104.0.0.0 Safari/537.36",
            "Content-Type": "application/json",
            "Connection": "keep-alive",
        }

        data = {
            "maDiemDo": f"{customer_id}{last_index}",
            "maDonVi": f"{customer_id[0:6]}",
            "maXacThuc": "EVNHN",
            "ngayDau": from_date,
            "ngayCuoi": to_date,
        }

        ssl_context = await self.hass.async_add_executor_job(ssl.create_default_context)

        resp = await self._session.post(
            url=self._evn_area.get("evn_data_url"),
            data=json.dumps(data),
            headers=headers,
            ssl=ssl_context,
        )

        status, resp_json = await json_processing(resp)

        if status != CONF_SUCCESS:
            return resp_json

        if resp_json.get("isError"):

            if resp_json.get("code") == 400:

                if last_index == "001":
                    return await self.request_update_evnhanoi(
                        username, password, customer_id, from_date, to_date, last_index="1"
                    )

                return {"status": CONF_ERR_INVALID_ID, "data": resp_json}

            _LOGGER.error(f"Cannot request new data from EVN Server: {resp_json}")

            return {"status": resp_json.get("code"), "data": resp_json}

        sub_data = resp_json["data"]["chiSoNgay"]

        first_index = 0
        latest_index = -1 if len(sub_data) > 1 else 0
        prev_index = -2 if len(sub_data) > 1 else 0
        prevprev_index = -3 if len(sub_data) > 2 else prev_index

        from_date = parser.parse(sub_data[first_index]["ngay"], dayfirst=True)
        to_date = parser.parse(sub_data[latest_index]["ngay"], dayfirst=True)
        previous_date = parser.parse(sub_data[prev_index]["ngay"], dayfirst=True)

        econ_total_new = round(safe_float(sub_data[latest_index].get("sg")), 2)
        econ_total_start = round(safe_float(sub_data[first_index].get("sg")), 2)
        econ_total_prev = round(safe_float(sub_data[prev_index].get("sg")), 2)
        econ_total_prevprev = round(safe_float(sub_data[prevprev_index].get("sg")), 2)

        econ_daily_new = round(max(econ_total_new - econ_total_prev, 0.0), 2)
        econ_daily_old = round(max(econ_total_prev - econ_total_prevprev, 0.0), 2)

        fetched_data = {
            "status": CONF_SUCCESS,
            ID_ECON_TOTAL_OLD: econ_total_start,
            ID_ECON_TOTAL_NEW: econ_total_new,
            ID_ECON_DAILY_OLD: econ_daily_old,
            ID_ECON_DAILY_NEW: econ_daily_new,
            ID_ECON_MONTHLY_NEW: round(econ_total_new - econ_total_start, 2),
            "to_date": to_date.date(),
            "from_date": from_date.date(),
            "previous_date": previous_date.date(),
        }

        data = {
            "maKhachHang": customer_id,
            "maDonViQuanLy": f"{customer_id[0:6]}",
        }

        resp = await self._session.post(
            url=self._evn_area.get("evn_payment_url"),
            data=json.dumps(data),
            headers=headers,
            ssl=ssl_context,
        )
        status, resp_json = await json_processing(resp)

        payment_status = CONF_ERR_UNKNOWN
        m_payment_status = 0

        if status == CONF_SUCCESS and not resp_json["isError"]:
            if len(resp_json["data"]["listThongTinNoKhachHangVm"]):
                payment_status = STATUS_PAYMENT_NEEDED
                m_payment_status = int(
                    resp_json["data"]["listThongTinNoKhachHangVm"][0][
                        "tongTien"
                    ].replace(".", "")
                )
            else:
                payment_status = STATUS_N_PAYMENT_NEEDED

        fetched_data.update(
            {ID_PAYMENT_NEEDED: payment_status, ID_M_PAYMENT_NEEDED: m_payment_status}
        )

        return fetched_data

    def is_token_expired(self) -> bool:
        expiry_time = self._evn_area.get("token_expiry", 0)
        return time.time() > expiry_time

    async def request_update_evnhcmc(self, username, password, customer_id, from_date, to_date):
        """Request new update from EVNHCMC Server"""

        evn_session_expires = self._evn_area.get("expires")
        if isinstance(evn_session_expires, datetime):
            evn_session_expires = evn_session_expires.astimezone(timezone.utc)
        else:    
            evn_session_expires = None

        if not evn_session_expires or dt_util.utcnow() >= evn_session_expires:
            _LOGGER.debug("EVNHCMC session missing or expired, logging in again")
            login_status = await self.login_evnhcmc(username, password)
            if login_status != CONF_SUCCESS:
                return {"status": login_status, "data": "EVNHCMC login failed"}

        headers = {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/104.0.0.0 Safari/537.36",
            "Accept": "application/json",
            "Accept-Encoding": "gzip, deflate, br",
            "Connection": "keep-alive",
            "Cookie": f"evn_session={self._evn_area.get('evn_session')}",
        }

        ssl_context = await self.hass.async_add_executor_job(ssl.create_default_context)

        # Fetch at least HCMC_HISTORY_DAYS of readings (not only the current
        # billing period) so statistics gaps can be back-filled.
        billing_from = parser.parse(from_date, dayfirst=True).date()
        history_from = dt_util.now().date() - timedelta(days=HCMC_HISTORY_DAYS)
        fetch_from = min(billing_from, history_from).strftime("%d/%m/%Y")

        resp = await self._session.post(
            url=self._evn_area.get("evn_data_url"),
            data={
                "input_makh": customer_id,
                "input_tungay": fetch_from,
                "input_denngay": to_date,
            },
            ssl=ssl_context,
            headers=headers,
        )
        status, resp_json = await json_processing(resp)

        if status != CONF_SUCCESS:
            return resp_json

        state = resp_json.get("state")

        if state != CONF_SUCCESS:
            if state == "error_login":
                return {"status": CONF_ERR_INVALID_AUTH, "data": resp.status}

            _LOGGER.error(
                f"Cannot request new data from EVN Server for customer ID: {customer_id}\n{resp_json}"
            )
            return {"status": state or CONF_ERR_UNKNOWN, "data": resp_json}

        resp_json = (resp_json.get("data") or {}).get("sanluong_tungngay") or []

        if not resp_json:
            return {
                "status": CONF_EMPTY,
                "data": f"No daily readings from {from_date} to {to_date}",
            }

        # Verified against a real response: "thoidiemdo" X carries the meter
        # reading taken at 00:00 of day X, i.e. the cumulative total at the END
        # of day X-1 (Tong[X] == reading[X+1] - reading[X]). The reading of
        # today is present while its "Tong" is still 0.
        readings: dict[date, float] = {}
        for item in resp_json:
            raw_date = item.get("thoidiemdo") or item.get("ngayFull")
            # tong_p_giao = all tariff periods; p_giao_bt is only the normal-hour
            # part on 3-price meters.
            raw_total = item.get("tong_p_giao") or item.get("p_giao_bt")
            if not raw_date or raw_total in (None, ""):
                continue
            try:
                reading_date = strip_date_range(raw_date).date()
            except (ValueError, OverflowError):
                _LOGGER.debug("Skipping EVNHCMC record with invalid date: %s", raw_date)
                continue
            readings[reading_date] = round(safe_float(raw_total), 2)

        if not readings:
            return {"status": CONF_EMPTY, "data": "No usable daily readings"}

        ordered = sorted(readings.items())

        latest_date, econ_total_new = ordered[-1]
        prev_date, econ_total_prev = ordered[-2] if len(ordered) > 1 else ordered[-1]
        econ_total_prevprev = ordered[-3][1] if len(ordered) > 2 else econ_total_prev
        # Start of the billing period (window may begin earlier)
        start_date, econ_total_start = next(
            ((day, total) for day, total in ordered if day >= billing_from), ordered[0]
        )

        econ_daily_new = round(max(econ_total_new - econ_total_prev, 0.0), 2)
        econ_daily_old = round(max(econ_total_prev - econ_total_prevprev, 0.0), 2)

        fetched_data = {
            "status": CONF_SUCCESS,
            ID_ECON_TOTAL_OLD: econ_total_start,
            ID_ECON_TOTAL_NEW: econ_total_new,
            ID_ECON_DAILY_NEW: econ_daily_new,
            ID_ECON_DAILY_OLD: econ_daily_old,
            ID_ECON_MONTHLY_NEW: round(econ_total_new - econ_total_start, 2),
            "to_date": latest_date - timedelta(days=1),
            "from_date": start_date,
            "previous_date": prev_date - timedelta(days=1),
            # (consumption day, cumulative kWh at the end of that day)
            ID_DAILY_SERIES: [
                (day - timedelta(days=1), total) for day, total in ordered
            ],
        }

        payment_status = CONF_ERR_UNKNOWN
        m_payment_status = 0

        # Payment info is optional: a failure here must never discard the
        # energy data fetched above.
        try:
            resp = await self._session.post(
                url=self._evn_area.get("evn_payment_url"),
                data={"input_makh": customer_id},
                ssl=ssl_context,
                headers=headers,
            )
            status, resp_json = await json_processing(resp)

            payment_data = (
                resp_json.get("data")
                if status == CONF_SUCCESS and isinstance(resp_json, dict)
                else None
            )

            if isinstance(payment_data, dict):
                if payment_data.get("isNo") == 1:
                    payment_status = STATUS_PAYMENT_NEEDED
                    total = (payment_data.get("info_no") or {}).get("TONG_TIEN")
                    if total:
                        m_payment_status = int(str(total).replace(".", ""))

                elif payment_data.get("isNo") == 0:
                    payment_status = STATUS_N_PAYMENT_NEEDED

        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError, AttributeError) as err:
            _LOGGER.debug(
                "[EVN ID %s] Cannot fetch EVNHCMC payment info: %s", customer_id, err
            )
            payment_status = CONF_ERR_UNKNOWN
            m_payment_status = 0

        fetched_data.update(
            {ID_PAYMENT_NEEDED: payment_status, ID_M_PAYMENT_NEEDED: m_payment_status}
        )

        return fetched_data

    async def request_update_evnnpc(
        self, customer_id, from_date, to_date, last_index="001"
    ):
        """Request new update from EVNNPC Server"""

        payload = {
            "ma": f"{customer_id}{last_index}",
            "start_intime": from_date.replace("/", "-"),
            "stop_intime": to_date.replace("/", "-"),
        }

        headers = {
            "User-Agent": "NPCApp/1 CFNetwork/1240.0.4 Darwin/20.6.0",
            "Content-Type": "application/json",
            "Connection": "keep-alive",
            "Authorization": f"Bearer {self._evn_area.get('access_token')}",
        }

        ssl_context = await self.hass.async_add_executor_job(ssl.create_default_context)

        resp = await self._session.post(
            url=self._evn_area.get("evn_data_url"),
            data=json.dumps(payload),
            headers=headers,
            ssl=ssl_context,
        )

        status, resp_json = await json_processing(resp)
        if status != CONF_SUCCESS:
            return resp_json

        valid_info = []

        for each_entity in resp_json:
            if "GHI_CHU" in each_entity and "LOAI_CHI_SO" in each_entity:
                if (
                    each_entity.get("GHI_CHU")
                    == "Sản lượng điện tiêu thụ của khách hàng"
                    and each_entity.get("LOAI_CHI_SO") == "P"
                ):
                    valid_info.append(each_entity)

        if valid_info == []:
            return {
                "status": CONF_ERR_NO_MONITOR,
                "data": str(resp_json[0]),
            }

        latest_index = 0
        prev_index = 1 if len(valid_info) > 1 else 0
        prevprev_index = 2 if len(valid_info) > 2 else prev_index
        start_index = -1 if len(valid_info) > 1 else 0

        from_date = parser.parse(valid_info[start_index]["THOI_GIAN_BAT_DAU"])
        to_date = parser.parse(valid_info[latest_index]["THOI_GIAN_BAT_DAU"])
        previous_date = parser.parse(valid_info[prev_index]["THOI_GIAN_BAT_DAU"])

        econ_total_new = round(safe_float(valid_info[latest_index].get("CHI_SO_KET_THUC")), 2)
        econ_total_start = round(safe_float(valid_info[start_index].get("CHI_SO_BAT_DAU")), 2)
        econ_total_prev = round(safe_float(valid_info[prev_index].get("CHI_SO_KET_THUC")), 2)
        econ_total_prevprev = round(safe_float(valid_info[prevprev_index].get("CHI_SO_KET_THUC")), 2)

        econ_daily_new = round(max(econ_total_new - econ_total_prev, 0.0), 2)
        econ_daily_old = round(max(econ_total_prev - econ_total_prevprev, 0.0), 2)

        fetched_data = {
            "status": CONF_SUCCESS,
            ID_ECON_TOTAL_NEW: econ_total_new,
            ID_ECON_TOTAL_OLD: econ_total_start,
            ID_ECON_DAILY_NEW: econ_daily_new,
            ID_ECON_DAILY_OLD: econ_daily_old,
            ID_ECON_MONTHLY_NEW: round(econ_total_new - econ_total_start, 2),
            "from_date": from_date.date(),
            "to_date": to_date.date(),
            "previous_date": previous_date.date(),
        }

        resp = await self._session.get(
            url=f'{self._evn_area.get("evn_payment_url")}{customer_id}',
            headers=headers,
            ssl=ssl_context,
        )
        status, resp_json = await json_processing(resp)

        payment_status = CONF_ERR_UNKNOWN
        m_payment_status = 0

        if status == CONF_SUCCESS and "data" in resp_json:
            if "customerInfo" in resp_json["data"] and "invoice" in resp_json[
                "data"
            ].get("customerInfo"):
                if len(resp_json["data"]["customerInfo"]["invoice"]):
                    paid_status = resp_json["data"]["customerInfo"]["invoice"][0].get(
                        "paid"
                    )

                    if paid_status:
                        payment_status = STATUS_N_PAYMENT_NEEDED
                    else:
                        payment_status = STATUS_PAYMENT_NEEDED
                        m_payment_status = resp_json["data"]["customerInfo"]["invoice"][
                            0
                        ].get("paymentTotalAmount")

        fetched_data.update(
            {
                ID_PAYMENT_NEEDED: payment_status,
                ID_M_PAYMENT_NEEDED: m_payment_status,
            }
        )

        return fetched_data

    async def request_update_evncpc(self, customer_id):
        """Request new update from EVNCPC Server"""

        headers = {
            "Authorization": f"Bearer {self._evn_area.get('access_token')}",
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/104.0.0.0 Safari/537.36",
            "Accept": "application/json",
            "Accept-Encoding": "gzip, deflate, br",
            "Connection": "keep-alive",
        }

        resp = await self._session.get(
            url=f"{self._evn_area.get('evn_data_url')}{customer_id}",
            headers=headers,
        )

        status, resp_json = await json_processing(resp)

        if status != CONF_SUCCESS:
            return resp_json

        fetched_data = {
            "status": CONF_SUCCESS,
            ID_ECON_DAILY_NEW: round(
                float(resp_json["electricConsumption"]["electricConsumptionToday"]), 2
            ),
            ID_ECON_DAILY_OLD: round(
                float(resp_json["electricConsumption"]["electricConsumptionYesterday"]),
                2,
            ),
            ID_ECON_MONTHLY_NEW: round(
                float(resp_json["electricConsumption"]["electricConsumptionThisMonth"]),
                2,
            ),
        }

        resp = await self._session.get(
            url=f"{self._evn_area.get('evn_payment_url')}{customer_id}",
            headers=headers,
        )

        status, resp_json = await json_processing(resp)

        if status != CONF_SUCCESS:
            return resp_json

        m_payment_status = 0
        payment_status = CONF_ERR_UNKNOWN

        if resp_json["status"] == 0:
            if "tinhTrangThanhToan" in resp_json["response"]:
                if resp_json["response"].get("tinhTrangThanhToan") == "Đã thanh toán":
                    payment_status = STATUS_N_PAYMENT_NEEDED
                else:
                    payment_status = STATUS_PAYMENT_NEEDED

                    if "tienHoaDon" in resp_json["response"]:
                        m_payment_status = int(
                            resp_json["response"]["tienHoaDon"]
                            .replace(".", "")
                            .replace("đ", "")
                        )

        current_einfo = resp_json["response"].get("dienNangHienTai")

        try:
            to_date = datetime.strptime(
                current_einfo.get("thoiDiem"), "%Hh%M - %d/%m/%Y"
            )
        except Exception:
            to_date = dt_util.now().date()

        fetched_data.update(
            {
                ID_PAYMENT_NEEDED: payment_status,
                ID_M_PAYMENT_NEEDED: m_payment_status,
                ID_ECON_TOTAL_NEW: round(
                    float(
                        current_einfo.get("chiSo").replace(".", "").replace(",", ".")
                    ),
                    2,
                ),
                ID_ECON_TOTAL_OLD: round(
                    float(
                        resp_json["response"]
                        .get("chiSoCuoiKy")
                        .replace(".", "")
                        .replace(",", ".")
                    ),
                    2,
                ),
                "to_date": to_date,
                "previous_date": to_date - timedelta(days=1),
            }
        )

        return fetched_data

    async def request_update_evnspc(
        self, customer_id, from_date, to_date, last_index="001"
    ):
        """Request new update from EVNSPC Server"""

        from_date_str = (parser.parse(from_date, dayfirst=True) - timedelta(days=1)).strftime("%Y%m%d")
        to_date_str = parser.parse(to_date, dayfirst=True).strftime("%Y%m%d")

        headers = {
            "User-Agent": "evnapp/59 CFNetwork/1240.0.4 Darwin/20.6.0",
            "Authorization": f"Bearer {self._evn_area.get('access_token')}",
            "Accept": "application/json",
            "Accept-Encoding": "gzip, deflate, br",
            "Accept-Language": "vi-vn",
            "Connection": "keep-alive",
        }

        status, resp_json = await fetch_with_retries(
            url=self._evn_area.get("evn_data_url"),
            headers=headers,
            params={
                "strMaDiemDo": f"{customer_id}{last_index}",
                "strFromDate": from_date_str,
                "strToDate": to_date_str,
            },
            session=self._session,
            api_name="Fetch EVN data"
        )

        if not resp_json:
            raise ValueError("Received empty response from EVN data API.")

        first_index = 0
        latest_index = -1 if len(resp_json) > 1 else 0
        prev_index = -2 if len(resp_json) > 1 else 0
        prevprev_index = -3 if len(resp_json) > 2 else prev_index

        from_date = parser.parse(resp_json[first_index]["strTime"], dayfirst=True)
        to_date = parser.parse(resp_json[latest_index]["strTime"], dayfirst=True)
        previous_date = parser.parse(resp_json[prev_index]["strTime"], dayfirst=True)

        econ_total_new = round(safe_float(resp_json[latest_index].get("dGiaoBT")), 2)
        econ_total_start = round(safe_float(resp_json[first_index].get("dGiaoBT")), 2)
        econ_total_prev = round(safe_float(resp_json[prev_index].get("dGiaoBT")), 2)
        econ_total_prevprev = round(safe_float(resp_json[prevprev_index].get("dGiaoBT")), 2)

        econ_daily_new = round(max(econ_total_new - econ_total_prev, 0.0), 2)
        econ_daily_old = round(max(econ_total_prev - econ_total_prevprev, 0.0), 2)

        fetched_data = {
            "status": CONF_SUCCESS,
            ID_ECON_TOTAL_OLD: econ_total_start,
            ID_ECON_TOTAL_NEW: econ_total_new,
            ID_ECON_DAILY_NEW: econ_daily_new,
            ID_ECON_DAILY_OLD: econ_daily_old,
            ID_ECON_MONTHLY_NEW: round(econ_total_new - econ_total_start, 2),
            "to_date": to_date.date(),
            "from_date": from_date.date(),
            "previous_date": previous_date.date(),
        }

        status, resp_json = await fetch_with_retries(
            url=self._evn_area.get("evn_payment_url"),
            headers=headers,
            params={
                "strMaKH": f"{customer_id}",
            },
            session=self._session,
            allow_empty=True,
            api_name="Payment data"
        )

        if status == CONF_SUCCESS and resp_json and isinstance(resp_json, list) and resp_json:
            m_payment_status = int(resp_json[0].get("lTongTien", 0))
            fetched_data.update({
                ID_PAYMENT_NEEDED: STATUS_PAYMENT_NEEDED,
                ID_M_PAYMENT_NEEDED: m_payment_status
            })
        else:
            fetched_data.update({
                ID_PAYMENT_NEEDED: STATUS_N_PAYMENT_NEEDED if status == CONF_EMPTY else CONF_ERR_UNKNOWN,
                ID_M_PAYMENT_NEEDED: 0
            })

        status, resp_json = await fetch_with_retries(
            url=self._evn_area.get("evn_loadshedding_url"),
            headers=headers,
            params={
                "strMaKH": f"{customer_id}",
            },
            session=self._session,
            api_name="EVN loadshedding data"
        )

        fetched_data[ID_LOADSHEDDING] = (
            resp_json[0].get("strThoiGianMatDien") if resp_json else STATUS_LOADSHEDDING if status == CONF_EMPTY else CONF_ERR_UNKNOWN
        )

        return fetched_data

    async def get_evn_info(self, customer_id):
        """Get EVN branch info"""
        file_path = os.path.join(os.path.dirname(__file__), "evn_branches.json")

        async def async_load_json():
            try:
                return await self.hass.async_add_executor_job(read_evn_branches_file, file_path)
            except Exception as ex:
                _LOGGER.error("Error loading EVN branch info: %s", str(ex))
                return None

        return await async_load_json()

async def json_processing(resp):
    resp_json: dict = {}

    if resp.status != 200:

        if resp.status == 401 or resp.status == 400:
            return CONF_ERR_INVALID_AUTH, {
                "status": CONF_ERR_INVALID_AUTH,
                "data": resp.status,
            }

        if resp.status == 405:
            return CONF_ERR_NOT_SUPPORTED, {
                "status": CONF_ERR_NOT_SUPPORTED,
                "data": resp.status,
            }

        _LOGGER.error(
            f"Cannot connect to EVN Server while requesting new data: status code {resp.status}"
        )
        return CONF_ERR_CANNOT_CONNECT, {
            "status": CONF_ERR_CANNOT_CONNECT,
            "data": resp.status,
        }

    try:
        res = await resp.text()
        if not res or not res.strip():
            return CONF_EMPTY, {"status": CONF_EMPTY, "data": {}}
        resp_json = json.loads(res, strict=False)

        state = CONF_SUCCESS if bool(resp_json) else CONF_EMPTY

    except Exception as error:
        _LOGGER.error(
            f"Unable to fetch data from EVN Server while requesting new data: {error}"
        )
        return CONF_ERR_UNKNOWN, {"status": CONF_ERR_UNKNOWN, "data": error}

    if state != CONF_SUCCESS:
        return state, {"status": state, "data": resp_json}

    return CONF_SUCCESS, resp_json

def formatted_result(raw_data: dict) -> dict:
    res = {}
    time_obj = dt_util.now()

    res["status"] = CONF_SUCCESS

    res[ID_ECON_TOTAL_NEW] = {
        "value": raw_data[ID_ECON_TOTAL_NEW],
        "info": raw_data["to_date"],
    }

    res[ID_ENERGY_TOTAL] = {
        "value": raw_data[ID_ECON_TOTAL_NEW],
    }

    res[ID_ECON_TOTAL_OLD] = {
        "value": raw_data[ID_ECON_TOTAL_OLD],
    }

    if raw_data[ID_ECON_MONTHLY_NEW] is not None:
        res[ID_ECON_MONTHLY_NEW] = {
            "value": raw_data[ID_ECON_MONTHLY_NEW],
        }
        res[ID_ECOST_MONTHLY_NEW] = {
            "value": calc_ecost(raw_data[ID_ECON_MONTHLY_NEW]),
        }

    if raw_data[ID_ECON_DAILY_NEW] is not None:
        if raw_data["to_date"] == time_obj.date():
            info = "hôm nay"
        elif raw_data["to_date"] == (time_obj - timedelta(days=1)).date():
            info = "hôm qua"
        else:
            info = f'ngày {raw_data["to_date"].strftime("%d/%m")}'

        res[ID_ECON_DAILY_NEW] = {"value": raw_data[ID_ECON_DAILY_NEW], "info": info}
        res[ID_ECOST_DAILY_NEW] = {
            "value": calc_ecost(raw_data[ID_ECON_DAILY_NEW]),
            "info": info,
        }

    if raw_data[ID_ECON_DAILY_OLD] is not None:
        if raw_data["previous_date"] == (time_obj - timedelta(days=2)).date():
            info = "hôm kia"
        elif raw_data["previous_date"] == (time_obj - timedelta(days=1)).date():
            info = "hôm qua"
        else:
            info = f'ngày {raw_data["previous_date"].strftime("%d/%m")}'

        res[ID_ECON_DAILY_OLD] = {"value": raw_data[ID_ECON_DAILY_OLD], "info": info}
        res[ID_ECOST_DAILY_OLD] = {
            "value": calc_ecost(raw_data[ID_ECON_DAILY_OLD]),
            "info": info,
        }

    res[ID_PAYMENT_NEEDED] = {
        "value": (
            None
            if (
                raw_data[ID_PAYMENT_NEEDED] != STATUS_N_PAYMENT_NEEDED
                and raw_data[ID_PAYMENT_NEEDED] != STATUS_PAYMENT_NEEDED
            )
            else raw_data[ID_PAYMENT_NEEDED]
        ),
        "info": (
            "mdi:comment-alert-outline"
            if raw_data[ID_PAYMENT_NEEDED] == STATUS_PAYMENT_NEEDED
            else (
                "mdi:comment-check-outline"
                if raw_data[ID_PAYMENT_NEEDED] == STATUS_N_PAYMENT_NEEDED
                else "mdi:comment-question-outline"
            )
        ),
    }

    res[ID_M_PAYMENT_NEEDED] = {
        "value": str(raw_data[ID_M_PAYMENT_NEEDED]),
        "info": (
            "mdi:alert-circle-outline"
            if raw_data[ID_M_PAYMENT_NEEDED] > 0
            else "mdi:checkbox-marked-circle-outline"
        ),
    }

    if raw_data.get(ID_LOADSHEDDING) is not None:
        original_content = raw_data.get(ID_LOADSHEDDING)
        formatted_content = (
            format_loadshedding(original_content)
            if original_content
            else STATUS_LOADSHEDDING
        )
    else:
        formatted_content = "Không hỗ trợ"

    res[ID_LOADSHEDDING] = {
        "value": formatted_content,
        "info": "mdi:transmission-tower-off",
    }

    if ID_FROM_DATE in raw_data:
        res[ID_FROM_DATE] = {"value": raw_data.get("from_date").strftime("%d/%m/%Y")}
    else:
        first_day_of_month = time_obj.replace(day=1)
        res[ID_FROM_DATE] = {"value": first_day_of_month.strftime("%d/%m/%Y")}

    res[ID_TO_DATE] = {"value": raw_data.get("to_date").strftime("%d/%m/%Y")}

    res[ID_LATEST_UPDATE] = {"value": time_obj}

    if raw_data.get(ID_DAILY_SERIES):
        res[ID_DAILY_SERIES] = {"value": raw_data[ID_DAILY_SERIES]}

    return res

def get_evn_info(evn_customer_id: str):
    """Get EVN infomations based on Customer ID -> EVN Company, location, branches,..."""

    for index, each_area in enumerate(VIETNAM_EVN_AREA):
        for each_pattern in each_area.pattern:
            if each_pattern in evn_customer_id:

                evn_branch = "Unknown"

                file_path = os.path.join(os.path.dirname(__file__), "evn_branches.json")

                with open(file_path) as f:
                    evn_branches_list = json.load(f)

                    for evn_id in evn_branches_list:
                        if evn_id in evn_customer_id:
                            evn_branch = evn_branches_list[evn_id]

                return {
                    "status": CONF_SUCCESS,
                    "customer_id": evn_customer_id,
                    "evn_area": asdict(each_area),
                    "evn_name": each_area.name,
                    "evn_location": each_area.location,
                    "evn_branch": evn_branch,
                }

    return {"status": CONF_ERR_NOT_SUPPORTED}

def generate_datetime(monthly_start=1, offset=0):
    """Generate Datetime as string for requesting data purposes"""

    # Example:

    #   EVNSPC
    #   if offset == 1 means:
    #       When requesting to EVN endpoints for date 10/09/2022,
    #       the e-data returned from server would contain:
    #           - Total e-consumption data on 09/09/2022
    #           - E-monitor value at 23:59 09/09/2022

    #   if offset == 0 means:
    #       When requesting to EVN endpoints for date 10/09/2022,
    #       the e-data returned from server would contain:
    #           - Latest e-consumption data on 10/09/2022
    #           - E-monitor value at 23:59 10/09/2022

    from_date = ""
    time_obj = dt_util.now()

    current_day = int(time_obj.strftime("%-d"))
    monthly_start_str = "{:0>2}".format(monthly_start - 1 + offset)

    to_date = (time_obj - timedelta(days=1 - offset)).strftime("%d/%m/%Y")

    # Example: billing start date is 08/09/2022
    #           and current date is 09/09/2022
    if current_day > monthly_start:
        from_date = f"{monthly_start_str}/{time_obj.strftime('%m/%Y')}"

    else:
        last_month = int(time_obj.strftime("%-m")) - 1

        # If current month >= 2
        if last_month:
            last_month_str = "{:0>2}".format(last_month)
            from_date = (
                f"{monthly_start_str}/{last_month_str}/{time_obj.strftime('%Y')}"
            )

        # If current month == 1
        #   last_month must be 12 and change Year to Last Year
        else:
            last_year = int(time_obj.strftime("%Y")) - 1
            from_date = f"{monthly_start_str}/12/{last_year}"

    return from_date, to_date

def calc_ecost(kwh: float) -> str:
    """Calculate electric cost based on e-consumption"""

    total_price = 0.0

    e_stage_list = list(VIETNAM_ECOST_STAGES.keys())

    for index, e_stage in enumerate(e_stage_list):
        if kwh < e_stage:
            break

        if e_stage == e_stage_list[-1]:
            total_price += (kwh - e_stage) * VIETNAM_ECOST_STAGES[e_stage]
        else:
            next_stage = e_stage_list[index + 1]
            total_price += (
                (next_stage - e_stage) if kwh > next_stage else (kwh - e_stage)
            ) * VIETNAM_ECOST_STAGES[e_stage]

    total_price = int(round((total_price / 100) * (100 + VIETNAM_ECOST_VAT)))

    return str(total_price)

def safe_float(value, default=0.0):
    try:
        return float(str(value).replace(",", "")) if value is not None else default
    except ValueError:
        return default

def format_loadshedding(raw_value: str) -> str:
    try:
        if not raw_value or 'đến' not in raw_value:
            return STATUS_LOADSHEDDING
            
        start, end = raw_value.replace('từ ', '').replace(' ngày', '').split('đến')
        start = start.strip().split()
        end = end.strip().split()
        if len(start) != 2 or len(end) != 2:
            return STATUS_LOADSHEDDING

        start_time, start_date = start
        end_time, end_date = end

        start_time = start_time[:-3]
        end_time = end_time[:-3]
        start_date = start_date[:-5]
        end_date = end_date[:-5]

        return f"{start_time} {start_date} - {end_time} {end_date}"
    
    except Exception as e:
        return STATUS_LOADSHEDDING

def extract_cookie(resp, name):
    """Return (value, expires) of cookie `name` from a response.

    Looks at all Set-Cookie headers (headers.get() only returns the first one).
    """
    morsel = resp.cookies.get(name)
    if morsel is not None and morsel.value:
        return morsel.value, (morsel["expires"] or None)

    # Fallback for headers aiohttp's cookie parser could not handle
    for header in resp.headers.getall("Set-Cookie", []):
        parts = [part.strip() for part in header.split(";")]
        if parts and parts[0].startswith(f"{name}="):
            value = parts[0].split("=", 1)[1]
            expires = next(
                (
                    part.split("=", 1)[1]
                    for part in parts[1:]
                    if part.lower().startswith("expires=")
                ),
                None,
            )
            return (value or None), expires

    return None, None

def strip_date_range(date_str):
    if "đến" in date_str:
        stripped_date = date_str.split("đến")[1].strip()
    else:
        stripped_date = date_str.strip()
    return parser.parse(stripped_date, dayfirst=True)

async def fetch_with_retries(
    url, headers, params, max_retries=3, session=None, allow_empty=False, api_name="API"
):
    """Fetch data with retry mechanism."""
    for attempt in range(max_retries):
        try:
            resp = await session.get(url=url, headers=headers, params=params, ssl=False)
            status, resp_json = await json_processing(resp)
            
            if status == CONF_EMPTY:
                return CONF_EMPTY, []

            if status == CONF_SUCCESS or (allow_empty and status == CONF_EMPTY):
                return status, resp_json
            
            _LOGGER.error(f"Attempt {attempt + 1}/{max_retries} failed for {api_name}: {resp_json}")
        
        except Exception as e:
            _LOGGER.error(f"Attempt {attempt + 1}/{max_retries} encountered an error: {str(e)}")

    raise Exception(f"Failed to fetch data of {api_name} after {max_retries} attempts.")

AREA_FIELDS = tuple(field.name for field in fields(Area))

def clean_area(area: dict) -> dict:
    """Area config without the session tokens that login methods add to it."""
    return {key: area.get(key) for key in AREA_FIELDS if key in area}

def get_evn_info_sync(customer_id: str, branches_data=None):
    """Synchronous helper to get EVN info"""
    for index, each_area in enumerate(VIETNAM_EVN_AREA):
        for each_pattern in each_area.pattern:
            if each_pattern in customer_id:
                evn_branch = "Unknown"

                if branches_data:
                    for evn_id in branches_data:
                        if evn_id in customer_id:
                            evn_branch = branches_data[evn_id]

                return {
                    "status": CONF_SUCCESS,
                    "customer_id": customer_id,
                    "evn_area": asdict(each_area),
                    "evn_name": each_area.name,
                    "evn_location": each_area.location,
                    "evn_branch": evn_branch,
                }

    return {"status": CONF_ERR_NOT_SUPPORTED}

async def get_evn_info(hass: HomeAssistant, customer_id: str):
    """Async wrapper for EVN info"""
    return await hass.async_add_executor_job(get_evn_info_sync, customer_id)
