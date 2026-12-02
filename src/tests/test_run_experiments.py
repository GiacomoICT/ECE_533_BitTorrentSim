import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import run_experiments as rx


@pytest.mark.parametrize("tokens, expected", [
    ([], [1, 2, 3, 4, 5, 6, 7, 8]),                     # nothing chosen: every experiment
    (["1", "4", "5"], [1, 4, 5]),
    (["[1", "4", "5]"], [1, 4, 5]),                     # what a shell passes for [1 4 5]
    (["[1,4,5]"], [1, 4, 5]),
    (["5,1", "4"], [1, 4, 5]),                          # any order, sorted
    (["7", "7", "free_riders"], [7]),                   # duplicates count once
    (["Flash-Crowd", "departures"], [5, 8]),            # names, case and - vs _ ignored
    (["ablation"], [1, 2, 3, 4]),                       # packets
    (["Conditions"], [5, 6, 7, 8]),
    (["conditions", "1"], [1, 5, 6, 7, 8]),             # packets and experiments mixed
])
def test_select_experiments(tokens, expected):
    assert rx.select_experiments(tokens) == expected


@pytest.mark.parametrize("tokens", [["0"], ["9"], ["1", "x"], ["free riders"], ["-1"], ["packet"]])
def test_select_experiments_rejects_unknown(tokens):
    with pytest.raises(ValueError):
        rx.select_experiments(tokens)


def test_packets_split_the_experiments():
    members = [n for _, exps in rx.PACKETS.values() for n in exps]
    assert sorted(members) == list(rx.EXPERIMENTS)      # every experiment in exactly one packet
    assert not set(rx.PACKETS) & {name for name, _ in rx.EXPERIMENTS.values()}     # no name clash


def test_ablation_baseline_and_standard_swarm():
    '''The ablation starts from random peers and pieces without free riders; every condition from the standard swarm.'''
    base = rx.options("random_random_fr0")
    assert (base["--policy"], base["--piece-policy"], base["--free-riders"]) == ("random", "random", "0")
    for n in rx.PACKETS["ablation"][1]:
        assert rx.EXPERIMENTS[n][1][0] in ("random_random_fr0", "random_random_fr25", "random_random_fr25_cap15_60_25")
    for n in rx.PACKETS["conditions"][1]:
        assert "tft_rarest_fr25" in rx.EXPERIMENTS[n][1]
    std = rx.options("tft_rarest_fr25")
    assert (std["--policy"], std["--piece-policy"], std["--free-riders"]) == ("tft", "rarest", "0.25")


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


def test_peer_selection_runs_differ_only_in_policy():
    '''Experiment 4 simulates both its runs (no reference borrowed from another experiment), with its own capacities.'''
    ref, tft = (rx.options(r) for r in rx.EXPERIMENTS[4][1])
    assert (ref["--policy"], tft["--policy"]) == ("random", "tft")
    assert ref["--capacity-classes"] == tft["--capacity-classes"] == ["250e3:0.15", "500e3:0.6", "1e6:0.25"]
    assert {k: v for k, v in ref.items() if k != "--policy"} == {k: v for k, v in tft.items() if k != "--policy"}
    others = {r for n, (_, runs) in rx.EXPERIMENTS.items() if n != 4 for r in runs}
    assert not others & set(rx.EXPERIMENTS[4][1])


@pytest.mark.parametrize("run", ["random_random_fr25_cap15_60_25", "tft_random_fr25_cap15_60_25"])
def test_dry_run_of_one_run(tmp_path, run):
    '''--runs simulates only the named run, and makes the figures of the experiment it belongs to.'''
    res = subprocess.run([sys.executable, str(Path(rx.__file__)), "--runs", run, "--dry-run", "--out", str(tmp_path)],
                         capture_output=True, text=True, check=True)
    sims = [line for line in res.stdout.splitlines() if "simulation.py" in line]
    assert [line.split("--out ")[1].split()[0] for line in sims] == [str(tmp_path / run)]
    assert "250e3:0.15 500e3:0.6 1e6:0.25" in sims[0]
    assert "4_peer_selection" in res.stdout
    assert not any(tmp_path.iterdir())


def test_unknown_run_is_rejected(tmp_path):
    res = subprocess.run([sys.executable, str(Path(rx.__file__)), "--runs", "nope", "--dry-run", "--out", str(tmp_path)],
                         capture_output=True, text=True)
    assert res.returncode != 0 and "unknown run" in res.stderr
