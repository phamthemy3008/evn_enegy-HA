from __future__ import annotations

import copy

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from . import evn_power_insights
from .const import CONF_AREA, DOMAIN
from .sensor import EVNDevice

PLATFORMS = ["sensor"]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Establish connection with EVN Cloud."""
    # Versions < 0.2.0 persisted session tokens inside the area dict
    area = entry.data.get(CONF_AREA) or {}
    if (cleaned := evn_power_insights.clean_area(area)) != area:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_AREA: cleaned}
        )

    # Deep copy: login methods write tokens into the area dict, which must not
    # mutate the persisted entry.data in memory.
    entry_config = copy.deepcopy(dict(entry.data))

    evn_api = evn_power_insights.EVNAPI(hass, True)
    evn_device = EVNDevice(entry.entry_id, entry_config, evn_api)

    # The first refresh must run here (not in the sensor platform): a
    # ConfigEntryNotReady raised from a forwarded platform is not retried by HA.
    await evn_device.async_create_coordinator(hass)

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = evn_device
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)

    return unload_ok


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload config entry."""
    await async_unload_entry(hass, entry)
    await async_setup_entry(hass, entry)
