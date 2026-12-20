"""Table 1.4: verdicts from compare.py."""

import pytest

from compare import median, verdict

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
