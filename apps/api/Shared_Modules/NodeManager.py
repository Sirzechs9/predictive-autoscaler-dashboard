import subprocess
import os
import shlex
from pathlib import Path

class NodeManager:

    def __init__(self):
        self.script_path = os.path.dirname(os.path.abspath(__file__))

    def _command_env(self):
        env = os.environ.copy()
        if not env.get("KUBECONFIG"):
            env["KUBECONFIG"] = str(Path.home() / ".kube" / "config")
        return env

    def _remote_enabled(self):
        return os.environ.get("REMOTE_CONTROL_PLANE_ENABLED", "false").lower() == "true"

    def _remote_target(self):
        host = os.environ.get("CONTROL_PLANE_HOST")
        if not host:
            raise RuntimeError("CONTROL_PLANE_HOST is required when REMOTE_CONTROL_PLANE_ENABLED=true")
        user = os.environ.get("CONTROL_PLANE_SSH_USER")
        return f"{user}@{host}" if user else host

    def _ssh_cmd(self, remote_command):
        ssh_options = os.environ.get("CONTROL_PLANE_SSH_OPTIONS", "-o StrictHostKeyChecking=no").split()
        return ["ssh", *ssh_options, self._remote_target(), remote_command]

    def _remote_env_prefix(self):
        values = {
            "KUBECONFIG": os.environ.get("REMOTE_KUBECONFIG", "/etc/kubernetes/admin.conf"),
        }
        kube_context = os.environ.get("REMOTE_KUBE_CONTEXT") or os.environ.get("KUBE_CONTEXT")
        if kube_context:
            values["KUBE_CONTEXT"] = kube_context
        control_plane_host = os.environ.get("CONTROL_PLANE_HOST")
        if control_plane_host:
            values["CONTROL_PLANE_HOST"] = control_plane_host
        control_plane_user = os.environ.get("CONTROL_PLANE_SSH_USER")
        if control_plane_user:
            values["CONTROL_PLANE_SSH_USER"] = control_plane_user
        worker_user = os.environ.get("WORKER_SSH_USER")
        if worker_user:
            values["WORKER_SSH_USER"] = worker_user
        worker_ssh_options = os.environ.get("WORKER_SSH_OPTIONS")
        if worker_ssh_options:
            values["WORKER_SSH_OPTIONS"] = worker_ssh_options
        return " ".join(f"{key}={shlex.quote(value)}" for key, value in values.items() if value)

    def _remote_kubectl_cmd_string(self, *args):
        cmd = ["kubectl"]
        kube_context = os.environ.get("REMOTE_KUBE_CONTEXT") or os.environ.get("KUBE_CONTEXT")
        if kube_context:
            cmd.extend(["--context", kube_context])
        cmd.extend(args)
        return " ".join(shlex.quote(part) for part in cmd)

    def _remote_check_output(self, command):
        remote_command = f"{self._remote_env_prefix()} {command}"
        completed = subprocess.run(
            self._ssh_cmd(remote_command),
            check=True,
            capture_output=True,
            text=True,
        )
        return completed.stdout

    def _kubectl_cmd(self, *args):
        cmd = ["kubectl"]
        kube_context = os.environ.get("KUBE_CONTEXT")
        if kube_context:
            cmd.extend(["--context", kube_context])
        cmd.extend(args)
        return cmd
    
    def _run_script(self, script_name, arg):

        full_script_path = os.path.join(self.script_path, script_name)

        if self._remote_enabled():
            return self._run_script_on_control_plane(full_script_path, arg)

        cmd = ["bash", full_script_path, arg]

        print(f"Executing: bash {full_script_path} {arg}")

        try:
            subprocess.run(cmd, check=True, env=self._command_env())
            print("✅ Success")
            return True
        except subprocess.CalledProcessError:
            print("❌ Something wrong (Script Error)")
            return False

    def _run_script_on_control_plane(self, full_script_path, arg):
        if not os.path.exists(full_script_path):
            print(f"❌ Script not found: {full_script_path}")
            return False

        remote_command = f"{self._remote_env_prefix()} bash -s -- {shlex.quote(arg)}"
        print(f"Executing on control-plane: ssh {self._remote_target()} {remote_command}")

        try:
            with open(full_script_path, "rb") as script_file:
                subprocess.run(
                    self._ssh_cmd(remote_command),
                    stdin=script_file,
                    check=True,
                )
            print("✅ Success")
            return True
        except (subprocess.CalledProcessError, OSError) as exc:
            print(f"❌ Control-plane script error: {exc}")
            return False
        
        
    def scale_up(self, node_ip):

        print(f"\n[Manager] order scale out for machine IP: {node_ip}")

        return self._run_script("join-node.sh", node_ip)

    def can_scale_up(self, node_ip):
        return self.get_node_name(node_ip) is None

    def can_scale_down(self, node_ip):
        return self.get_node_name(node_ip) is not None
    
    def scale_down(self, node_ip):
        
        print(f"\n[Manager] order the scale in for machine IP: {node_ip}")

        name = self.get_node_name(node_ip)

        if name:
            print(f"    (Machine name: {name})")
            return self._run_script("kick-node.sh", name)
        else:
            print("⚠️ Can't find the machine name")
            return False

    def get_node_name(self, ip_address):
        try:
            if self._remote_enabled():
                output = self._remote_check_output(
                    self._remote_kubectl_cmd_string(
                        "get",
                        "nodes",
                        "-o",
                        'jsonpath={range .items[*]}{.status.addresses[?(@.type=="InternalIP")].address} {.metadata.name}{"\\n"}{end}',
                    )
                )
            else:
                output = subprocess.check_output(
                    self._kubectl_cmd(
                        "get",
                        "nodes",
                        "-o",
                        'jsonpath={range .items[*]}{.status.addresses[?(@.type=="InternalIP")].address} {.metadata.name}{"\\n"}{end}',
                    ),
                    env=self._command_env(),
                    text=True,
                )

            for line in output.splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[0] == ip_address:
                    return parts[1]

        except Exception as exc:
            print(f"⚠️ kubectl could not resolve node name: {exc}")
            return None
