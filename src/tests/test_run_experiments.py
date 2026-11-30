import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import run_experiments as rx


@pytest.mark.parametrize("tokens, expected", [
    ([], [1, 2, 3, 4, 5, 6, 7]),                        # nothing chosen: every experiment
    (["1", "4", "5"], [1, 4, 5]),
    (["[1", "4", "5]"], [1, 4, 5]),                     # what a shell passes for [1 4 5]
    (["[1,4,5]"], [1, 4, 5]),
    (["5,1", "4"], [1, 4, 5]),                          # any order, sorted
    (["4", "4", "free_riders"], [4]),                   # duplicates count once
    (["Flash-Crowd", "departures"], [5, 7]),            # names, case and - vs _ ignored
])
def test_select_experiments(tokens, expected):
    assert rx.select_experiments(tokens) == expected


@pytest.mark.parametrize("tokens", [["0"], ["8"], ["1", "x"], ["free riders"], ["-1"]])
def test_select_experiments_rejects_unknown(tokens):
    with pytest.raises(ValueError):
        rx.select_experiments(tokens)


def test_every_run_belongs_to_an_experiment():
    used = {r for _, runs in rx.EXPERIMENTS.values() for r in runs}
    assert used == set(rx.RUNS)


def test_dry_run_of_one_experiment_runs_only_its_runs(tmp_path):
    res = subprocess.run([sys.executable, str(Path(rx.__file__)), "5", "--dry-run", "--out", str(tmp_path)],
                         capture_output=True, text=True, check=True)
    sims = [line for line in res.stdout.splitlines() if "simulation.py" in line]
    plots = [line for line in res.stdout.splitlines() if "plot_results.py" in line]
    assert sorted(line.split("--out ")[1].split()[0] for line in sims) == sorted(
        str(tmp_path / r) for r in ("tft_rarest_fr25", "tft_rarest_fr25_flash"))
    assert len(plots) == 1 and "5_flash_crowd" in plots[0]
    assert not any(tmp_path.iterdir())                  # a dry run writes nothing
