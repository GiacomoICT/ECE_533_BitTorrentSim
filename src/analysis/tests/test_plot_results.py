import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import plot_results

SIM_DIR = Path(__file__).resolve().parents[2] / "sim"
SCRIPT = Path(plot_results.__file__)
FIGURES = ("completion_cdf.png", "availability.png", "freerider_ratio.png")


def simulate(out, *args):
    '''Small simulation run (10 pieces, 20 non-seed peers, 2 seeds) written to out.'''
    code = ("import sys, dataclasses, simulation as s;"
            "s.cfg = dataclasses.replace(s.cfg, n_pieces=10);"
            f"sys.argv = ['simulation.py', '--seeds', '2', '--jobs', '1', '--n-expected', '20', '--out', {str(out)!r},"
            f" *{list(args)!r}];"
            "s.main()")
    subprocess.run([sys.executable, "-c", code], cwd=SIM_DIR, check=True, capture_output=True)


def row(run, kind, ct):
    return {"_run": run, "kind": kind, "ct": "" if ct is None else str(ct)}


def test_config_labels_name_only_varying_parameters():
    n = len(plot_results.CONFIG_COLS)
    a = ("tft",) + ("x",) * (n - 1)
    b = ("random",) + ("x",) * (n - 1)
    assert plot_results.config_labels([a, b, a]) == {a: "policy=tft", b: "policy=random"}
    assert plot_results.config_labels([a]) == {a: "all runs"}


def test_completion_cdf_counts_unfinished_leechers():
    rows = [row(0, "leecher", 3.0), row(0, "leecher", 1.0), row(0, "leecher", None), row(0, "freerider", 0.5)]
    times, fracs, n = plot_results.completion_cdf(rows)
    assert (times, n) == ([1.0, 3.0], 3)
    assert fracs == pytest.approx([1 / 3, 2 / 3])


def test_freerider_ratios_per_run():
    rows = [row(0, "leecher", 10.0), row(0, "leecher", 30.0), row(0, "freerider", 30.0),
            row(1, "leecher", 10.0), row(1, "freerider", 15.0), row(1, "freerider", None),
            row(2, "leecher", 10.0), row(2, "freerider", None),             # no free-rider finished: no ratio
            row(3, "leecher", 10.0), row(3, "seed", None)]                  # no free-riders: no ratio
    ratios, done, total = plot_results.freerider_ratios(rows)
    assert sorted(ratios) == pytest.approx([1.5, 1.5])
    assert (done, total) == (2, 4)


def test_cli_writes_the_three_figures(tmp_path):
    simulate(tmp_path / "tft", "--free-riders", "0.25")
    simulate(tmp_path / "random", "--free-riders", "0.25", "--policy", "random")
    res = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path / "tft"), str(tmp_path / "random"),
                          "--out", str(tmp_path / "fig")], check=True, capture_output=True, text=True)
    for name in FIGURES:
        assert (tmp_path / "fig" / name).stat().st_size > 0
    assert "freerider_ratio.png" in res.stdout


def test_cli_skips_ratio_without_free_riders(tmp_path):
    simulate(tmp_path / "run")
    subprocess.run([sys.executable, str(SCRIPT), str(tmp_path / "run"), "--out", str(tmp_path / "fig")],
                   check=True, capture_output=True)
    assert (tmp_path / "fig" / "completion_cdf.png").is_file() and (tmp_path / "fig" / "availability.png").is_file()
    assert not (tmp_path / "fig" / "freerider_ratio.png").exists()


def test_cli_rejects_directory_without_csv(tmp_path):
    res = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path)], capture_output=True, text=True)
    assert res.returncode == 2 and "not found" in res.stderr
