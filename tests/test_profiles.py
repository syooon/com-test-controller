import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from com_test_controller.controller import (
    ControlRunner,
    load_config,
    load_scenario,
    parse_args,
    resolve_paths,
    validate_scenario,
)


class ProfileSelectionTests(unittest.TestCase):
    def test_profile_resolves_config_and_scenario_pair(self):
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with patch("pathlib.Path.cwd", return_value=root):
                config_path, scenario_path = resolve_paths(
                    parse_args(
                        [
                            "--profile",
                            "serial-test",
                            "--scenario",
                            "check.json",
                        ]
                    )
                )

        self.assertEqual(config_path, root / "configs/serial-test.json")
        self.assertEqual(
            scenario_path,
            root / "scenarios/check.json",
        )

    def test_explicit_config_and_scenario_paths_remain_supported(self):
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with patch("pathlib.Path.cwd", return_value=root):
                config_path, scenario_path = resolve_paths(
                    parse_args(
                        [
                            "--config",
                            "configs/config.json",
                            "--scenario",
                            "scenarios/scenario.json",
                        ]
                    )
                )

        self.assertEqual(config_path, root / "configs/config.json")
        self.assertEqual(scenario_path, root / "scenarios/scenario.json")

    def test_profile_rejects_directory_traversal(self):
        with self.assertRaises(ValueError):
            resolve_paths(
                parse_args(
                    [
                        "--profile",
                        "serial-test",
                        "--scenario",
                        "../../outside.json",
                    ]
                )
            )

    def test_basic_serial_profile_config_and_scenario_validate(self):
        with patch(
            "pathlib.Path.cwd",
            return_value=Path(__file__).resolve().parents[1],
        ):
            config_path, scenario_path = resolve_paths(
                parse_args(
                    [
                        "--profile",
                        "basic-serial",
                        "--scenario",
                        "basic-communication.json",
                    ]
                )
            )
        config = load_config(config_path, explicit=True)
        scenario = load_scenario(scenario_path)

        self.assertEqual(
            scenario_path,
            Path(__file__).resolve().parents[1]
            / "scenarios/basic-communication.json",
        )
        self.assertEqual(config.log_file.name, "controller_log.json")
        validate_scenario(
            scenario,
            config,
            scenario_dir=scenario_path.parent,
        )

    def test_send_file_is_resolved_relative_to_scenario_directory(self):
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            scenario_dir = root / "profiles" / "profile-a"
            runtime_dir = root / "runtime"
            scenario_dir.mkdir(parents=True)
            runtime_dir.mkdir()
            send_file = scenario_dir / "commands.txt"
            send_file.write_text("command\n", encoding="utf-8")

            config = SimpleNamespace(
                base_dir=runtime_dir,
                senders={"sender-a": {"transport": "serial"}},
                receivers={},
            )
            step = {
                "type": "send_file",
                "sender": "sender-a",
                "file": "commands.txt",
            }
            validate_scenario(
                {"steps": [step]},
                config,
                default_send_timeout_ms=30000,
                scenario_dir=scenario_dir,
            )

            runner = ControlRunner(config=config, sender_clients={})
            runner.scenario_dir = scenario_dir
            runner.send_file_command = Mock()
            runner.execute_send_file(step, 30000, 1)

            self.assertEqual(
                runner.send_file_command.call_args.args[0],
                send_file.resolve(),
            )


if __name__ == "__main__":
    unittest.main()
