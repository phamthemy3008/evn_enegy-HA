"""Setup and manage HomeAssistant Entities."""

import logging
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Any
import os

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
    async_add_external_statistics,
    get_last_statistics,
)
from homeassistant.components.sensor import (
    DOMAIN as ENTITY_DOMAIN,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util

from . import evn_power_insights
from .const import (
    AUTH_FAILURE_THRESHOLD,
    CONF_AREA,
    CONF_CUSTOMER_ID,
    CONF_DEVICE_MANUFACTURER,
    CONF_DEVICE_MODEL,
    CONF_DEVICE_NAME,
    CONF_DEVICE_SW_VERSION,
    CONF_ERR_INVALID_AUTH,
    CONF_ERR_UNKNOWN,
    CONF_MONTHLY_START,
    CONF_PASSWORD,
    CONF_SUCCESS,
    CONF_USERNAME,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    ID_DAILY_SERIES,
    ID_ECON_DAILY_NEW,
    ID_ECON_TOTAL_NEW,
    ID_ECON_TOTAL_OLD,
    ID_ENERGY_TOTAL,
    ID_FROM_DATE,
    ID_TO_DATE,
    REMOVED_SENSOR_KEYS,
)
from .types import EVN_SENSORS, EVNSensorEntityDescription

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1

# Bump when the statistics writer changes, to force one rewrite after upgrade
# even if the meter reading has not changed since the last poll.
STATS_VERSION = 2


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
):
    """Setup the sensor platform."""

    # Device + coordinator are created (and first-refreshed) in __init__.py
    evn_device: EVNDevice = hass.data[DOMAIN][entry.entry_id]

    # Remove entities of sensors that no longer exist (v0.2.0) so they do not
    # linger as orphaned "unavailable" entities.
    ent_reg = er.async_get(hass)
    for key in REMOVED_SENSOR_KEYS:
        unique_id = f"{evn_device._customer_id}_{key}".lower()
        if entity_id := ent_reg.async_get_entity_id(ENTITY_DOMAIN, DOMAIN, unique_id):
            _LOGGER.info("Removing obsolete entity %s", entity_id)
            ent_reg.async_remove(entity_id)

    async_add_entities(
        [EVNSensor(evn_device, description, hass) for description in EVN_SENSORS]
    )


class EVNDevice:
    """EVN Device Instance"""

    def __init__(self, entry_id, dataset, api: evn_power_insights.EVNAPI) -> None:
        """Construct Device wrapper."""
        self._entry_id = entry_id
        self._name = f"{CONF_DEVICE_NAME}: {dataset[CONF_CUSTOMER_ID]}"
        self._coordinator: DataUpdateCoordinator = None
        self.hass = api.hass
        self._username = dataset.get(CONF_USERNAME)
        self._password = dataset.get(CONF_PASSWORD)
        self._area_name = dataset.get(CONF_AREA)
        self._customer_id = dataset.get(CONF_CUSTOMER_ID)
        self._monthly_start = dataset.get(CONF_MONTHLY_START)
        self._api = api
        self._data = {}
        self._branches_data = None  # Will store the branch data
        self._energy_state = None
        self._auth_failures = 0
        self._store = Store(
            self.hass, STORAGE_VERSION, f"{DOMAIN}.{self._entry_id}.energy_state"
        )

    async def async_load_branches(self):
        """Load EVN branches data asynchronously"""
        try:
            file_path = os.path.join(
                os.path.dirname(evn_power_insights.__file__), "evn_branches.json"
            )
            self._branches_data = await self.hass.async_add_executor_job(
                evn_power_insights.read_evn_branches_file, file_path
            )
        except Exception as ex:
            _LOGGER.error("Error loading branches data: %s", str(ex))

    async def async_load_energy_state(self):
        """Load persisted energy state."""
        if self._energy_state is not None:
            return

        stored = await self._store.async_load()
        self._energy_state = stored or {
            "last_total": None,
            "last_stat_date": None,
        }

    async def async_save_energy_state(self):
        """Persist energy state."""
        if self._energy_state is None:
            return
        await self._store.async_save(self._energy_state)

    # ------------------------------------------------------------------
    # Statistics
    # ------------------------------------------------------------------

    @property
    def _statistic_id(self) -> str:
        return f"{DOMAIN}:{self._customer_id.lower()}_energy_backdate"

    def _statistic_metadata(self) -> StatisticMetaData:
        return StatisticMetaData(
            has_mean=False,
            has_sum=True,
            mean_type=StatisticMeanType.NONE,
            name=f"{self._name} EVN Energy (theo thoi diem do)",
            source=DOMAIN,
            statistic_id=self._statistic_id,
            unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            unit_class="energy",
        )

    def _time_zone(self) -> tzinfo:
        if self.hass.config.time_zone:
            return dt_util.get_time_zone(self.hass.config.time_zone)
        return dt_util.UTC

    @staticmethod
    def _midnight_utc(day: date, tz: tzinfo) -> datetime:
        """Local midnight of `day` as UTC (HA requires top-of-hour starts)."""
        return dt_util.as_utc(datetime.combine(day, time.min, tzinfo=tz))

    async def _process_new_reading(self) -> None:
        """Write statistics when the meter reading changed (or after an upgrade)."""
        current_total = self._data.get(ID_ENERGY_TOTAL, {}).get("value")
        if current_total is None:
            return

        await self.async_load_energy_state()

        if (
            self._energy_state.get("last_total") == current_total
            and self._energy_state.get("stats_version") == STATS_VERSION
        ):
            _LOGGER.debug(
                "[EVN ID %s] No data change (total=%.2f), skipping statistics write",
                self._customer_id, current_total,
            )
            return

        if not await self._write_backdated_statistics():
            # Keep last_total unchanged so the write is retried on the next poll
            return

        self._energy_state.update(
            {
                "last_total": current_total,
                "stats_version": STATS_VERSION,
                "last_update": dt_util.utcnow().isoformat(),
            }
        )
        # Values of the removed derived/delta sensors (< v0.2.0)
        self._energy_state.pop("derived_total", None)
        self._energy_state.pop("last_delta", None)
        await self.async_save_energy_state()

    async def _write_backdated_statistics(self) -> bool:
        """Write external statistics. Returns False if the write must be retried."""
        series = self._data.get(ID_DAILY_SERIES, {}).get("value")
        if series:
            return await self._write_series_statistics(series)
        return await self._write_legacy_statistics()

    async def _write_series_statistics(self, series: list[tuple[date, float]]) -> bool:
        """Write one statistics row per day from the API's daily readings.

        `series` holds (consumption_day, cumulative kWh at the end of that day).
        Every poll rewrites the whole fetched window, which is idempotent and
        back-fills days missed while HA was down or EVN published late.
        """
        series = sorted(series)
        tz = self._time_zone()
        statistic_id = self._statistic_id

        try:
            last = await get_instance(self.hass).async_add_executor_job(
                get_last_statistics, self.hass, 1, statistic_id, True, {"sum"}
            )
        except Exception as err:  # recorder not ready, DB error...
            _LOGGER.warning(
                "[EVN ID %s] Cannot read existing statistics: %s", self._customer_id, err
            )
            return False

        baseline = self._statistics_baseline(series, last.get(statistic_id) or [], tz)

        for (_, prev_total), (day, total) in zip(series, series[1:]):
            if total < prev_total:
                _LOGGER.warning(
                    "[EVN ID %s] Meter reading decreased on %s (%.2f -> %.2f)",
                    self._customer_id, day, prev_total, total,
                )

        stats_data = [
            StatisticData(start=self._midnight_utc(day, tz), sum=round(total - baseline, 2))
            for day, total in series
        ]

        try:
            async_add_external_statistics(self.hass, self._statistic_metadata(), stats_data)
        except Exception as err:
            _LOGGER.warning(
                "[EVN ID %s] Failed to write statistics: %s",
                self._customer_id, err, exc_info=True,
            )
            return False

        _LOGGER.info(
            "[EVN ID %s] Wrote %d daily statistics rows (%s -> %s)",
            self._customer_id, len(stats_data), series[0][0], series[-1][0],
        )
        return True

    def _statistics_baseline(
        self, series: list[tuple[date, float]], last_rows: list[dict], tz: tzinfo
    ) -> float:
        """Offset to subtract from meter readings to obtain the statistic `sum`.

        HA counts the whole `sum` of the very first row as that period's
        consumption, so a brand-new statistic must start at 0 instead of at
        the meter reading. Existing statistics are continued: the offset is
        derived from the newest stored row, so older absolute-valued data
        (< v0.2.0) keeps an offset of 0.
        """
        if not last_rows:
            return series[0][1]

        last_day = dt_util.utc_from_timestamp(last_rows[0]["start"]).astimezone(tz).date()
        last_sum = last_rows[0]["sum"] or 0.0

        readings = dict(series)
        if last_day in readings:
            reference = readings[last_day]
        else:
            earlier = [total for day, total in series if day <= last_day]
            if earlier:
                reference = earlier[-1]
            else:
                # Gap longer than the fetched window: consumption during the
                # gap cannot be recovered; continue without a jump.
                _LOGGER.info(
                    "[EVN ID %s] Statistics gap since %s cannot be back-filled",
                    self._customer_id, last_day,
                )
                reference = series[0][1]

        return round(reference - last_sum, 2)

    async def _write_legacy_statistics(self) -> bool:
        """Anchor-based statistics for areas without a daily series."""
        to_date_str = self._data.get(ID_TO_DATE, {}).get("value")
        from_date_str = self._data.get(ID_FROM_DATE, {}).get("value")

        if not to_date_str:
            _LOGGER.debug("[EVN ID %s] No to_date in data, skipping statistics write", self._customer_id)
            return True

        try:
            to_date = datetime.strptime(to_date_str, "%d/%m/%Y").date()
        except ValueError:
            _LOGGER.warning("[EVN ID %s] Invalid to_date format: %s", self._customer_id, to_date_str)
            return True

        # EVN API sometimes stamps readings with today's date (e.g. 11 AM fetch)
        # even though the data belongs to yesterday — shift back to t-1 in that case.
        today = dt_util.now().date()
        if to_date >= today:
            to_date = today - timedelta(days=1)

        await self.async_load_energy_state()
        last_stat_date = self._energy_state.get("last_stat_date")
        last_econ_total = self._energy_state.get("last_econ_total")

        econ_total_new = self._data.get(ID_ECON_TOTAL_NEW, {}).get("value")
        econ_total_old = self._data.get(ID_ECON_TOTAL_OLD, {}).get("value")
        econ_daily_new_val = self._data.get(ID_ECON_DAILY_NEW, {}).get("value")

        if econ_total_new is None:
            _LOGGER.warning("[EVN ID %s] Missing econ_total_new", self._customer_id)
            return True

        if last_stat_date == to_date.isoformat() and last_econ_total == econ_total_new:
            _LOGGER.debug(
                "[EVN ID %s] No data change for %s (sum=%.2f), skipping statistics write",
                self._customer_id, to_date, econ_total_new,
            )
            return True

        tz = self._time_zone()
        stats_data = []

        # Anchor billing-period start — zeroes old incorrect spike at billing start
        if from_date_str and econ_total_old is not None:
            try:
                from_date = datetime.strptime(from_date_str, "%d/%m/%Y").date()
                stats_data.append(
                    StatisticData(start=self._midnight_utc(from_date - timedelta(days=1), tz), sum=econ_total_old)
                )
                stats_data.append(
                    StatisticData(start=self._midnight_utc(from_date, tz), sum=econ_total_old)
                )
            except ValueError:
                pass

        # Previous measurement day — enables daily delta in Energy Dashboard
        if isinstance(econ_daily_new_val, (int, float)) and econ_daily_new_val >= 0:
            econ_total_prev = round(econ_total_new - econ_daily_new_val, 2)
            stats_data.append(
                StatisticData(start=self._midnight_utc(to_date - timedelta(days=1), tz), sum=econ_total_prev)
            )

        # Measurement date entry at midnight — bar appears on to_date in Energy Dashboard
        stats_data.append(StatisticData(start=self._midnight_utc(to_date, tz), sum=econ_total_new))

        try:
            async_add_external_statistics(self.hass, self._statistic_metadata(), stats_data)
            _LOGGER.info(
                "[EVN ID %s] Wrote statistics: to_date=%s (sum=%.2f), prev_day sum=%.2f",
                self._customer_id, to_date, econ_total_new,
                round(econ_total_new - (econ_daily_new_val or 0), 2),
            )
        except Exception as err:
            _LOGGER.warning(
                "[EVN ID %s] Failed to write backdated statistics: %s",
                self._customer_id, err, exc_info=True,
            )
            return False

        self._energy_state["last_stat_date"] = to_date.isoformat()
        self._energy_state["last_econ_total"] = econ_total_new
        await self.async_save_energy_state()
        return True

    # ------------------------------------------------------------------
    # Update
    # ------------------------------------------------------------------

    async def update(self) -> dict[str, Any]:
        """Update device data from EVN Endpoints.

        Raises UpdateFailed on any non-success status so the coordinator marks
        the update as failed (entities become unavailable, setup is retried on
        first refresh) instead of silently waiting for the next interval.
        Raises ConfigEntryAuthFailed (starts the re-authentication flow) when
        the credentials are rejected on first setup, or AUTH_FAILURE_THRESHOLD
        times in a row afterwards.
        Previous data is kept in self._data until a successful fetch.
        """

        new_data = await self._api.request_update(
            self._area_name, self._username, self._password, self._customer_id, self._monthly_start
        )
        status = new_data.get("status")

        if status == CONF_ERR_INVALID_AUTH:
            _LOGGER.info(
                "[EVN ID %s] Expired session, try reauthenticating.",
                self._customer_id,
            )

            login_state = await self._api.login(
                self._area_name, self._username, self._password, self._customer_id
            )

            if login_state == CONF_SUCCESS:
                new_data = await self._api.request_update(
                    self._area_name,
                    self._username,
                    self._password,
                    self._customer_id,
                    self._monthly_start,
                )
                status = new_data.get("status")
            else:
                status = login_state

        if status == CONF_ERR_INVALID_AUTH:
            self._auth_failures += 1
            first_setup = self._coordinator is None
            if first_setup or self._auth_failures >= AUTH_FAILURE_THRESHOLD:
                raise ConfigEntryAuthFailed(
                    f"[EVN ID {self._customer_id}] EVN rejected the username/password"
                )
        else:
            self._auth_failures = 0

        if status != CONF_SUCCESS:
            raise UpdateFailed(
                f"[EVN ID {self._customer_id}] Could not fetch new data - "
                f"status={status}, data={new_data.get('data')}"
            )

        self._data = new_data
        _LOGGER.info(
            "[EVN ID %s] Successfully fetched new data from EVN Server.",
            self._customer_id,
        )
        await self._process_new_reading()

        return self._data

    async def _async_update(self):
        """Fetch the latest data from EVN."""
        return await self.update()

    async def async_create_coordinator(self, hass: HomeAssistant) -> None:
        """Create the coordinator for this specific device."""
        if self._coordinator:
            return

        await self.async_load_branches()
        await self.async_load_energy_state()

        coordinator = DataUpdateCoordinator(
            hass,
            _LOGGER,
            name=f"{DOMAIN}-{self._customer_id}",
            update_method=self._async_update,
            update_interval=DEFAULT_SCAN_INTERVAL,
        )
        await coordinator.async_config_entry_first_refresh()
        self._coordinator = coordinator

    @property
    def coordinator(self) -> DataUpdateCoordinator | None:
        """Return coordinator associated."""
        return self._coordinator

    @property
    def branch_info(self):
        """Get branch info synchronously."""
        if self._branches_data is None:
            return {"status": CONF_ERR_UNKNOWN}
        return evn_power_insights.get_evn_info_sync(
            self._customer_id, self._branches_data
        )


class EVNSensor(CoordinatorEntity, SensorEntity):
    """EVN Sensor Instance."""

    def __init__(
        self, device: EVNDevice, description: EVNSensorEntityDescription, hass
    ):
        """Construct EVN sensor wrapper."""
        super().__init__(device.coordinator)

        self._device = device
        self._attr_name = f"{device._name} {description.name}"
        self._unique_id = str(f"{device._customer_id}_{description.key}").lower()
        self._default_name = description.name

        self.entity_id = (
            f"{ENTITY_DOMAIN}.{device._customer_id}_{description.key}".lower()
        )
        self.entity_description = description

    @property
    def unique_id(self) -> str:
        """Return a unique ID."""
        return self._unique_id

    @property
    def native_value(self):
        """Return the state of the sensor."""
        data = self.entity_description.value_fn(self._device._data)

        if self.entity_description.dynamic_name:
            self._attr_name = f"{self._default_name} {data.get('info')}"

        if self.entity_description.dynamic_icon:
            self._attr_icon = data.get("info")

        return data.get("value")

    @property
    def device_info(self):
        """Return a device description for device registry."""
        hw_version = f"by {self._device._area_name['name']}"

        evn_area = self._device.branch_info
        if (evn_area["status"] == CONF_SUCCESS) and (
            evn_area["evn_branch"] != "Unknown"
        ):
            hw_version = f"by {evn_area['evn_branch']}"

        return DeviceInfo(
            name=self._device._name,
            identifiers={(DOMAIN, self._device._customer_id)},
            manufacturer=CONF_DEVICE_MANUFACTURER,
            sw_version=CONF_DEVICE_SW_VERSION,
            hw_version=hw_version,
            model=CONF_DEVICE_MODEL,
        )

    @property
    def available(self) -> bool:
        """Return the availability of the sensor."""
        return super().available and self.native_value is not None

    @property
    def last_reset(self):
        if self.entity_description.state_class == SensorStateClass.TOTAL:
            data = self.entity_description.value_fn(self._device._data)

            return data.get("info")

        return None
