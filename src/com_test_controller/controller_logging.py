import logging
import sys
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from com_test_controller.logging_utils import (
    clear_logger_handlers,
    make_console_handler,
    make_json_file_handler,
)

logger = logging.getLogger("control")


def setup_logger(config):
    config.log_dir.mkdir(parents=True, exist_ok=True)
    config.log_file.parent.mkdir(parents=True, exist_ok=True)

    clear_logger_handlers(logger)
    logger.setLevel(logging.INFO)
    fmt = "[%(asctime)s.%(msecs)03d] %(levelname)s %(message)s"
    logger.addHandler(make_json_file_handler(config.log_file))
    logger.addHandler(make_console_handler(sys.stdout, fmt))

    return logger


def prepare_run_logs(config, scenario_path, run_started_at):
    """実行ごとのログフォルダーを作成して各設定へ反映する"""

    stamp = datetime.fromtimestamp(run_started_at).strftime("%Y%m%d%H%M%S")
    run_log_dir = config.log_dir / f"{scenario_path.stem}_{stamp}"
    run_log_dir.mkdir(parents=True, exist_ok=True)

    control_log_file = run_log_dir / config.log_file.name

    senders = {}
    for name, sender_config in config.senders.items():
        sender_run_config = dict(sender_config)
        sender_run_config["log_dir"] = str(run_log_dir)
        sender_run_config["log_file"] = str(
            run_log_dir / Path(sender_config["log_file"]).name
        )
        senders[name] = sender_run_config

    receivers = {}
    for name, receiver_config in config.receivers.items():
        receiver_run_config = dict(receiver_config)
        receiver_run_config["log_dir"] = str(run_log_dir)
        receiver_run_config["log_file"] = str(
            run_log_dir / Path(receiver_config["log_file"]).name
        )
        receivers[name] = receiver_run_config

    run_config = replace(
        config,
        log_dir=run_log_dir,
        log_file=control_log_file,
        senders=senders,
        receivers=receivers,
    )

    return run_config, run_log_dir


