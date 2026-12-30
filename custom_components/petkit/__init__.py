"""PetKit Component."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr

from .const import (
    DOMAIN,
    LOGGER,
    PETKIT_COORDINATOR,
    PLATFORMS,
    POLLING_INTERVAL,
    REGION,
    SERVICE_D4SH_EVALUATE,
    SERVICE_D4SH_FEED_FOR_PET,
    TIMEZONE,
    UPDATE_LISTENER,
    USE_BLE_RELAY,
)
from .coordinator import PetKitDataUpdateCoordinator


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up PetKit from a config entry."""

    coordinator = PetKitDataUpdateCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
        PETKIT_COORDINATOR: coordinator
    }

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    _async_register_services(hass)

    update_listener = entry.add_update_listener(async_update_options)
    hass.data[DOMAIN][entry.entry_id][UPDATE_LISTENER] = update_listener

    return True


def _async_register_services(hass: HomeAssistant) -> None:
    """Register the guardian services once."""

    if hass.services.has_service(DOMAIN, SERVICE_D4SH_EVALUATE):
        return

    async def _async_evaluate(call):
        coordinator = _resolve_coordinator(hass, call)
        feeder_id = call.data.get("feeder_id")
        try:
            feeder_id = int(feeder_id) if feeder_id is not None else None
        except (TypeError, ValueError):
            feeder_id = None
        await coordinator.async_evaluate_guardian(feeder_id)

    async def _async_feed_for_pet(call):
        coordinator = _resolve_coordinator(hass, call)
        await coordinator.async_feed_for_pet(
            call.data["feeder_id"],
            call.data.get("amount1"),
            call.data.get("amount2"),
        )

    hass.services.async_register(DOMAIN, SERVICE_D4SH_EVALUATE, _async_evaluate)
    hass.services.async_register(
        DOMAIN, SERVICE_D4SH_FEED_FOR_PET, _async_feed_for_pet
    )


def _resolve_coordinator(hass: HomeAssistant, call):
    """Find the coordinator for the requested device/entry."""

    requested = call.data.get("feeder_id")
    try:
        requested_int = int(requested) if requested is not None else None
    except (TypeError, ValueError):
        requested_int = None
    for entry_data in hass.data.get(DOMAIN, {}).values():
        coordinator = entry_data.get(PETKIT_COORDINATOR)
        if coordinator is None:
            continue
        if requested is None:
            return coordinator
        feeders = coordinator.data.feeders or {}
        if requested_int is not None and requested_int in feeders:
            return coordinator
        if requested in feeders:
            return coordinator
    raise HomeAssistantError("No PetKit coordinator with the requested feeder.")


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload PetKit config entry."""

    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        del hass.data[DOMAIN][entry.entry_id]
        if not hass.data[DOMAIN]:
            del hass.data[DOMAIN]
    return unload_ok

async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate old entry."""

    if entry.version in [1, 2, 3]:
        email = entry.data[CONF_EMAIL]
        password = entry.data[CONF_PASSWORD]
        if POLLING_INTERVAL in entry.options:
            polling_interval = entry.options[POLLING_INTERVAL]
        else:
            polling_interval = 120

        LOGGER.debug('Migrating PetKit config entry')

        hass.config_entries.async_update_entry(
            entry,
            version=6,
            data={
                CONF_EMAIL: email,
                CONF_PASSWORD: password,
            },
            options={
                REGION: None,
                TIMEZONE: "Set Automatically",
                POLLING_INTERVAL: polling_interval,
                USE_BLE_RELAY: True,
            },
        )
        LOGGER.error("PetKit API has changed. Please reauthenticate and select your country.")

    if entry.version in [4, 5]:
        email = entry.data[CONF_EMAIL]
        password = entry.data[CONF_PASSWORD]
        region = entry.options[REGION]
        if TIMEZONE in entry.options:
            timezone = entry.options[TIMEZONE]
        else:
            timezone = "Set Automatically"
        polling_interval = entry.options[POLLING_INTERVAL]

        LOGGER.debug('Migrating PetKit config entry')

        hass.config_entries.async_update_entry(
            entry,
            version=6,
            data={
                CONF_EMAIL: email,
                CONF_PASSWORD: password,
            },
            options={
                REGION: region,
                TIMEZONE: timezone,
                POLLING_INTERVAL: polling_interval,
                USE_BLE_RELAY: True,
            },
        )

    return True

async def async_update_options(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """ Update options. """

    await hass.config_entries.async_reload(entry.entry_id)

async def async_remove_config_entry_device(
    hass: HomeAssistant, config_entry: ConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Remove a config entry from a device."""
    return True

