"""Unit tests for the D4SH camera-driven feeding guardian (pure logic)."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

COMPONENT_DIR = Path(__file__).resolve().parents[1] / "custom_components" / "petkit"

import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "d4sh_guardian", COMPONENT_DIR / "d4sh_guardian.py"
)
_guardian = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _guardian
_spec.loader.exec_module(_guardian)

GuardianConfig = _guardian.GuardianConfig
evaluate = _guardian.evaluate
extract_eating_events = _guardian.extract_eating_events
latest_eating_event = _guardian.latest_eating_event
current_eating_pet = _guardian.current_eating_pet
latest_identified_pet = _guardian.latest_identified_pet
extract_pet_detections = _guardian.extract_pet_detections
apply_detections_to_events = _guardian.apply_detections_to_events
resolve_pet_names = _guardian.resolve_pet_names


def _active(pet_id="10", pet_name="Milo", event_id="e2", started_at=2000):
    return {
        "event_id": event_id,
        "pet_id": pet_id,
        "pet_name": pet_name,
        "started_at": started_at,
        "ended_at": None,
        "is_active": True,
    }


class TestExtractEvents(unittest.TestCase):
    def test_extracts_and_sorts(self):
        record = {
            "eat": [
                {
                    "items": [
                        {
                            "eventId": "e2",
                            "petId": "11",
                            "petName": "Luna",
                            "eatStartTime": 2000,
                        },
                        {
                            "eventId": "e1",
                            "petId": "10",
                            "petName": "Milo",
                            "eatStartTime": 1000,
                            "eatEndTime": 1100,
                        },
                    ]
                }
            ]
        }
        events = extract_eating_events(record)
        self.assertEqual([e["event_id"] for e in events], ["e1", "e2"])
        self.assertFalse(events[0]["is_active"])
        self.assertTrue(events[1]["is_active"])
        self.assertEqual(latest_eating_event(events)["event_id"], "e2")

    def test_handles_garbage(self):
        self.assertEqual(extract_eating_events(None), [])
        self.assertEqual(extract_eating_events({}), [])
        self.assertEqual(extract_eating_events({"eat": [{"items": [{"petId": "1"}]}]}), [])


class TestEvaluate(unittest.TestCase):
    def test_disabled(self):
        d = evaluate(
            config=GuardianConfig(enabled=False),
            state={"pim": 1, "cameraStatus": 1},
            events=[_active()],
            now=3000,
        )
        self.assertFalse(d.should_feed)
        self.assertEqual(d.reason, "disabled")

    def test_feeds_allowed_pet(self):
        config = GuardianConfig(
            enabled=True,
            allowed_pet_names={"milo"},
            ignored_pet_names={"luna"},
            cooldown_seconds=0,
        )
        d = evaluate(
            config=config,
            state={"pim": 1, "cameraStatus": 1, "food1": 0, "food2": 0},
            events=[_active()],
            now=3000,
        )
        self.assertTrue(d.should_feed)
        self.assertEqual(d.reason, "feed")
        self.assertEqual((d.amount1, d.amount2), (1, 1))

    def test_ignored_pet_is_not_fed(self):
        config = GuardianConfig(
            enabled=True, ignored_pet_names={"luna"}, cooldown_seconds=0
        )
        d = evaluate(
            config=config,
            state={"pim": 1, "cameraStatus": 1, "food1": 0, "food2": 0},
            events=[_active(pet_id="11", pet_name="Luna")],
            now=3000,
        )
        self.assertFalse(d.should_feed)
        self.assertEqual(d.reason, "pet_ignored")

    def test_ignored_pet_id_wins_over_name(self):
        config = GuardianConfig(
            enabled=True, ignored_pet_ids={"11"}, cooldown_seconds=0
        )
        d = evaluate(
            config=config,
            state={"pim": 1, "cameraStatus": 1},
            events=[_active(pet_id="11", pet_name="Milo")],
            now=3000,
        )
        self.assertEqual(d.reason, "pet_ignored")

    def test_pet_not_allowed_when_list_present(self):
        config = GuardianConfig(
            enabled=True, allowed_pet_ids={"10"}, cooldown_seconds=0
        )
        d = evaluate(
            config=config,
            state={"pim": 1, "cameraStatus": 1},
            events=[_active(pet_id="11", pet_name="Luna")],
            now=3000,
        )
        self.assertFalse(d.should_feed)
        self.assertEqual(d.reason, "pet_not_allowed")

    def test_bowl_not_empty_blocks_only_with_real_bowl_signal(self):
        config = GuardianConfig(enabled=True, cooldown_seconds=0)
        # food1/food2 are hopper levels, not bowl contents: they must not block.
        d = evaluate(
            config=config,
            state={"pim": 1, "cameraStatus": 1, "food1": 2, "food2": 0},
            events=[_active()],
            now=3000,
        )
        self.assertTrue(d.should_feed)
        # A real bowl signal does block.
        d = evaluate(
            config=config,
            state={"pim": 1, "cameraStatus": 1},
            events=[_active()],
            now=3000,
            bowl_empty=False,
        )
        self.assertFalse(d.should_feed)
        self.assertEqual(d.reason, "bowl_not_empty")

    def test_offline_and_camera_off_block(self):
        config = GuardianConfig(enabled=True, cooldown_seconds=0)
        self.assertEqual(
            evaluate(
                config=config,
                state={"pim": 0, "cameraStatus": 1},
                events=[_active()],
                now=3000,
            ).reason,
            "offline",
        )
        self.assertEqual(
            evaluate(
                config=config,
                state={"pim": 1, "cameraStatus": 0},
                events=[_active()],
                now=3000,
            ).reason,
            "camera_off",
        )

    def test_requirements_can_be_disabled(self):
        config = GuardianConfig(
            enabled=True,
            require_food_empty=False,
            require_camera=False,
            require_online=False,
            cooldown_seconds=0,
        )
        d = evaluate(
            config=config,
            state={"pim": 0, "cameraStatus": 0, "food1": 2},
            events=[_active()],
            now=3000,
        )
        self.assertTrue(d.should_feed)

    def test_dedupe_and_cooldown(self):
        config = GuardianConfig(enabled=True, cooldown_seconds=600)
        d = evaluate(
            config=config,
            state={"pim": 1, "cameraStatus": 1},
            events=[_active()],
            now=3000,
            last_fed_event_id="e2",
        )
        self.assertEqual(d.reason, "already_fed_for_event")
        d = evaluate(
            config=config,
            state={"pim": 1, "cameraStatus": 1},
            events=[_active()],
            now=3000,
            last_fed_at=2900,
        )
        self.assertEqual(d.reason, "cooldown")
        d = evaluate(
            config=config,
            state={"pim": 1, "cameraStatus": 1},
            events=[_active()],
            now=3000,
            last_fed_at=2000,
        )
        self.assertTrue(d.should_feed)

    def test_unidentified_and_inactive(self):
        config = GuardianConfig(enabled=True, cooldown_seconds=0)
        d = evaluate(
            config=config,
            state={"pim": 1, "cameraStatus": 1},
            events=[_active(pet_id=None, pet_name=None)],
            now=3000,
        )
        self.assertEqual(d.reason, "pet_unidentified")
        inactive = _active()
        inactive["is_active"] = False
        inactive["ended_at"] = 2100
        d = evaluate(
            config=config,
            state={"pim": 1, "cameraStatus": 1},
            events=[inactive],
            now=3000,
        )
        self.assertEqual(d.reason, "eating_not_active")

    def test_current_and_last_identified_pet(self):
        active = _active()
        ended = _active(pet_id="11", pet_name="Luna", event_id="e1", started_at=1000)
        ended["ended_at"] = 1100
        ended["is_active"] = False
        events = [ended, active]
        self.assertEqual(current_eating_pet(events)["pet_name"], "Milo")
        self.assertEqual(latest_identified_pet([ended])["pet_name"], "Luna")
        self.assertIsNone(current_eating_pet([ended]))
        self.assertIsNone(current_eating_pet([]))
        anonymous = _active(pet_id=None, pet_name=None)
        self.assertIsNone(current_eating_pet([anonymous]))

    def test_eat_end_time_zero_marks_event_active(self):
        # PetKit sends eatEndTime == 0 while the meal is still in progress.
        record = {
            "eat": [
                {
                    "items": [
                        {
                            "eventId": "e1",
                            "petId": "10",
                            "petName": "Milo",
                            "eatStartTime": 1000,
                            "eatEndTime": 0,
                        }
                    ]
                }
            ]
        }
        events = extract_eating_events(record)
        self.assertEqual(len(events), 1)
        self.assertTrue(events[0]["is_active"])
        self.assertIsNone(events[0]["ended_at"])
        self.assertEqual(current_eating_pet(events)["pet_name"], "Milo")

    def test_pet_detect_fills_active_event_identity(self):
        record = {
            "eat": [
                {
                    "items": [
                        {
                            "eventId": "e2",
                            "eatStartTime": 2000,
                            "eatEndTime": 0,
                        },
                        {
                            "eventId": "e1",
                            "eatStartTime": 1000,
                            "eatEndTime": 1100,
                            "petId": "10",
                            "petName": "Milo",
                        },
                    ]
                }
            ],
            "pet": [
                {
                    "items": [
                        {
                            "timestamp": 1900,
                            "content": {"petId": "11"},
                        },
                        {
                            "timestamp": 2050,
                            "content": {},
                        },
                    ]
                }
            ],
        }
        detections = extract_pet_detections(record)
        self.assertEqual([d["pet_id"] for d in detections], ["11"])
        events = apply_detections_to_events(
            extract_eating_events(record), detections
        )
        # Ended event keeps its own identity; active event gains the detection's.
        self.assertEqual(events[0]["pet_id"], "10")
        self.assertEqual(current_eating_pet(events, detections)["pet_id"], "11")
        # A detection far outside the window is ignored (raw events, no
        # identity attached to the active one).
        raw = extract_eating_events(record)
        far = [{"timestamp": 9000, "pet_id": "99"}]
        self.assertIsNone(current_eating_pet(raw, far))

    def test_resolve_pet_names_from_account_pets(self):
        import types as _types

        pets = {
            10: _types.SimpleNamespace(id=10, data={"name": "Milo"}),
            11: _types.SimpleNamespace(id=11, data={"name": "Luna"}),
        }
        events = [
            {"event_id": "e1", "pet_id": "10", "pet_name": None},
            {"event_id": "e2", "pet_id": "11", "pet_name": "Given Name"},
            {"event_id": "e3", "pet_id": "99", "pet_name": None},
        ]
        resolved = resolve_pet_names(events, pets)
        self.assertEqual(resolved[0]["pet_name"], "Milo")
        # Existing names are kept; unknown ids stay without a name.
        self.assertEqual(resolved[1]["pet_name"], "Given Name")
        self.assertIsNone(resolved[2]["pet_name"])
        # Input is not mutated.
        self.assertIsNone(events[0]["pet_name"])

    def test_portion_clamping(self):
        config = GuardianConfig(
            enabled=True, amount1=99, amount2=-5, cooldown_seconds=0
        )
        d = evaluate(
            config=config,
            state={"pim": 1, "cameraStatus": 1},
            events=[_active()],
            now=3000,
        )
        self.assertEqual((d.amount1, d.amount2), (10, 0))


if __name__ == "__main__":
    unittest.main()
