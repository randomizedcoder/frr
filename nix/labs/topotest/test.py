"""Run the topotest named by extra.topotest as root in the guest.

The test tree (extra.tree) is copied out of the read-only store, pytest
runs in the background because one agent command is limited to two
minutes, and the lab passes if pytest exits 0. The pytest output is
printed and kept with the evidence.
"""

# wait_for is injected by runner.py
CAPTURE = {
    "pytest-output": "tail -n 400 /root/pytest.log",
    "topotests-logs": "find /tmp/topotests -maxdepth 1 -type f -exec tail -n 100 {} + 2>/dev/null",
}


def run(lab):
    guest = lab["host"]
    topotest = lab.extra["topotest"]

    guest.succeed(
        f"rm -rf /root/topotests /root/pytest.rc && cp -r {lab.extra['tree']} /root/topotests"
        " && chmod -R u+w /root/topotests"
    )
    guest.succeed(
        f"cd /root/topotests/{topotest} && (nohup bash -c"
        " 'pytest -v -p no:cacheprovider . > /root/pytest.log 2>&1; echo $? > /root/pytest.rc'"
        " > /dev/null 2>&1 < /dev/null &)"
    )
    guest.wait("test -f /root/pytest.rc", timeout=1200)

    print(guest.succeed("grep -E 'PASSED|FAILED|ERROR|SKIPPED|^=' /root/pytest.log || true"), flush=True)
    status = guest.succeed("cat /root/pytest.rc").strip()
    if status != "0":
        # The first failure in full; the rest usually repeat it.
        print(guest.succeed("sed -n '/^=* \\(ERRORS\\|FAILURES\\) =*$/,/^_* .* _*$/{p}' /root/pytest.log | head -n 4; awk '/^_+ .* _+$/{n++} n==1' /root/pytest.log | tail -n 60"), flush=True)
    assert status == "0", f"{topotest}: pytest exited {status}; see host-pytest-output"
