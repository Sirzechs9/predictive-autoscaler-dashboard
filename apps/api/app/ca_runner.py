from __future__ import annotations

import os
import signal
import subprocess
import threading
from pathlib import Path

from pydantic import BaseModel


class CARunnerStatus(BaseModel):
    state: str
    enabled: bool
    pid: int | None
    last_error: str | None


class CARunner:
    def __init__(self) -> None:
        self.enabled = os.getenv("CA_RUNNER_ENABLED", "true").lower() == "true"
        self.script_path = Path(__file__).resolve().parents[1] / "Shared_Modules" / "autoscaler.sh"
        self._lock = threading.Lock()
        self._process: subprocess.Popen | None = None
        self._last_error: str | None = None

    def start(self) -> None:
        with self._lock:
            self._refresh_locked()
            if not self.enabled:
                self._last_error = "CA runner disabled by CA_RUNNER_ENABLED=false"
                return
            if self._process and self._process.poll() is None:
                return
            if not self.script_path.exists():
                self._last_error = f"autoscaler.sh not found: {self.script_path}"
                return
            try:
                self._process = subprocess.Popen(
                    ["bash", str(self.script_path)],
                    cwd=str(self.script_path.parent),
                    start_new_session=True,
                )
                self._last_error = None
            except Exception as exc:
                self._process = None
                self._last_error = str(exc)

    def stop(self) -> None:
        with self._lock:
            self._refresh_locked()
            if not self._process:
                self._last_error = None
                return
            try:
                os.killpg(os.getpgid(self._process.pid), signal.SIGTERM)
                self._process.wait(timeout=5)
            except Exception:
                try:
                    os.killpg(os.getpgid(self._process.pid), signal.SIGKILL)
                except Exception as exc:
                    self._last_error = str(exc)
            finally:
                self._process = None
                self._last_error = None

    def apply_mode(self, mode: str) -> None:
        if mode == "ca":
            self.start()
        else:
            self.stop()

    def status(self) -> CARunnerStatus:
        with self._lock:
            self._refresh_locked()
            state = "disabled" if not self.enabled else "stopped"
            pid = None
            if self._process and self._process.poll() is None:
                state = "running"
                pid = self._process.pid
            return CARunnerStatus(
                state=state,
                enabled=self.enabled,
                pid=pid,
                last_error=self._last_error,
            )

    def _refresh_locked(self) -> None:
        if self._process and self._process.poll() is not None:
            self._last_error = f"CA runner exited with code {self._process.returncode}"
            self._process = None


ca_runner = CARunner()
