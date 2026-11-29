import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from com_test_controller.controller import (
    ControlRunner,
    validate_scenario,
)


def make_config():
    return SimpleNamespace(
        base_dir=Path("."),
        default_send_timeout_ms=30000,
        senders={},
        receivers={
            "receiver_a": {"transport": "serial"},
            "receiver_b": {"transport": "serial"},
            "receiver_c": {"transport": "serial"},
        },
    )


class WaitForAllTests(unittest.TestCase):
    def test_wait_for_all_matches_data_already_queued_for_each_receiver(self):
        runner = ControlRunner(config=make_config(), sender_clients={})
        runner.received_queues["receiver_a"].put((time.time(), "ready-a"))
        runner.received_queues["receiver_b"].put((time.time(), "ready-b"))
        step = {
            "type": "wait_for_all",
            "checks": [
                {"receiver": "receiver_a", "text": "ready-a"},
                {"receiver": "receiver_b", "text": "ready-b"},
            ],
            "timeout_ms": 100,
        }

        runner.execute_scenario({"steps": [step]})

    def test_wait_for_all_times_out_if_any_receiver_does_not_match(self):
        runner = ControlRunner(config=make_config(), sender_clients={})
        runner.received_queues["receiver_a"].put((time.time(), "ready-a"))
        step = {
            "type": "wait_for_all",
            "checks": [
                {"receiver": "receiver_a", "text": "ready-a"},
                {"receiver": "receiver_b", "text": "ready-b"},
            ],
            "timeout_ms": 50,
            "on_timeout": "continue",
        }

        self.assertFalse(runner.execute_wait_for_all(step, 1000))

    def test_validation_requires_distinct_receivers(self):
        scenario = {
            "steps": [
                {
                    "type": "wait_for_all",
                    "checks": [
                        {"receiver": "receiver_a", "text": "ready-a"},
                        {"receiver": "receiver_a", "text": "ready-b"},
                    ],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "receiver 'receiver_a'が重複"):
            validate_scenario(scenario, make_config())

    def test_validation_keeps_receiver_targets_available_to_later_steps(self):
        scenario = {
            "steps": [
                {
                    "type": "wait_for_all",
                    "checks": [
                        {"receiver": "receiver_a", "text": "ready-a"},
                        {"receiver": "receiver_b", "text": "ready-b"},
                    ],
                },
                {"type": "clear_rx", "receiver": "receiver_c"},
            ]
        }

        validate_scenario(scenario, make_config())


if __name__ == "__main__":
    unittest.main()
