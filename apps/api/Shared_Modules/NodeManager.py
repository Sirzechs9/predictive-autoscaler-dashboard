import subprocess
import os
from pathlib import Path

class NodeManager:

    def __init__(self):
        self.script_path = os.path.dirname(os.path.abspath(__file__))

    def _command_env(self):
        env = os.environ.copy()
        if not env.get("KUBECONFIG"):
            env["KUBECONFIG"] = str(Path.home() / ".kube" / "config")
        return env

    def _kubectl_cmd(self, *args):
        cmd = ["kubectl"]
        kube_context = os.environ.get("KUBE_CONTEXT")
        if kube_context:
            cmd.extend(["--context", kube_context])
        cmd.extend(args)
        return cmd
    
    def _run_script(self, script_name, arg):

        full_script_path = os.path.join(self.script_path, script_name)
        cmd = ["bash", full_script_path, arg]

        print(f"Executing: bash {full_script_path} {arg}")

        try:
            subprocess.run(cmd, check=True, env=self._command_env())
            print("✅ Success")
            return True
        except subprocess.CalledProcessError:
            print("❌ Something wrong (Script Error)")
            return False
        
        
    def scale_up(self, node_ip):

        print(f"\n[Manager] order scale out for machine IP: {node_ip}")

        return self._run_script("join-node.sh", node_ip)
    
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
                if ip_address in line:
                    return line.split()[1]

        except Exception as exc:
            print(f"⚠️ kubectl could not resolve node name: {exc}")
            return None
