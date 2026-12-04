"""Constants for the EVN Data integration."""

from datetime import timedelta

DEFAULT_SCAN_INTERVAL = timedelta(hours=2)

# Consecutive "invalid credentials" results before asking the user to re-authenticate
AUTH_FAILURE_THRESHOLD = 3

# EVNHCMC: days of daily readings fetched on every poll (back-fills statistics gaps)
HCMC_HISTORY_DAYS = 30

DOMAIN = "evn_power_insights"

CONF_DEVICE_NAME = "EVN Power Insights"
CONF_DEVICE_MODEL = "EVN Power Insights"
CONF_DEVICE_MANUFACTURER = "EVN Power Insights"
CONF_DEVICE_SW_VERSION = "0.2.0"

CONF_USERNAME = "username"
CONF_PASSWORD = "password"
CONF_CUSTOMER_ID = "customer_id"
CONF_MONTHLY_START = "monthly_start"
CONF_AREA = "area"
CONF_EVN_INFO = "evn_info"

CONF_SUCCESS = "success"
CONF_EMPTY = "empty"
CONF_ERR_CANNOT_CONNECT = "cannot_connect"
CONF_ERR_INVALID_AUTH = "invalid_auth"
CONF_ERR_UNKNOWN = "unknown"
CONF_ERR_NOT_SUPPORTED = "not_supported"
CONF_ERR_NO_MONITOR = "no_monitor"
CONF_ERR_INVALID_ID = "error_ma_kh_deny"

ID_ECON_TOTAL_NEW = "econ_total_new"
ID_ECON_TOTAL_OLD = "econ_total_old"
ID_ENERGY_TOTAL = "energy_total"
ID_DAILY_SERIES = "daily_series"

# Sensors removed in v0.2.0 (their entities are deleted from the registry on setup).
# They were credited to the poll time instead of the measurement day; the external
# statistic "<customer_id>_energy_backdate" is the correct Energy Dashboard source.
REMOVED_SENSOR_KEYS = ("energy_total_derived", "energy_delta")
ID_ECON_DAILY_NEW = "econ_daily_new"
ID_ECON_DAILY_OLD = "econ_daily_old"
ID_ECON_MONTHLY_NEW = "econ_monthly_new"
ID_ECOST_DAILY_NEW = "ecost_daily_new"
ID_ECOST_DAILY_OLD = "ecost_daily_old"
ID_ECOST_MONTHLY_NEW = "ecost_monthly_new"
ID_PAYMENT_NEEDED = "payment_needed"
ID_M_PAYMENT_NEEDED = "m_payment_needed"
ID_LOADSHEDDING = "loadshedding"
ID_FROM_DATE = "from_date"
ID_TO_DATE = "to_date"
ID_LATEST_UPDATE = "latest_update"

STATUS_N_PAYMENT_NEEDED = "Đã thanh toán"
STATUS_PAYMENT_NEEDED = "Chưa thanh toán"
STATUS_LOADSHEDDING = "Không có lịch cắt điện"

VIETNAM_ECOST_VAT = 8  # in %
VIETNAM_ECOST_STAGES = {
    # kWh : VND
    0: 1984,
    50: 2050,
    100: 2380,
    200: 2998,
    300: 3350,
    400: 3460,
}
