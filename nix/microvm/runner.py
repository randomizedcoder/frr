"""Boot every guest of a microVM lab, run its test, collect evidence.

The manifest (written by nix/microvm/default.nix) lists each guest's
microvm-run script, the topology and lab-specific `extra` data. All guests
start in one fresh working directory, where their link, agent and QMP
sockets live. The test module (lab_test.py next to this file) provides:

    run(lab)    raise AssertionError (or anything) to fail
    CAPTURE     optional {label: command} run on every guest afterwards

Evidence lands in --output (default ~/.cache/frr-microvm/<lab>/<time>):
serial logs, every agent command with its result, captures, summary.txt.

For benchmarks, --cpus pins every QEMU to a host CPU list (taskset) and
--load-guard refuses to start (exit 3) when the host load is above
nproc/2, unless --force is given.
"""

import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import uuid

import hostguard
import lab_test

# Collected from every FRR guest in addition to the test's CAPTURE.
FRR_CAPTURE = {
    "version": "vtysh -c 'show version'",
    "running-config": "vtysh -c 'show running-config'",
    "journal": "journalctl -b -u 'frr-*' --no-pager",
    "sanitizers": "cat /var/lib/frr-san/* 2>/dev/null || true",
}


class Guest:
    def __init__(self, name, process, directory, output):
        self.name = name
        self.process = process
        self.directory = directory
        self.output = output
        self.channel = None
        self.buffer = b""

    def close(self):
        if self.channel is not None:
            self.channel.close()
            self.channel = None
        self.buffer = b""

    def connect(self, timeout):
        if self.process.poll() is not None:
            raise RuntimeError(f"{self.name} QEMU exited with {self.process.returncode}")
        if self.channel is None:
            channel = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            channel.settimeout(timeout)
            try:
                channel.connect(str(self.directory / f"{self.name}.agent"))
            except Exception:
                channel.close()
                raise
            self.channel = channel
        self.channel.settimeout(timeout)

    def execute(self, command, timeout=30, check=True):
        self.connect(timeout)
        request_id = uuid.uuid4().hex
        request = {"id": request_id, "command": command, "timeout": timeout}
        try:
            self.channel.sendall((json.dumps(request) + "\n").encode())
            deadline = time.monotonic() + timeout + 5
            while True:
                while b"\n" not in self.buffer:
                    self.channel.settimeout(max(0.1, deadline - time.monotonic()))
                    chunk = self.channel.recv(65536)
                    if not chunk:
                        raise ConnectionError(f"{self.name} agent disconnected")
                    self.buffer += chunk
                line, self.buffer = self.buffer.split(b"\n", 1)
                response = json.loads(line)
                if response.get("id") == request_id:
                    break
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"{self.name} agent response timed out")
        except Exception:
            self.close()
            raise
        with (self.output / f"{self.name}-commands.jsonl").open("a") as log:
            log.write(json.dumps({"command": command, **response}) + "\n")
        if check and response["status"]:
            raise RuntimeError(f"{self.name}: {command}: {response}")
        return response

    def succeed(self, command, timeout=30):
        return self.execute(command, timeout)["stdout"]

    def vtysh(self, *commands, timeout=30):
        args = " ".join(f"-c '{c}'" for c in commands)
        return self.succeed(f"vtysh {args}", timeout)

    def wait(self, command, timeout=120):
        deadline = time.monotonic() + timeout
        last_error = None
        while time.monotonic() < deadline:
            try:
                return self.succeed(command, timeout=min(10, deadline - time.monotonic()))
            except (OSError, ValueError, RuntimeError) as error:
                last_error = error
                if self.process.poll() is not None:
                    raise RuntimeError(f"{self.name} QEMU exited; see its serial log") from error
                time.sleep(1)
        raise TimeoutError(f"{self.name}: waiting for {command}: {last_error}")


class Lab:
    def __init__(self, guests, manifest, output):
        self.guests = guests
        self.topology = manifest["topology"]
        self.extra = manifest.get("extra", {})
        self.output = output

    def __getitem__(self, name):
        return self.guests[name]


def wait_for(assertion, timeout=120, interval=2):
    """Retry assertion() until it stops raising; re-raise the last error."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            return assertion()
        except (AssertionError, KeyError, ValueError, RuntimeError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(interval)


lab_test.wait_for = wait_for


def capture(guests, output):
    commands = {**FRR_CAPTURE, **getattr(lab_test, "CAPTURE", {})}
    for name, guest in guests.items():
        for label, command in commands.items():
            try:
                result = guest.execute(command, timeout=20, check=False)
                text = result["stdout"] + result["stderr"]
            except Exception as error:
                text = str(error)
            (output / f"{name}-{label}.txt").write_text(text)


def interact(guests):
    names = ", ".join(guests)
    print(f"Enter: NODE COMMAND (nodes: {names}); quit stops the lab.")
    while True:
        try:
            line = input("lab> ").strip()
        except EOFError:
            return
        if line in {"quit", "exit"}:
            return
        name, separator, command = line.partition(" ")
        if name not in guests or not separator:
            print(f"Expected NODE COMMAND with NODE one of: {names}")
            continue
        response = guests[name].execute(command, check=False)
        print(response["stdout"], end="")
        print(response["stderr"], end="")
        print(f"exit status: {response['status']}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--interactive", action="store_true")
    parser.add_argument("--accel", choices=["auto", "kvm", "tcg"], default="auto")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("--cpus", help="pin every guest to these host CPUs, e.g. 0-7")
    parser.add_argument("--load-guard", action="store_true", help="refuse to run on a busy host")
    parser.add_argument("--force", action="store_true", help="run despite --load-guard")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    load1, nproc = hostguard.host_state()
    cpus = None
    if args.cpus:
        try:
            cpus = hostguard.parse_cpus(args.cpus, nproc)
        except hostguard.GuardError as error:
            parser.error(str(error))
    if args.load_guard:
        ok, reason = hostguard.check_load(load1, nproc, args.force)
        if not ok:
            print(f"refusing to run: {reason}", flush=True)
            return 3
    host = (
        f"host: kernel={os.uname().release} load1={load1:.2f} nproc={nproc} "
        f"cpus={args.cpus or 'any'} "
        f"forced={'true' if args.force and args.load_guard else 'false'}\n"
    )
    acceleration = args.accel
    if acceleration == "auto":
        acceleration = "kvm" if os.access("/dev/kvm", os.R_OK | os.W_OK) else "tcg"
    if acceleration == "kvm" and not os.access("/dev/kvm", os.R_OK | os.W_OK):
        parser.error("KVM requested but /dev/kvm is not accessible; use --accel tcg")
    manifest = json.loads(args.manifest.read_text())
    if args.output is None:
        base = Path(os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache")))
        stamp = f"{time.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}"
        output = (base / "frr-microvm" / manifest["name"] / stamp).resolve()
    else:
        output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    (output / "acceleration.txt").write_text(acceleration + "\n")
    work = Path(tempfile.mkdtemp(prefix=f"{manifest['name']}.", dir="/tmp"))
    guests = {}
    logs = []
    status = 1

    def interrupted(signum, frame):
        raise InterruptedError(f"received signal {signum}")

    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGALRM, interrupted)
    signal.alarm(args.timeout)
    try:
        print(f"{manifest['name']}: {acceleration}; evidence: {output}", flush=True)
        for name, executable in manifest["guests"].items():
            log = (output / f"{name}-serial.log").open("w")
            logs.append(log)
            environment = {
                key: value for key, value in os.environ.items() if not key.startswith("QEMU_")
            }
            environment["QEMU_OPTS"] = f"-machine accel={acceleration}"
            command = [executable]
            if cpus is not None:
                command = ["taskset", "-c", ",".join(map(str, cpus)), executable]
            process = subprocess.Popen(
                command, cwd=work, env=environment, stdin=subprocess.DEVNULL,
                stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
            )
            guests[name] = Guest(name, process, work, output)
        for guest in guests.values():
            guest.wait("systemctl is-system-running --wait >/dev/null; true", timeout=300)
        lab_test.run(Lab(guests, manifest, output))
        capture(guests, output)
        if args.interactive:
            signal.alarm(0)
            interact(guests)
        status = 0
        (output / "summary.txt").write_text(f"PASS: {manifest['name']}\n" + host)
    except (Exception, KeyboardInterrupt) as error:
        (output / "summary.txt").write_text(f"FAIL: {manifest['name']}: {error}\n" + host)
        print(f"FAIL: {error}", flush=True)
        if args.interactive and guests and not isinstance(error, KeyboardInterrupt):
            signal.alarm(0)
            print("The guests are still up for debugging.", flush=True)
            try:
                interact(guests)
            except Exception as interact_error:
                print(f"interactive session ended: {interact_error}", flush=True)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if status:
            capture(guests, output)
        for guest in guests.values():
            guest.close()
            try:
                os.killpg(guest.process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        for guest in guests.values():
            try:
                guest.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(guest.process.pid, signal.SIGKILL)
                guest.process.wait()
        for log in logs:
            log.close()
        shutil.rmtree(work)
    print((output / "summary.txt").read_text(), end="", flush=True)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
