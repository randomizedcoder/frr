import json
import os
import subprocess


with open("/dev/virtio-ports/bgp-agent", "r+b", buffering=0) as channel:
    while True:
        request_line = channel.readline()
        if not request_line:
            break
        request = json.loads(request_line)
        try:
            result = subprocess.run(
                request["command"],
                shell=True,
                executable="/run/current-system/sw/bin/bash",
                capture_output=True,
                text=True,
                env={**os.environ, "PATH": "/run/current-system/sw/bin:/run/wrappers/bin"},
                timeout=min(float(request.get("timeout", 30)), 120),
            )
            response = {
                "id": request["id"],
                "status": result.returncode,
                "stdout": result.stdout,
                "stderr": result.stderr,
            }
        except subprocess.TimeoutExpired:
            response = {
                "id": request["id"],
                "status": 124,
                "stdout": "",
                "stderr": "guest command timed out",
            }
        channel.write((json.dumps(response) + "\n").encode())
