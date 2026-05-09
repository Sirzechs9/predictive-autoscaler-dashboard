from __future__ import annotations

import os
import shlex
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel

from .db import record_scale_event


class CARunnerStatus(BaseModel):
    state: str
    enabled: bool
    pid: int | None
    last_error: str | None
    latest_reason: str | None = None
    latest_action: str | None = None
    latest_action_at: str | None = None
    pending_pods: int = 0
    cpu_average: int | None = None
    node_count: int = 0
    low_cpu_count: int = 0


class ManualCAResult(BaseModel):
    direction: str
    mode: str
    target: str | None
    started_at: str
    finished_at: str
    success: bool
    message: str


class CARunner:
    def __init__(self) -> None:
        self.enabled = os.getenv("CA_RUNNER_ENABLED", "true").lower() == "true"
        self.shared_modules_path = Path(__file__).resolve().parents[1] / "Shared_Modules"
        self.join_script_path = self.shared_modules_path / "join-node.sh"
        self.kick_script_path = self.shared_modules_path / "kick-node.sh"
        self.check_interval = int(os.getenv("CA_CHECK_INTERVAL_SECONDS", "30"))
        self.pending_threshold = int(os.getenv("CA_PENDING_THRESHOLD", "2"))
        self.low_cpu_threshold = int(os.getenv("CA_LOW_CPU_THRESHOLD", "25"))
        self.low_cpu_stable = int(os.getenv("CA_LOW_CPU_STABLE", "3"))
        self.scale_target_worker_ip = os.getenv("SCALE_TARGET_WORKER_IP", "10.35.29.110")
        self.standby_workers = [
            value.strip()
            for value in os.getenv("CA_STANDBY_WORKERS", self.scale_target_worker_ip).split(",")
            if value.strip()
        ]
        self.protected_nodes = [
            value.strip()
            for value in os.getenv("CA_PROTECTED_NODES", "aj-aung-k8s-master,aj-aung-k8s-worker1").split(",")
            if value.strip()
        ]
        self._lock = threading.Lock()
        self._action_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_error: str | None = None
        self._latest_reason = "CA runner has not started."
        self._latest_action: str | None = None
        self._latest_action_at: str | None = None
        self._pending_pods = 0
        self._cpu_average: int | None = None
        self._node_count = 0
        self._low_cpu_count = 0

    def start(self) -> None:
        with self._lock:
            if not self.enabled:
                self._last_error = "CA runner disabled by CA_RUNNER_ENABLED=false"
                self._latest_reason = self._last_error
                return
            if self._thread and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._run_loop, name="ca-runner", daemon=True)
            self._thread.start()
            self._last_error = None
            self._latest_reason = "CA runner local loop started."

    def stop(self) -> None:
        with self._lock:
            self._stop_event.set()
            thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=5)
        with self._lock:
            self._thread = None
            self._latest_reason = "CA runner stopped."

    def apply_mode(self, mode: str) -> None:
        if mode == "ca":
            self.start()
        else:
            self.stop()

    def manual_scale(self, direction: str, started_at: str, scale_out_target: str | None = None) -> ManualCAResult:
        if direction not in {"scale_out", "scale_in"}:
            raise RuntimeError("direction must be scale_out or scale_in")
        if not self.enabled:
            raise RuntimeError("CA runner disabled by CA_RUNNER_ENABLED=false")
        if not self._action_lock.acquire(blocking=False):
            raise RuntimeError("A CA scale action is already running")

        target: str | None = None
        try:
            if direction == "scale_out":
                target = scale_out_target or self._next_standby_worker()
                if not target:
                    raise RuntimeError("No standby worker is available for CA manual scale out")
                success = self._run_script(self.join_script_path, target)
                if success:
                    self._remove_standby_worker(target)
            else:
                target = self._select_scale_in_node()
                if not target:
                    raise RuntimeError("No non-protected node is available for CA manual scale in")
                target_ip = self._node_internal_ip(target)
                success = self._run_script(self.kick_script_path, target)
                if success and target_ip:
                    self._add_standby_worker(target_ip)
        finally:
            self._action_lock.release()

        finished_at = utc_now()
        action = f"manual_{direction}"
        message = (
            f"CA manual {direction.replace('_', ' ')} completed for {target}."
            if success
            else f"CA manual {direction.replace('_', ' ')} failed for {target}."
        )
        self._set_status(
            latest_action=action,
            latest_action_at=finished_at if success else None,
            latest_reason=message,
            last_error=None if success else message,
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
            running = bool(self._thread and self._thread.is_alive())
            return CARunnerStatus(
                state="disabled" if not self.enabled else "running" if running else "stopped",
                enabled=self.enabled,
                pid=None,
                last_error=self._last_error,
                latest_reason=self._latest_reason,
                latest_action=self._latest_action,
                latest_action_at=self._latest_action_at,
                pending_pods=self._pending_pods,
                cpu_average=self._cpu_average,
                node_count=self._node_count,
                low_cpu_count=self._low_cpu_count,
            )

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._run_once()
            except Exception as exc:
                self._set_status(
                    last_error=str(exc),
                    latest_reason="CA local loop failed.",
                )
            self._stop_event.wait(self.check_interval)

    def _run_once(self) -> None:
        pending = self._pending_pods()
        cpu_average = self._cpu_average_percent()
        node_count = self._node_count_value()
        self._set_status(
            pending_pods=pending,
            cpu_average=cpu_average,
            node_count=node_count,
            last_error=None,
        )

        if pending > self.pending_threshold:
            self._set_status(low_cpu_count=0)
            target = self._next_standby_worker()
            if not target:
                self._set_status(latest_reason="CA scale out requested but no standby worker is available.")
                return
            self._run_auto_scale("scale_out", target)
            return

        if cpu_average is None:
            self._set_status(
                low_cpu_count=0,
                latest_reason="CA scale in skipped because kubectl top nodes is unavailable.",
                last_error="kubectl top nodes did not return CPU percentages",
            )
            return

        if 0 < cpu_average < self.low_cpu_threshold:
            low_cpu_count = self._low_cpu_count + 1
            self._set_status(low_cpu_count=low_cpu_count)
            if low_cpu_count < self.low_cpu_stable:
                self._set_status(
                    latest_reason=(
                        f"CA CPU low round {low_cpu_count}/{self.low_cpu_stable} "
                        f"(cpu_avg={cpu_average}%)."
                    )
                )
                return
            target = self._select_scale_in_node()
            if not target:
                self._set_status(
                    low_cpu_count=0,
                    latest_reason="CA scale in requested but no non-protected node is available.",
                )
                return
            self._run_auto_scale("scale_in", target)
            self._set_status(low_cpu_count=0)
            return

        self._set_status(
            low_cpu_count=0,
            latest_reason=f"CA hold: pending={pending}, cpu_avg={cpu_average}%, nodes={node_count}.",
        )

    def _run_auto_scale(self, direction: str, target: str) -> None:
        if not self._action_lock.acquire(blocking=False):
            self._set_status(latest_reason="CA auto action skipped because another CA action is running.")
            return
        try:
            if direction == "scale_out":
                success = self._run_script(self.join_script_path, target)
                if success:
                    self._remove_standby_worker(target)
            else:
                target_ip = self._node_internal_ip(target)
                success = self._run_script(self.kick_script_path, target)
                if success and target_ip:
                    self._add_standby_worker(target_ip)
            now = utc_now()
            message = (
                f"CA auto {direction.replace('_', ' ')} completed for {target}."
                if success
                else f"CA auto {direction.replace('_', ' ')} failed for {target}."
            )
            record_scale_event(
                source="auto",
                mode="ca",
                direction=direction,
                target=target,
                success=success,
                reason=message,
                timestamp=now,
            )
            self._set_status(
                latest_action=f"auto_{direction}",
                latest_action_at=now if success else None,
                latest_reason=message,
                last_error=None if success else message,
            )
        finally:
            self._action_lock.release()

    def _pending_pods(self) -> int:
        completed = self._run_kubectl("get", "pods", "-A", "--field-selector=status.phase=Pending", "--no-headers")
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr.strip() or "kubectl get pending pods failed")
        count = 0
        for line in completed.stdout.splitlines():
            parts = line.split()
            if parts and parts[0] != "kube-system":
                count += 1
        return count

    def _cpu_average_percent(self) -> int | None:
        completed = self._run_kubectl("top", "nodes", "--no-headers")
        if completed.returncode != 0:
            return None
        values: list[int] = []
        for line in completed.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[2].endswith("%"):
                try:
                    values.append(int(parts[2].rstrip("%")))
                except ValueError:
                    continue
        if not values:
            return None
        return int(sum(values) / len(values))

    def _node_count_value(self) -> int:
        completed = self._run_kubectl("get", "nodes", "--no-headers")
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr.strip() or "kubectl get nodes failed")
        return len([line for line in completed.stdout.splitlines() if line.split()])

    def _select_scale_in_node(self) -> str | None:
        if self.scale_target_worker_ip in self.protected_nodes:
            return None
        node_name = self._node_name_for_ip(self.scale_target_worker_ip)
        if node_name and node_name not in set(self.protected_nodes):
            return node_name
        return None

    def _node_internal_ip(self, node_name: str) -> str | None:
        completed = self._run_kubectl(
            "get",
            "node",
            node_name,
            "-o",
            'jsonpath={.status.addresses[?(@.type=="InternalIP")].address}',
        )
        if completed.returncode != 0:
            return None
        value = completed.stdout.strip()
        return value or None

    def _node_name_for_ip(self, ip_address: str) -> str | None:
        completed = self._run_kubectl(
            "get",
            "nodes",
            "-o",
            'jsonpath={range .items[*]}{.status.addresses[?(@.type=="InternalIP")].address} {.metadata.name}{"\\n"}{end}',
        )
        if completed.returncode != 0:
            self._set_status(last_error=completed.stderr.strip() or "kubectl get nodes failed")
            return None
        for line in completed.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0] == ip_address:
                return parts[1]
        return None

    def _run_script(self, script_path: Path, target: str) -> bool:
        if not script_path.exists():
            self._set_status(last_error=f"Script not found: {script_path}")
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
            self._set_status(last_error=f"{script_path.name} exited with code {completed.returncode}")
            return False
        self._set_status(last_error=None)
        return True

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
            self._set_status(last_error=str(exc))
            return False
        if completed.returncode != 0:
            self._set_status(last_error=f"{script_path.name} on control-plane exited with code {completed.returncode}")
            return False
        self._set_status(last_error=None)
        return True

    def _run_kubectl(self, *args: str) -> subprocess.CompletedProcess[str]:
        if self._remote_enabled():
            remote_command = f"{self._remote_env_prefix()} {self._remote_kubectl_cmd_string(*args)}"
            return subprocess.run(
                self._ssh_cmd(remote_command),
                check=False,
                capture_output=True,
                text=True,
            )
        return subprocess.run(
            self._kubectl_cmd(*args),
            check=False,
            capture_output=True,
            env=self._command_env(),
            text=True,
        )

    def _next_standby_worker(self) -> str | None:
        if self._node_name_for_ip(self.scale_target_worker_ip):
            return None
        with self._lock:
            if self.scale_target_worker_ip not in self.standby_workers:
                self.standby_workers.insert(0, self.scale_target_worker_ip)
            return self.scale_target_worker_ip

    def _remove_standby_worker(self, worker: str) -> None:
        with self._lock:
            self.standby_workers = [value for value in self.standby_workers if value != worker]

    def _add_standby_worker(self, worker: str) -> None:
        with self._lock:
            if worker not in self.standby_workers:
                self.standby_workers.append(worker)

    def _set_status(
        self,
        *,
        last_error: str | None | object = ...,
        latest_reason: str | None | object = ...,
        latest_action: str | None | object = ...,
        latest_action_at: str | None | object = ...,
        pending_pods: int | object = ...,
        cpu_average: int | None | object = ...,
        node_count: int | object = ...,
        low_cpu_count: int | object = ...,
    ) -> None:
        with self._lock:
            if last_error is not ...:
                self._last_error = last_error  # type: ignore[assignment]
            if latest_reason is not ...:
                self._latest_reason = latest_reason  # type: ignore[assignment]
            if latest_action is not ...:
                self._latest_action = latest_action  # type: ignore[assignment]
            if latest_action_at is not ...:
                self._latest_action_at = latest_action_at  # type: ignore[assignment]
            if pending_pods is not ...:
                self._pending_pods = pending_pods  # type: ignore[assignment]
            if cpu_average is not ...:
                self._cpu_average = cpu_average  # type: ignore[assignment]
            if node_count is not ...:
                self._node_count = node_count  # type: ignore[assignment]
            if low_cpu_count is not ...:
                self._low_cpu_count = low_cpu_count  # type: ignore[assignment]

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
        worker_user = os.getenv("WORKER_SSH_USER")
        if worker_user:
            values["WORKER_SSH_USER"] = worker_user
        worker_ssh_options = os.getenv("WORKER_SSH_OPTIONS")
        if worker_ssh_options:
            values["WORKER_SSH_OPTIONS"] = worker_ssh_options
        return " ".join(f"{key}={shlex.quote(value)}" for key, value in values.items() if value)

    def _remote_kubectl_cmd_string(self, *args: str) -> str:
        cmd = ["kubectl"]
        kube_context = os.getenv("REMOTE_KUBE_CONTEXT") or os.getenv("KUBE_CONTEXT")
        if kube_context:
            cmd.extend(["--context", kube_context])
        cmd.extend(args)
        return " ".join(shlex.quote(part) for part in cmd)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


ca_runner = CARunner()
