"""Midea Cloud Control integration.

Controls Midea-protocol appliances via the vendor cloud's transparent-send
endpoint, for devices that cannot be controlled locally because Midea retired
the token service that local control depends on.
"""

from __future__ import annotations

import asyncio
import logging
from weakref import WeakValueDictionary

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .client import CloudError, MideaCloudClient
from .const import (
    CONF_APPLIANCE_ID,
    CONF_APPLIANCE_NAME,
    CONF_CLOUD,
    DOMAIN,
    PLATFORMS,
)
from .coordinator import MideaCloudCoordinator

_LOGGER = logging.getLogger(__name__)


class SharedClient:
    """Share an authenticated cloud client across appliances.

    Serialize cloud queries and control commands to prevent
    overlapping requests on the same authenticated session.
    """

    def __init__(self, client: MideaCloudClient) -> None:
        """Initialize the shared client."""
        self.client = client
        self.lock = asyncio.Lock()

    async def query(self, *args, **kwargs):
        """Query an appliance using the shared session."""
        async with self.lock:
            return await self.client.query(*args, **kwargs)

    async def set_state(self, *args, **kwargs):
        """Update an appliance using the shared session."""
        async with self.lock:
            return await self.client.set_state(*args, **kwargs)


async def shared_client(
    hass: HomeAssistant, entry: ConfigEntry
) -> SharedClient:
    """Return one authenticated client per cloud provider and account.

    Multiple independent logins for the same account can invalidate
    previously authenticated sessions, causing other appliances to
    become unavailable.

    Weak references allow unused clients to be released when their
    associated appliance coordinators are no longer referenced.
    """
    pool = hass.data.setdefault(
        DOMAIN + "_pool", WeakValueDictionary()
    )
    lock = hass.data.setdefault(
        DOMAIN + "_login", asyncio.Lock()
    )

    data = entry.data
    key = (data[CONF_CLOUD], data[CONF_USERNAME])

    async with lock:
        shared = pool.get(key)

        if shared is None:
            raw = MideaCloudClient(
                data[CONF_USERNAME],
                data[CONF_PASSWORD],
                data[CONF_CLOUD],
                session=async_get_clientsession(hass),
            )
            await raw.connect()

            shared = SharedClient(raw)
            pool[key] = shared

            _LOGGER.debug("Created shared Midea cloud session")
        else:
            _LOGGER.debug("Reusing shared Midea cloud session")

        return shared


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry
) -> bool:
    """Set up a config entry."""
    try:
        client = await shared_client(hass, entry)
    except CloudError as err:
        raise ConfigEntryNotReady(
            f"Could not log in to {entry.data[CONF_CLOUD]}: {err}"
        ) from err

    coordinator = MideaCloudCoordinator(
        hass,
        client,
        int(entry.data[CONF_APPLIANCE_ID]),
        entry.data[CONF_APPLIANCE_NAME],
    )

    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator

    await hass.config_entries.async_forward_entry_setups(
        entry, PLATFORMS
    )

    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: ConfigEntry
) -> bool:
    """Unload a config entry without disrupting other appliances."""
    if unloaded := await hass.config_entries.async_unload_platforms(
        entry, PLATFORMS
    ):
        hass.data[DOMAIN].pop(entry.entry_id, None)

    return unloaded
