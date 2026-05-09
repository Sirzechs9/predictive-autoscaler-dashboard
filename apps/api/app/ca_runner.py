from __future__ import annotations

import os
import shlex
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
        self.remote_shared_modules_path = os.getenv(
            "REMOTE_SHARED_MODULES_PATH",
            f"/home/{os.getenv('CONTROL_PLANE_SSH_USER', 'testuser')}/AI_Predictive/apps/api/Shared_Modules",
        )
        self.remote_pid_file = os.getenv("REMOTE_CA_PID_FILE", "/tmp/predictive_autoscaler_ca.pid")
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
            try:
                self._start_locked()
            except Exception as exc:
                self._process = None
                self._last_error = str(exc)

    def stop(self) -> None:
        with self._lock:
            try:
                self._stop_locked()
            except Exception as exc:
                self._process = None
                self._last_error = str(exc)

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
        if self._remote_enabled():
            runner = (
                f"echo $$ > {shlex.quote(self.remote_pid_file)}; "
                f"trap 'rm -f {shlex.quote(self.remote_pid_file)}' EXIT; "
                "exec bash autoscaler.sh"
            )
            remote_command = (
                f"cd {shlex.quote(self.remote_shared_modules_path)} "
                f"&& {self._remote_env_prefix()} sh -c {shlex.quote(runner)}"
            )
            self._process = subprocess.Popen(
                self._ssh_cmd(remote_command),
                start_new_session=True,
            )
            self._last_error = None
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
            if self._remote_enabled():
                self._stop_remote_process()
            self._last_error = None
            return
        try:
            if self._remote_enabled():
                self._stop_remote_process()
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
        if self._remote_enabled():
            return self._run_remote_script(script_path, target)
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
            if self._remote_enabled():
                completed = subprocess.run(
                    self._ssh_cmd(
                        f"{self._remote_env_prefix()} {self._remote_kubectl_cmd_string('get', 'nodes', '--no-headers')}"
                    ),
                    check=False,
                    capture_output=True,
                    text=True,
                )
            else:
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

    def _remote_enabled(self) -> bool:
        return os.getenv("REMOTE_CONTROL_PLANE_ENABLED", "false").lower() == "true"

    def _remote_target(self) -> str:
        host = os.getenv("CONTROL_PLANE_HOST")
        if not host:
            raise RuntimeError("CONTROL_PLANE_HOST is required when REMOTE_CONTROL_PLANE_ENABLED=true")
        user = os.getenv("CONTROL_PLANE_SSH_USER")
        return f"{user}@{host}" if user else host

    def _ssh_cmd(self, remote_command: str) -> list[str]:
        ssh_options = os.getenv("CONTROL_PLANE_SSH_OPTIONS", "-o StrictHostKeyChecking=no").split()
        return ["ssh", *ssh_options, self._remote_target(), remote_command]

    def _remote_env_prefix(self) -> str:
        values = {
            "KUBECONFIG": os.getenv("REMOTE_KUBECONFIG", "/etc/kubernetes/admin.conf"),
        }
        kube_context = os.getenv("REMOTE_KUBE_CONTEXT") or os.getenv("KUBE_CONTEXT")
        if kube_context:
            values["KUBE_CONTEXT"] = kube_context
        control_plane_host = os.getenv("CONTROL_PLANE_HOST")
        if control_plane_host:
            values["CONTROL_PLANE_HOST"] = control_plane_host
        control_plane_user = os.getenv("CONTROL_PLANE_SSH_USER")
        if control_plane_user:
            values["CONTROL_PLANE_SSH_USER"] = control_plane_user
        return " ".join(f"{key}={shlex.quote(value)}" for key, value in values.items() if value)

    def _remote_kubectl_cmd_string(self, *args: str) -> str:
        cmd = ["kubectl"]
        kube_context = os.getenv("REMOTE_KUBE_CONTEXT") or os.getenv("KUBE_CONTEXT")
        if kube_context:
            cmd.extend(["--context", kube_context])
        cmd.extend(args)
        return " ".join(shlex.quote(part) for part in cmd)

    def _run_remote_script(self, script_path: Path, target: str) -> bool:
        remote_command = f"{self._remote_env_prefix()} bash -s -- {shlex.quote(target)}"
        try:
            with script_path.open("rb") as script_file:
                completed = subprocess.run(
                    self._ssh_cmd(remote_command),
                    stdin=script_file,
                    check=False,
                )
        except Exception as exc:
            self._last_error = str(exc)
            return False
        if completed.returncode != 0:
            self._last_error = f"{script_path.name} on control-plane exited with code {completed.returncode}"
            return False
        self._last_error = None
        return True

    def _stop_remote_process(self) -> None:
        stop_command = (
            f"if [ -f {shlex.quote(self.remote_pid_file)} ]; then "
            f"kill $(cat {shlex.quote(self.remote_pid_file)}) 2>/dev/null || true; "
            f"rm -f {shlex.quote(self.remote_pid_file)}; "
            "fi"
        )
        subprocess.run(
            self._ssh_cmd(stop_command),
            check=False,
            capture_output=True,
            text=True,
        )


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
