from __future__ import annotations

import os
import signal
import subprocess
import threading
from datetime import datetime, timezone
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
        self.shared_modules_path = Path(__file__).resolve().parents[1] / "Shared_Modules"
        self.script_path = self.shared_modules_path / "autoscaler.sh"
        self.join_script_path = self.shared_modules_path / "join-node.sh"
        self.kick_script_path = self.shared_modules_path / "kick-node.sh"
        self.protected_nodes = [
            value.strip()
            for value in os.getenv("CA_PROTECTED_NODES", "aj-aung-k8s-master,aj-aung-k8s-worker1").split(",")
            if value.strip()
        ]
        self._lock = threading.Lock()
        self._manual_lock = threading.Lock()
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

    def manual_scale(self, direction: str, started_at: str, scale_out_target: str | None = None) -> "ManualCAResult":
        if direction not in {"scale_out", "scale_in"}:
            raise RuntimeError("direction must be scale_out or scale_in")
        if not self.enabled:
            raise RuntimeError("CA runner disabled by CA_RUNNER_ENABLED=false")
        if not self._manual_lock.acquire(blocking=False):
            raise RuntimeError("A CA manual scale action is already running")

        try:
            was_running = self.status().state == "running"
            if was_running:
                self.stop()

            target: str | None = None
            try:
                if direction == "scale_out":
                    if not scale_out_target:
                        raise RuntimeError("No standby worker is available for CA manual scale out")
                    target = scale_out_target
                    success = self._run_script_locked(self.join_script_path, target)
                else:
                    target = self._select_scale_in_node_locked()
                    if not target:
                        raise RuntimeError("No non-protected node is available for CA manual scale in")
                    success = self._run_script_locked(self.kick_script_path, target)
            finally:
                if was_running:
                    self.start()
        finally:
            self._manual_lock.release()

        finished_at = utc_now()
        message = (
            f"CA manual {direction.replace('_', ' ')} completed for {target}."
            if success
            else f"CA manual {direction.replace('_', ' ')} failed for {target}."
        )
        return ManualCAResult(
            direction=direction,
            mode="ca",
            target=target,
            started_at=started_at,
            finished_at=finished_at,
            success=success,
            message=message,
        )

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

    def _start_locked(self) -> None:
        self._refresh_locked()
        if not self.enabled:
            self._last_error = "CA runner disabled by CA_RUNNER_ENABLED=false"
            return
        if self._process and self._process.poll() is None:
            return
        if not self.script_path.exists():
            self._last_error = f"autoscaler.sh not found: {self.script_path}"
            return
        self._process = subprocess.Popen(
            ["bash", str(self.script_path)],
            cwd=str(self.script_path.parent),
            env=self._command_env(),
            start_new_session=True,
        )
        self._last_error = None

    def _stop_locked(self) -> None:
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

    def _run_script_locked(self, script_path: Path, target: str) -> bool:
        if not script_path.exists():
            self._last_error = f"Script not found: {script_path}"
            return False
        completed = subprocess.run(
            ["bash", str(script_path), target],
            cwd=str(script_path.parent),
            env=self._command_env(),
            check=False,
        )
        if completed.returncode != 0:
            self._last_error = f"{script_path.name} exited with code {completed.returncode}"
            return False
        self._last_error = None
        return True

    def _select_scale_in_node_locked(self) -> str | None:
        try:
            completed = subprocess.run(
                self._kubectl_cmd("get", "nodes", "--no-headers"),
                check=False,
                capture_output=True,
                env=self._command_env(),
                text=True,
            )
        except Exception as exc:
            self._last_error = str(exc)
            return None
        if completed.returncode != 0:
            self._last_error = completed.stderr.strip() or "kubectl get nodes failed"
            return None
        protected = set(self.protected_nodes)
        candidates = [
            line.split()[0]
            for line in completed.stdout.splitlines()
            if line.split() and line.split()[0] not in protected
        ]
        return candidates[-1] if candidates else None

    def _command_env(self) -> dict[str, str]:
        env = os.environ.copy()
        if not env.get("KUBECONFIG"):
            env["KUBECONFIG"] = str(Path.home() / ".kube" / "config")
        return env

    def _kubectl_cmd(self, *args: str) -> list[str]:
        cmd = ["kubectl"]
        kube_context = os.environ.get("KUBE_CONTEXT")
        if kube_context:
            cmd.extend(["--context", kube_context])
        cmd.extend(args)
        return cmd


class ManualCAResult(BaseModel):
    direction: str
    mode: str
    target: str | None
    started_at: str
    finished_at: str
    success: bool
    message: str


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


ca_runner = CARunner()
