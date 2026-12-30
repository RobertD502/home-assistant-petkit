"""Pet-identification driven feeding logic for the YumShare Dual-Hopper.

The D4SH camera classifies what it sees, and PetKit exposes those
identifications through the daily ``getDeviceRecord`` endpoint.  This module
turns that raw payload into "who is eating right now" and decides whether an
automatic dispense is allowed.

All functions here are pure (no Home Assistant imports) so they can be unit
tested without a running instance.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

# Default portions used by an automatic feeding decision (1-10 per hopper).
DEFAULT_PORTIONS = 1
MAX_PORTIONS = 10


def _to_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _to_epoch(value: Any) -> float | None:
    """Convert a PetKit timestamp (epoch seconds/ms or ISO string) to epoch s."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        numeric = float(value)
        if numeric <= 0:
            return None
        return numeric / 1000 if numeric > 10_000_000_000 else numeric
    text = str(value).strip()
    if not text:
        return None
    try:
        numeric = float(text)
    except ValueError:
        pass
    else:
        if numeric <= 0:
            return None
        return numeric / 1000 if numeric > 10_000_000_000 else numeric
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def extract_eating_events(record: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Return every eating event from a ``getDeviceRecord`` response.

    Each event is ``{event_id, pet_id, pet_name, started_at, ended_at,
    is_active}`` sorted oldest first. Timestamps are epoch seconds.
    """
    if not isinstance(record, Mapping):
        return []
    events: list[dict[str, Any]] = []
    for group in record.get("eat") or []:
        if not isinstance(group, Mapping):
            continue
        for raw in group.get("items") or []:
            if not isinstance(raw, Mapping):
                continue
            event_id = raw.get("eventId")
            if not event_id:
                continue
            started = _to_epoch(raw.get("eatStartTime"))
            if started is None:
                started = _to_epoch(raw.get("timestamp"))
            ended = _to_epoch(raw.get("eatEndTime"))
            events.append(
                {
                    "event_id": str(event_id),
                    "pet_id": str(raw["petId"]) if raw.get("petId") is not None else None,
                    "pet_name": raw.get("petName") or None,
                    "started_at": started,
                    "ended_at": ended,
                    "is_active": ended is None,
                }
            )
    events.sort(key=lambda item: (item.get("started_at") or 0, item["event_id"]))
    return events


def extract_pet_detections(
    record: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """Return camera pet detections from a ``getDeviceRecord`` response.

    These are written in real time (unlike ``eat`` events, which only gain
    their pet identity once eating ends) and carry the identified ``petId``
    in ``content.petId``. Each item is ``{timestamp, pet_id}`` sorted oldest
    first; anonymous detections (no pet id) are skipped.
    """
    if not isinstance(record, Mapping):
        return []
    detections: list[dict[str, Any]] = []
    for group in record.get("pet") or []:
        if not isinstance(group, Mapping):
            continue
        for raw in group.get("items") or []:
            if not isinstance(raw, Mapping):
                continue
            content = raw.get("content")
            if not isinstance(content, Mapping):
                continue
            pet_id = content.get("petId")
            if pet_id is None or str(pet_id).strip() == "":
                continue
            timestamp = _to_epoch(raw.get("timestamp"))
            if timestamp is None:
                timestamp = _to_epoch(content.get("startTime"))
            if timestamp is None:
                timestamp = _to_epoch(content.get("mark"))
            if timestamp is None:
                continue
            detections.append(
                {
                    "timestamp": timestamp,
                    "pet_id": str(pet_id),
                }
            )
    detections.sort(key=lambda item: item["timestamp"])
    return detections


def latest_eating_event(events: Iterable[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """Return the most recent eating event, if any."""

    latest = None
    for event in events:
        if latest is None or (event.get("started_at") or 0) >= (
            latest.get("started_at") or 0
        ):
            latest = event
    return latest


def _detection_for_event(
    event: Mapping[str, Any],
    detections: Iterable[Mapping[str, Any]] | None,
    window: float = 120.0,
) -> dict[str, Any] | None:
    """Pick the pet_detect nearest to an eating event's start.

    The eat event is created with no pet identity; the camera writes a
    pet_detect just before/around it. Only detections within ``window``
    seconds of the event start (or the latest one before the event ends) are
    considered, so a stale detection from another meal never leaks in.
    """
    if not detections:
        return None
    started = event.get("started_at")
    if started is None:
        return None
    ended = event.get("ended_at")
    # For an active event cap the look-ahead at ``window`` seconds rather
    # than accepting any future detection.
    upper = (ended if ended is not None else started) + window
    best = None
    best_delta = None
    for det in detections:
        ts = det.get("timestamp")
        if ts is None:
            continue
        if ts < started - window or ts > upper:
            continue
        delta = abs(ts - started)
        if best is None or delta < best_delta:
            best = det
            best_delta = delta
    return best


def apply_detections_to_events(
    events: Iterable[Mapping[str, Any]],
    detections: Iterable[Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Fill in missing pet identity on events from pet detections.

    Returns new dicts (the input list is not mutated). Events that already
    carry a ``pet_id`` or ``pet_name`` are left untouched.
    """
    detections = list(detections or [])
    enriched: list[dict[str, Any]] = []
    for event in events:
        item = dict(event)
        if not item.get("pet_id") and not item.get("pet_name"):
            det = _detection_for_event(item, detections)
            if det is not None:
                item["pet_id"] = det.get("pet_id")
                item["pet_id_source"] = "detection"
        enriched.append(item)
    return enriched


def resolve_pet_names(
    events: Iterable[Mapping[str, Any]],
    pets: Mapping[Any, Any] | None,
) -> list[dict[str, Any]]:
    """Fill missing ``pet_name`` from the account's pet list.

    Detection-derived identities only carry a ``pet_id``; ``pets`` is the
    coordinator's pet map (``{id: Pet}`` where ``Pet.data['name']`` is the
    pet's name). Returns new dicts; existing names are kept.
    """
    if not pets:
        return [dict(event) for event in events]
    names: dict[str, str] = {}
    for pet_id, pet in pets.items():
        data = getattr(pet, "data", None) or {}
        name = data.get("name") if isinstance(data, Mapping) else None
        if name:
            names[str(pet_id)] = str(name)
    resolved: list[dict[str, Any]] = []
    for event in events:
        item = dict(event)
        if not item.get("pet_name") and item.get("pet_id") is not None:
            name = names.get(str(item["pet_id"]))
            if name:
                item["pet_name"] = name
        resolved.append(item)
    return resolved


def current_eating_pet(
    events: Iterable[Mapping[str, Any]],
    detections: Iterable[Mapping[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Return the pet identified in the active eating event, if any.

    The active ``eat`` item usually has no ``petId``/``petName`` yet (PetKit
    attaches identity when the meal ends). When ``detections`` (from
    :func:`extract_pet_detections`) are supplied, the pet_detect nearest the
    active event's start is used as its identity.
    """

    event = latest_eating_event(events)
    if event is None or not event.get("is_active"):
        return None
    pet_id = event.get("pet_id")
    pet_name = event.get("pet_name")
    event_id = event.get("event_id")
    if not pet_id and not pet_name and detections:
        det = _detection_for_event(event, detections)
        if det is not None:
            pet_id = det.get("pet_id")
            event_id = event_id or f"detect:{det.get('timestamp')}"
    if not pet_id and not pet_name:
        return None
    return {
        "pet_id": pet_id,
        "pet_name": pet_name,
        "event_id": event_id,
        "started_at": event.get("started_at"),
    }


def latest_identified_pet(
    events: Iterable[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """Return the most recent event that carries a pet identity (even ended)."""

    latest = None
    for event in events:
        if not (event.get("pet_id") or event.get("pet_name")):
            continue
        if latest is None or (event.get("started_at") or 0) >= (
            latest.get("started_at") or 0
        ):
            latest = event
    if latest is None:
        return None
    return {
        "pet_id": latest.get("pet_id"),
        "pet_name": latest.get("pet_name"),
        "event_id": latest.get("event_id"),
        "started_at": latest.get("started_at"),
        "ended_at": latest.get("ended_at"),
    }


@dataclass
class GuardianConfig:
    """User-controlled policy for automatic feeding."""

    allowed_pet_ids: set[str] = field(default_factory=set)
    ignored_pet_ids: set[str] = field(default_factory=set)
    allowed_pet_names: set[str] = field(default_factory=set)
    ignored_pet_names: set[str] = field(default_factory=set)
    enabled: bool = False
    amount1: int = DEFAULT_PORTIONS
    amount2: int = DEFAULT_PORTIONS
    require_food_empty: bool = True
    cooldown_seconds: int = 600
    require_camera: bool = True
    require_online: bool = True


@dataclass
class Decision:
    """Outcome of evaluating the guard rails."""

    should_feed: bool
    reason: str
    pet_id: str | None = None
    pet_name: str | None = None
    event_id: str | None = None
    amount1: int = 0
    amount2: int = 0


def _matches(
    pet_id: str | None,
    pet_name: str | None,
    ids: set[str],
    names: set[str],
) -> bool:
    if pet_id and str(pet_id) in ids:
        return True
    if pet_name and pet_name.lower() in {n.lower() for n in names}:
        return True
    return False


def evaluate(
    *,
    config: GuardianConfig,
    state: Mapping[str, Any],
    events: Iterable[Mapping[str, Any]],
    now: float | None = None,
    last_fed_event_id: str | None = None,
    last_fed_at: float | None = None,
    bowl_empty: bool | None = None,
) -> Decision:
    """Decide whether to dispense food now.

    ``reason`` is a stable machine string suitable for a sensor attribute.
    ``last_fed_event_id`` dedupes an event already acted upon; ``last_fed_at``
    enforces the cooldown between dispenses.

    ``bowl_empty`` is supplied by the caller from a real bowl signal. The
    D4SH ``food1``/``food2`` fields are *hopper* (bin) levels, not bowl
    contents, so they must not be used here. ``None`` means the bowl state is
    unknown and the check is skipped.
    """

    now = now if now is not None else datetime.now(timezone.utc).timestamp()

    if not config.enabled:
        return Decision(False, "disabled")

    # Hardware / safety gates first.
    if config.require_online and _to_int(state.get("pim")) == 0:
        return Decision(False, "offline")
    if config.require_camera and _to_int(state.get("cameraStatus")) == 0:
        return Decision(False, "camera_off")

    # Need an identified, active eater. ``events`` may already have their
    # identity filled in from pet detections by the caller; see
    # ``apply_detections_to_events``.
    event = latest_eating_event(events)
    if event is None:
        return Decision(False, "no_eating_event")
    if not event.get("is_active"):
        return Decision(
            False,
            "eating_not_active",
            event.get("pet_id"),
            event.get("pet_name"),
            event.get("event_id"),
        )

    pet_id = event.get("pet_id")
    pet_name = event.get("pet_name")
    if not pet_id and not pet_name:
        return Decision(False, "pet_unidentified")

    if _matches(pet_id, pet_name, config.ignored_pet_ids, config.ignored_pet_names):
        return Decision(False, "pet_ignored", pet_id, pet_name, event.get("event_id"))

    if config.allowed_pet_ids or config.allowed_pet_names:
        if not _matches(
            pet_id, pet_name, config.allowed_pet_ids, config.allowed_pet_names
        ):
            return Decision(False, "pet_not_allowed", pet_id, pet_name, event.get("event_id"))

    # Bowl already has food -> don't over-feed.
    if config.require_food_empty and bowl_empty is False:
        return Decision(
            False, "bowl_not_empty", pet_id, pet_name, event.get("event_id")
        )

    if last_fed_event_id and last_fed_event_id == event.get("event_id"):
        return Decision(
            False, "already_fed_for_event", pet_id, pet_name, event.get("event_id")
        )

    if last_fed_at is not None and now - last_fed_at < config.cooldown_seconds:
        return Decision(False, "cooldown", pet_id, pet_name, event.get("event_id"))

    return Decision(
        True,
        "feed",
        pet_id,
        pet_name,
        event.get("event_id"),
        amount1=max(0, min(MAX_PORTIONS, int(config.amount1))),
        amount2=max(0, min(MAX_PORTIONS, int(config.amount2))),
    )
