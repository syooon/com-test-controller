import json
import logging
import subprocess
import sys
import tempfile
from pathlib import Path

from com_test_controller.time_utils import milliseconds_to_seconds


logger = logging.getLogger("control")


# ============================================================
# 子プロセス管理
# ============================================================


def start_process(module_name, name, cwd, extra_args=None):
    """sender.py / receiver.pyをモジュールとして別プロセスで起動する"""

    args = [
        sys.executable,
        "-m",
        module_name,
    ]

    if extra_args:
        args.extend(extra_args)

    logger.info(
        "%s starting: %s",
        name,
        " ".join(args),
    )

    return subprocess.Popen(
        args,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=None,  # controller.pyのコンソールへ出力
    )


def stop_process(process, name, shutdown_timeout_ms):
    """子プロセスを安全に終了する"""

    if process is None:
        return

    if process.poll() is not None:
        logger.info("%s already stopped", name)
        return

    logger.info("%s stopping", name)

    process.terminate()

    try:
        process.wait(timeout=milliseconds_to_seconds(shutdown_timeout_ms))

    except subprocess.TimeoutExpired:
        logger.warning(
            "%s did not stop. Killing process.",
            name,
        )

        process.kill()
        process.wait()

    logger.info("%s stopped", name)


def write_temp_config(data, prefix):
    """子プロセス用のJSON設定を一時ファイルへ書き出す"""

    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        prefix=prefix,
        suffix=".json",
        delete=False,
    ) as tmp:
        json.dump(data, tmp, ensure_ascii=False, indent=2)
        return Path(tmp.name)


