import math
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import plot_results

SIM_DIR = Path(__file__).resolve().parents[2] / "sim"
SCRIPT = Path(plot_results.__file__)
FIGURES = ("completion_cdf.png", "availability.png", "freerider_ratio.png", "piece_availability.png", "last_piece.png",
           "honest_entropy.png")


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


def test_piece_moments():
    peer = lambda kind, t: {"kind": kind, "t_complete": "" if t is None else str(t)}
    rows = ([peer("leecher", t) for t in (5, 1, 4, 2, 3, 6, 7, 8, 9, None)]      # 9 of 10 honest leechers done
            + [peer("freerider", t) for t in (20, None, 10, None)] + [peer("seed", None)])
    assert plot_results.piece_moments(rows) == [("10% of honest leechers done", 1.0),
                                                ("50% of honest leechers done", 5.0),
                                                ("90% of honest leechers done", 9.0),
                                                ("50% of free-riders done", 20.0)]
    assert [m for m, _ in plot_results.piece_moments(rows[:8])] == [      # 8 honest, all done, no free-riders
        "10% of honest leechers done", "50% of honest leechers done", "90% of honest leechers done"]


def test_last_piece_waits_honest_leechers_that_finished():
    peer = lambda kind, gap: {"kind": kind, "last_gap": gap}
    rows = [peer("leecher", "3.5"), peer("leecher", "0.5"), peer("leecher", ""),    # "": did not finish
            peer("freerider", "9"), peer("seed", ""), {"kind": "leecher"}]          # no column: older file
    assert plot_results.last_piece_waits(rows) == [0.5, 3.5]


def test_norm_entropy():
    assert plot_results.norm_entropy([3, 3, 3, 3]) == pytest.approx(1.0)
    assert plot_results.norm_entropy([5, 0, 0, 0]) == 0
    assert plot_results.norm_entropy([1, 1, 0, 0]) == pytest.approx(0.5)      # ln 2 / ln 4
    assert math.isnan(plot_results.norm_entropy([0, 0, 0]))


def test_snapshot_entropies_split_honest_and_free_riders(tmp_path):
    '''Honest entropy ignores the free-riders' copies; runs are keyed by (config, (directory, seed)), sorted by time.'''
    (tmp_path / "pieces.csv").write_text("seed,policy,t,honest,freerider\n"
                                         "0,tft,100,1 1 0 0,0 0 2 2\n"
                                         "0,tft,0,0 0 0 0,0 0 0 0\n"
                                         "1,tft,0,2 2 2 2,0 0 0 0\n")
    runs = plot_results.snapshot_entropies([tmp_path, tmp_path / "none"])     # the second has no pieces.csv
    config = ("tft",) + ("",) * (len(plot_results.CONFIG_COLS) - 1)
    assert set(runs) == {(config, (0, "0")), (config, (0, "1"))}
    t, honest, both = runs[(config, (0, "0"))]
    assert t == [0.0, 100.0]
    assert math.isnan(honest[0]) and math.isnan(both[0])                     # nobody downloading at t=0
    assert honest[1] == pytest.approx(0.5)                                   # free-riders' pieces 2 and 3 ignored
    assert both[1] == pytest.approx(plot_results.norm_entropy([1, 1, 2, 2]))
    assert runs[(config, (0, "1"))][1] == [pytest.approx(1.0)]


def test_cli_writes_every_figure(tmp_path):
    simulate(tmp_path / "tft", "--free-riders", "0.25", "--piece-dt", "0.5")
    simulate(tmp_path / "random", "--free-riders", "0.25", "--policy", "random", "--piece-dt", "0.5")
    res = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path / "tft"), str(tmp_path / "random"),
                          "--out", str(tmp_path / "fig")], check=True, capture_output=True, text=True)
    for name in FIGURES:
        assert (tmp_path / "fig" / name).stat().st_size > 0
    assert "freerider_ratio.png" in res.stdout and "piece_availability.png" in res.stdout


def test_cli_skips_ratio_and_pieces_without_data(tmp_path):
    simulate(tmp_path / "run", "--piece-dt", "0")       # no free-riders, no snapshots
    subprocess.run([sys.executable, str(SCRIPT), str(tmp_path / "run"), "--out", str(tmp_path / "fig")],
                   check=True, capture_output=True)
    for name in ("completion_cdf.png", "availability.png", "last_piece.png"):
        assert (tmp_path / "fig" / name).is_file()
    assert not (tmp_path / "fig" / "freerider_ratio.png").exists()
    assert not (tmp_path / "fig" / "piece_availability.png").exists()
    assert not (tmp_path / "fig" / "honest_entropy.png").exists()


def test_cli_rejects_directory_without_csv(tmp_path):
    res = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path)], capture_output=True, text=True)
    assert res.returncode == 2 and "not found" in res.stderr
