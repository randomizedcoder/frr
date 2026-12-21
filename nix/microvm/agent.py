import json
import os
import subprocess


def write_all(channel, data):
    """Write every byte: a virtio console port takes at most 32 KiB per write."""
    view = memoryview(data)
    while view:
        written = channel.write(view)
        if not written:
            raise OSError("agent channel accepted no bytes")
        view = view[written:]


def run(request):
    try:
        result = subprocess.run(
            request["command"],
            check=False,
            shell=True,
            executable="/run/current-system/sw/bin/bash",
            capture_output=True,
            text=True,
            env={**os.environ, "PATH": "/run/current-system/sw/bin:/run/wrappers/bin"},
            timeout=min(float(request.get("timeout", 30)), 120),
        )
    except subprocess.TimeoutExpired:
        return {
            "id": request["id"],
            "status": 124,
            "stdout": "",
            "stderr": "guest command timed out",
        }
    return {
        "id": request["id"],
        "status": result.returncode,
        "stdout": result.stdout,
        "stderr": result.stderr,
    }


def main():
    with open("/dev/virtio-ports/lab-agent", "r+b", buffering=0) as channel:
        while True:
            request_line = channel.readline()
            if not request_line:
                break
            response = run(json.loads(request_line))
            write_all(channel, (json.dumps(response) + "\n").encode())


if __name__ == "__main__":
    main()
