"""driver.py: run order and argument checks (no VM)."""

import json

import pytest

import driver

CASES = [
    (
        "pos",
        "two DUTs, interleaved A B A B",
        ["frr-base", "frr-cand"],
        2,
        [
            (1, "frr-base", "frr-base"),
            (1, "frr-cand", "frr-cand"),
            (2, "frr-base", "frr-base"),
            (2, "frr-cand", "frr-cand"),
        ],
    ),
    (
        "pos",
        "A/A: the second frr-base is labelled frr-base#2",
        ["frr-base", "frr-base"],
        1,
        [(1, "frr-base", "frr-base"), (1, "frr-base#2", "frr-base")],
    ),
    ("neg", "unknown DUT", ["frr-base", "quagga"], 1, "unknown DUT 'quagga'"),
    ("neg", "no DUT", [], 1, "at least one DUT"),
    ("bound", "repeat 0", ["frr-base"], 0, "--repeat must be >= 1"),
    ("bound", "repeat 1, one DUT", ["bird2"], 1, [(1, "bird2", "bird2")]),
]


@pytest.mark.parametrize(
    "tag,description,duts,repeat,expected", CASES, ids=[f"{c[0]}: {c[1]}" for c in CASES]
)
def test_schedule(tag, description, duts, repeat, expected):
    if isinstance(expected, str):
        with pytest.raises(driver.UsageError, match=expected):
            driver.schedule(duts, repeat)
        return
    assert driver.schedule(duts, repeat) == expected


@pytest.mark.parametrize(
    "description,argv",
    [
        ("unknown scenario exits 2", ["--scenario", "nope", "--dut", "frr-base"]),
        ("unknown DUT exits 2", ["--scenario", "smoke-10k", "--dut", "x"]),
    ],
    ids=["neg: unknown scenario", "neg: unknown DUT"],
)
def test_cli_usage(tmp_path, capsys, description, argv):
    scenarios = tmp_path / "s.json"
    scenarios.write_text(json.dumps({"smoke-10k": {"rows": []}}))
    with pytest.raises(SystemExit) as exit_info:
        driver.main(["--scenarios", str(scenarios), "--out", str(tmp_path / "o"), *argv])
    assert exit_info.value.code == 2
    assert not (tmp_path / "o").exists()  # refused before any build or run
