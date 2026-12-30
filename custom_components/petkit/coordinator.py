"""DataUpdateCoordinator for the PetKit integration."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import asyncio
import json

from petkitaio.exceptions import AuthError, PetKitError, RegionError, ServerError
from petkitaio.model import PetKitData

from .d4sh_guardian import (
    Decision,
    GuardianConfig,
    apply_detections_to_events,
    current_eating_pet,
    evaluate,
    extract_eating_events,
    extract_pet_detections,
    latest_identified_pet,
    resolve_pet_names,
)
from .petkit_client import D4SH_TYPE, ExtendedPetKitClient


from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    DOMAIN,
    GUARDIAN_ALLOWED_PET_IDS,
    GUARDIAN_ALLOWED_PET_NAMES,
    GUARDIAN_AMOUNT1,
    GUARDIAN_AMOUNT2,
    GUARDIAN_COOLDOWN,
    GUARDIAN_ENABLED,
    GUARDIAN_IGNORED_PET_IDS,
    GUARDIAN_IGNORED_PET_NAMES,
    GUARDIAN_REQUIRE_CAMERA,
    GUARDIAN_REQUIRE_FOOD_EMPTY,
    GUARDIAN_REQUIRE_ONLINE,
    LOGGER,
    POLLING_INTERVAL,
    REGION,
    TIMEOUT,
    TIMEZONE,
    USE_BLE_RELAY,
)


def _as_int(value, default: int) -> int:
    """Coerce a value to int, falling back to *default* on bad data."""

    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def guardian_config_from_options(options) -> GuardianConfig:
    """Build a GuardianConfig from config-entry options."""

    def _ids(key: str) -> set[str]:
        value = options.get(key) or []
        if isinstance(value, str):
            value = [part.strip() for part in value.split(",") if part.strip()]
        return {str(item).strip() for item in value if str(item).strip()}

    return GuardianConfig(
        enabled=bool(options.get(GUARDIAN_ENABLED, False)),
        allowed_pet_ids=_ids(GUARDIAN_ALLOWED_PET_IDS),
        ignored_pet_ids=_ids(GUARDIAN_IGNORED_PET_IDS),
        allowed_pet_names=_ids(GUARDIAN_ALLOWED_PET_NAMES),
        ignored_pet_names=_ids(GUARDIAN_IGNORED_PET_NAMES),
        amount1=int(options.get(GUARDIAN_AMOUNT1, 1) or 0),
        amount2=int(options.get(GUARDIAN_AMOUNT2, 1) or 0),
        require_food_empty=bool(options.get(GUARDIAN_REQUIRE_FOOD_EMPTY, True)),
        cooldown_seconds=int(options.get(GUARDIAN_COOLDOWN, 600) or 0),
        require_camera=bool(options.get(GUARDIAN_REQUIRE_CAMERA, True)),
        require_online=bool(options.get(GUARDIAN_REQUIRE_ONLINE, True)),
    )


class PetKitDataUpdateCoordinator(DataUpdateCoordinator):
    """PetKit Data Update Coordinator."""

    data: PetKitData

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the PetKit coordinator."""

        if entry.options[TIMEZONE] == "Set Automatically":
            tz = None
        else:
            tz = entry.options[TIMEZONE]
        self.fast_poll_expiration = None
        self.entry = entry
        self.guardian_state: dict[int, dict] = {}
        self._last_fed_at: dict[int, float] = {}
        self._last_fed_event: dict[int, str] = {}
        self._fast_poll_task = None
        try:
            self.client = ExtendedPetKitClient(
                entry.data[CONF_EMAIL],
                entry.data[CONF_PASSWORD],
                session=async_get_clientsession(hass),
                region=entry.options[REGION],
                timezone=tz,
                timeout=TIMEOUT,
            )
            self.client.use_ble_relay = entry.options[USE_BLE_RELAY]
            super().__init__(
                hass,
                LOGGER,
                name=DOMAIN,
                update_interval=timedelta(seconds=entry.options[POLLING_INTERVAL]),
            )
        except RegionError as error:
            raise ConfigEntryAuthFailed(error) from error

    async def _async_update_data(self) -> PetKitData:
        """Fetch data from PetKit."""

        try:
            data = await self.client.get_petkit_data()
        except (AuthError, RegionError) as error:
            raise ConfigEntryAuthFailed(error) from error
        except (ServerError, PetKitError) as error:
            raise UpdateFailed(error) from error
        try:
            nl = '\n'
            LOGGER.debug(f'Found the following PetKit devices/pets: {nl}{json.dumps(data, default=vars, indent=4)}')
        except TypeError:
            LOGGER.debug('Encountered TypeError while formatting returned PetKit devices for logging.')
        try:
            await self._async_refresh_guardian(data)
        except (PetKitError, ServerError) as err:
            LOGGER.debug('Guardian refresh failed: %s', err)
        self._ensure_fast_poll(data)
        return data

    def _ensure_fast_poll(self, data: PetKitData) -> None:
        """Start the fast D4SH record poller when a D4SH feeder is present."""

        has_d4sh = any(
            getattr(feeder, "type", None) == D4SH_TYPE
            for feeder in (data.feeders or {}).values()
        )
        if not has_d4sh:
            return
        if self._fast_poll_task is not None and not self._fast_poll_task.done():
            return
        self._fast_poll_task = self.hass.async_create_background_task(
            self._fast_poll_loop(),
            "petkit_d4sh_eating_poll",
        )

    async def _fast_poll_loop(self) -> None:
        """Poll the D4SH eating record more often than the coordinator interval.

        The main coordinator polls every ``polling_interval`` (120s by default)
        which is too slow to catch short eating sessions (a few seconds).
        """

        interval = 5
        while True:
            try:
                await asyncio.sleep(interval)
            except asyncio.CancelledError:
                raise
            data = self.data
            if data is None:
                continue
            now = datetime.now(timezone.utc)
            day = now.strftime("%Y%m%d")
            changed = False
            for feeder in (data.feeders or {}).values():
                if getattr(feeder, "type", None) != D4SH_TYPE:
                    continue
                settings = (feeder.data or {}).get("settings") or {}
                if _as_int(settings.get("camera"), 1) == 0 or _as_int(
                    settings.get("eatDetection"), 1
                ) == 0:
                    continue
                try:
                    record = await self.client.get_d4sh_device_record(
                        feeder.id, day
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as err:  # noqa: BLE001 - keep the loop alive
                    LOGGER.debug(
                        "D4SH fast record poll failed for %s: %s", feeder.id, err
                    )
                    continue
                detections = extract_pet_detections(record)
                events = resolve_pet_names(
                    apply_detections_to_events(
                        extract_eating_events(record), detections
                    ),
                    (data.pets or {}),
                )
                entry = self.guardian_state.setdefault(feeder.id, {})
                new_state = {
                    "events": events,
                    "detections": detections,
                    "last_event": events[-1] if events else None,
                    "eating_pet": current_eating_pet(events, detections),
                    "last_identified_pet": latest_identified_pet(events),
                }
                if any(entry.get(k) != v for k, v in new_state.items()):
                    entry.update(new_state)
                    changed = True
            if changed:
                self.async_update_listeners()

    async def async_shutdown(self) -> None:
        """Cancel the fast poller when the coordinator shuts down."""

        if self._fast_poll_task is not None:
            self._fast_poll_task.cancel()
            self._fast_poll_task = None
        await super().async_shutdown()

    async def _async_refresh_guardian(self, data: PetKitData) -> None:
        """Refresh D4SH camera-driven guardian state for every D4SH feeder."""

        d4sh_feeders = [
            feeder
            for feeder in (data.feeders or {}).values()
            if getattr(feeder, "type", None) == D4SH_TYPE
        ]
        if not d4sh_feeders:
            return

        # The eating record is fetched whenever the D4SH camera is available:
        # the resulting pet identity is exposed for automations even when the
        # guardian's own auto-feeding is disabled.
        config = guardian_config_from_options(self.entry.options)
        now = datetime.now(timezone.utc)
        day = now.strftime("%Y%m%d")
        for feeder in d4sh_feeders:
            state = dict((feeder.data or {}).get("state") or {})
            settings = dict((feeder.data or {}).get("settings") or {})
            # The guardian requires the camera and pet detection to classify
            # who is at the bowl; refuse to feed if they were turned off.
            if config.enabled and config.require_camera:
                if _as_int(settings.get("camera"), 1) == 0:
                    state["cameraStatus"] = 0
                if _as_int(settings.get("petDetection"), 1) == 0:
                    state["cameraStatus"] = 0
            record: dict | None = None
            if _as_int(settings.get("camera"), 1) != 0 and _as_int(
                settings.get("eatDetection"), 1
            ) != 0:
                try:
                    record = await self.client.get_d4sh_device_record(
                        feeder.id, day
                    )
                except (PetKitError, ServerError) as err:
                    LOGGER.debug(
                        "Guardian record fetch failed for %s: %s", feeder.id, err
                    )
            detections = extract_pet_detections(record)
            events = resolve_pet_names(
                apply_detections_to_events(
                    extract_eating_events(record), detections
                ),
                (data.pets or {}),
            )
            decision = evaluate(
                config=config,
                state=state,
                events=events,
                now=now.timestamp(),
                last_fed_event_id=self._last_fed_event.get(feeder.id),
                last_fed_at=self._last_fed_at.get(feeder.id),
            )
            entry = self.guardian_state.setdefault(feeder.id, {})
            entry.update(
                {
                    "decision": decision,
                    "events": events,
                    "detections": detections,
                    "last_event": events[-1] if events else None,
                    "eating_pet": current_eating_pet(events, detections),
                    "last_identified_pet": latest_identified_pet(events),
                }
            )
            if decision.should_feed and config.enabled:
                await self._async_guardian_feed(feeder, decision, now.timestamp())

    async def _async_guardian_feed(self, feeder, decision, now: float) -> None:
        """Dispense food for a guardian-approved event, with dedupe."""

        if not decision.should_feed or decision.reason != "feed":
            return
        if (decision.amount1 or 0) <= 0 and (decision.amount2 or 0) <= 0:
            self.guardian_state[feeder.id]["decision"] = Decision(
                False,
                "no_portions",
                decision.pet_id,
                decision.pet_name,
                decision.event_id,
            )
            return
        # Guard against the same event being dispensed twice by a concurrent
        # refresh or service call while the previous request was in flight.
        last_event = self._last_fed_event.get(feeder.id)
        if decision.event_id and last_event == decision.event_id:
            return
        try:
            await self.client.dual_hopper_manual_feeding(
                feeder, decision.amount1, decision.amount2
            )
        except (PetKitError, ServerError) as err:
            LOGGER.warning(
                "Guardian feed failed for %s (%s): %s",
                feeder.id,
                decision.event_id,
                err,
            )
            return
        self._last_fed_event[feeder.id] = decision.event_id or ""
        self._last_fed_at[feeder.id] = now
        LOGGER.info(
            "Guardian fed %s on %s for event %s (%s portions/%s portions)",
            decision.pet_name or decision.pet_id,
            feeder.id,
            decision.event_id,
            decision.amount1,
            decision.amount2,
        )

    async def async_evaluate_guardian(self, feeder_id: int | None = None) -> None:
        """Re-fetch PetKit data and re-run the guardian evaluation."""

        await self.async_refresh()
        if feeder_id is not None:
            LOGGER.debug("Guardian evaluation refreshed for %s", feeder_id)

    async def async_feed_for_pet(
        self,
        feeder_id: int,
        amount1: int | None = None,
        amount2: int | None = None,
    ) -> bool:
        """Dispense food for a feeder, honouring the guardian safety checks.

        Used by the ``d4sh_feed_for_pet`` service. Returns ``True`` when the
        dispense request was accepted.
        """

        feeder = (self.data.feeders or {}).get(feeder_id)
        if feeder is None:
            try:
                feeder = (self.data.feeders or {}).get(int(feeder_id))
            except (TypeError, ValueError):
                feeder = None
        if feeder is None or getattr(feeder, "type", None) != D4SH_TYPE:
            raise HomeAssistantError(f"No D4SH feeder with id {feeder_id}.")
        feeder_id = feeder.id
        entry = self.guardian_state.setdefault(feeder_id, {})
        decision = entry.get("decision")
        state = dict((feeder.data or {}).get("state") or {})
        if (state.get("pim") is not None and int(state.get("pim")) == 0):
            raise HomeAssistantError(
                f"Feeder {feeder_id} is offline; refusing to dispense."
            )
        config = guardian_config_from_options(self.entry.options)
        a1 = config.amount1 if amount1 is None else int(amount1)
        a2 = config.amount2 if amount2 is None else int(amount2)
        if a1 <= 0 and a2 <= 0:
            raise HomeAssistantError("At least one hopper amount must be > 0.")
        if decision is not None and decision.reason == "pet_ignored":
            raise HomeAssistantError(
                f"Refusing to dispense: {decision.pet_name or decision.pet_id} "
                "is on the ignored-pet list."
            )
        if decision is not None and not decision.should_feed:
            LOGGER.info(
                "Manual feed_for_pet called while guardian says %s", decision.reason
            )
        await self.client.dual_hopper_manual_feeding(feeder, a1, a2)
        now = datetime.now(timezone.utc).timestamp()
        self._last_fed_at[feeder_id] = now
        if decision is not None and decision.event_id:
            self._last_fed_event[feeder_id] = decision.event_id
        await self.async_request_refresh()
        return True
