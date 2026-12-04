# EVN Power Insights for Home Assistant

English | [Tiếng Việt](README.md)

This integration fetches EVN electricity consumption data per region and exposes it in Home Assistant via sensors. It supports UI setup and automatically detects the EVN company based on the customer ID.

## Features
- Track multiple customer IDs on one HA instance.
- Automatic EVN branch detection.
- Energy statistics attributed to the **actual consumption day** for the Energy Dashboard (EVNHCMC back-fills missing days within the last 30 days).
- Asks you to re-authenticate when EVN rejects the stored password.
- Supports 5 EVN companies: EVNHANOI, EVNHCMC, EVNNPC, EVNCPC, EVNSPC.

## Requirements
- Home Assistant 2025.11.0 or newer.
- Smart meter with daily remote readings.
- Valid EVN account (username/password).

## Installation
### HACS (recommended)
1. HACS → Integrations → Explore & download repositories.
2. Search `EVN Power Insights` → Download.
3. Restart Home Assistant.

### Manual
1. Copy `custom_components/evn_power_insights` into your HA `custom_components` directory.
2. Restart Home Assistant.

## Setup
1. Settings → Devices & Services → Add Integration → `EVN Power Insights`.
2. Enter `Customer ID` (11–13 chars, usually starts with `P`).
3. Confirm detected EVN branch.
4. Enter `Username`, `Password`, and `Billing start date` (only required for some regions; e.g. EVNCPC does not need it).

## Sensors and Energy Dashboard
- Sensor `sensor.<customer_id>_energy_total` (**Tổng điện năng**): latest meter reading, for display.
- Statistic `evn_power_insights:<customer_id>_energy_backdate` (**EVN Power Insights: <customer ID> EVN Energy (theo thoi diem do)**): energy attributed to the consumption day. **Use this one in the Energy Dashboard.**

Add to Energy Dashboard:
1. Settings → Dashboards → Energy → Electricity grid → Add consumption.
2. Choose the statistic **EVN Power Insights: <customer ID> EVN Energy (theo thoi diem do)**.

> Do not pick the `Tổng điện năng` sensor: HA would credit the energy to the hour the integration polled, not to the day it was consumed.

The sensors `energy_total_derived` and `energy_delta` were removed in v0.2.0 for the same reason. If your Energy Dashboard used one of them, switch to the statistic above.

## Limitations
- Data is checked every 2 hours (EVN usually publishes readings once a day), not real-time.
- EVN reads the meter at 00:00, so today's consumption appears tomorrow.
- Per-day statistics with back-fill currently apply to EVNHCMC only; other regions keep the previous method.

## Support
Please open an issue on the GitHub repository.

## References
- https://github.com/trvqhuy/nestup_evn/tree/main
