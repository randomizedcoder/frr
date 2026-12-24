"""Table 1.4: verdicts from compare.py."""

import json

import pytest

from compare import median, noise_report, report, verdict

GAIN = {"kind": "gain", "bound": 0.8, "reps": 5}
NOREG = {"kind": "noregress", "bound": 1.05, "reps": 5}


def runs(value, n=5):
    return [value] * n


# (tag, description, base, cand, row, noise, expected status, expected note substring)
CASES = [
    ("pos", "gain row met", runs(10.0), runs(7.5), GAIN, 0.03, "PASS", ""),
    ("pos", "no-regression row met", runs(10.0), runs(10.2), NOREG, 0.03, "PASS", ""),
    ("neg", "regression", runs(10.0), runs(11.2), NOREG, 0.03, "FAIL", "bound 1.05"),
    (
        "neg",
        "claimed gain inside the noise",
        runs(10.0),
        runs(9.7),
        GAIN,
        0.05,
        "FAIL",
        "within noise",
    ),
    ("neg", "gain row with a regression", runs(10.0), runs(12.0), GAIN, 0.03, "FAIL", "bound 0.8"),
    ("bound", "gain exactly at the bound", runs(10.0), runs(8.0), GAIN, 0.03, "PASS", ""),
    (
        "bound",
        "no-regression exactly at the bound",
        runs(100.0),
        runs(105.0),
        NOREG,
        0.03,
        "PASS",
        "",
    ),
    (
        "corner",
        "missing repetitions",
        runs(10.0, 3),
        runs(7.0),
        GAIN,
        0.03,
        "INCOMPLETE",
        "3/5 base",
    ),
    ("corner", "ref row (BIRD)", runs(10.0), runs(3.0), {"kind": "ref"}, 0.03, "RECORDED", ""),
    (
        "corner",
        "info row: no verdict",
        runs(10.0),
        runs(30.0),
        {"kind": "info"},
        0.03,
        "RECORDED",
        "",
    ),
]


@pytest.mark.parametrize(
    "tag,description,base,cand,row,noise,status,note", CASES, ids=[f"{c[0]}: {c[1]}" for c in CASES]
)
def test_verdict(tag, description, base, cand, row, noise, status, note):
    v = verdict(base, cand, row, noise)
    assert v.status == status, str(v)
    assert note in v.note
    if status in ("PASS", "FAIL"):
        assert v.ratio is not None and v.noise == noise


def test_corner_even_runs_median():
    """corner: four runs: the median is the mean of the middle two."""
    assert median([1.0, 2.0, 4.0, 100.0]) == 3.0


def write_run(directory, name, data):
    (directory / name).mkdir()
    (directory / name / "result.json").write_text(json.dumps(data))


def test_pos_report_labels_and_info_rows(tmp_path):
    """pos: runs group by label (A/A), the row gets a verdict, other metrics are RECORDED."""
    for i, cpu in enumerate([10.0, 10.2, 9.9, 10.1, 10.0]):
        write_run(tmp_path, f"a-{i}", {"dut": "frr-base", "cpu_s": cpu, "t_sink": 5.0})
        write_run(
            tmp_path,
            f"b-{i}",
            {"dut": "frr-base", "label": "frr-base#2", "cpu_s": cpu, "t_sink": 5.0},
        )
    write_run(tmp_path, "bird", {"dut": "bird2", "cpu_s": 3.0, "t_sink": 2.0})
    table = report(tmp_path, [{"metric": "cpu_s", "kind": "noregress", "bound": 1.05, "reps": 5}])
    lines = table.splitlines()
    cand = next(line for line in lines if line.startswith("cpu_s") and "frr-base#2" in line)
    assert "PASS 1.000x" in cand
    bird = next(line for line in lines if line.startswith("cpu_s") and "bird2" in line)
    assert "RECORDED" in bird and "reference DUT" in bird
    sink = next(line for line in lines if line.startswith("t_sink") and "frr-base#2" in line)
    assert "RECORDED 1.000x" in sink
    assert not any(line.startswith("churn_t") for line in lines)  # no values, no line


CPU_ROW = [{"metric": "cpu_s", "kind": "gain", "bound": 0.8, "reps": 5}]

# (tag, description, rows, cpu_s of each run, gate, expected ok, expected cpu_s status)
NOISE_CASES = [
    ("pos", "quiet bench", CPU_ROW, [10.0, 10.2, 9.9, 10.1], 0.05, True, "PASS"),
    ("neg", "noisy bench", CPU_ROW, [10.0, 12.4, 9.9, 10.1], 0.05, False, "FAIL"),
    ("bound", "spread exactly at the gate", CPU_ROW, [100.0, 105.0, 100.0], 0.05, True, "PASS"),
    ("bound", "spread just over the gate", CPU_ROW, [100.0, 105.1, 100.0], 0.05, False, "FAIL"),
    ("corner", "one run is not a spread", CPU_ROW, [10.0], 0.05, False, "INCOMPLETE"),
    ("corner", "no run has the metric", CPU_ROW, [], 0.05, False, "INCOMPLETE"),
    ("corner", "scenario without rows gates nothing", [], [10.0, 10.0], 0.05, False, "RECORDED"),
]


@pytest.mark.parametrize(
    "tag,description,rows,values,gate,ok,status",
    NOISE_CASES,
    ids=[f"{c[0]}: {c[1]}" for c in NOISE_CASES],
)
def test_noise_report(tmp_path, tag, description, rows, values, gate, ok, status):
    """Runs of both A/A labels are pooled; t_sink is noisy but never gated."""
    for i, cpu in enumerate(values):
        label = "frr-base" if i % 2 == 0 else "frr-base#2"
        run = {"dut": "frr-base", "label": label, "cpu_s": cpu, "t_sink": 1.0 + i}
        write_run(tmp_path, f"r{i}", run)
    if not values:
        write_run(tmp_path, "r0", {"dut": "frr-base", "t_sink": 1.0})
    table, got = noise_report(tmp_path, rows, gate)
    assert got is ok, table
    line = next(line for line in table.splitlines() if line.startswith("cpu_s"))
    assert line.endswith(status), table
    sink = next(line for line in table.splitlines() if line.startswith("t_sink"))
    assert sink.endswith("RECORDED"), table
