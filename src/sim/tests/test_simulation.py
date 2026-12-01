import argparse
import csv
import dataclasses
import json
import math
import random
import statistics
import subprocess
import sys
from collections import Counter, deque
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import simulation
from peer import Peer, FREE_RIDER

CFG = dataclasses.replace(simulation.cfg, n_pieces=10, keep_piece_log=True)    # small file: tests stay fast;
                                                                                # the log lets them check transfers
SIM = simulation.sim


def small(**kw):
    return {**SIM, "n_expected": 60, **kw}


def reachable(start):
    seen, todo = {start}, deque([start])
    while todo:
        for n in todo.popleft().neighbors:
            if n not in seen:
                seen.add(n)
                todo.append(n)
    return seen


def run_until_done(env, m, sim):
    env.run(until=env.any_of([m.all_done, env.timeout(sim["until"])]))


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_overlay_limits(seed):
    _, _, swarm, out = simulation.build(CFG, SIM, seed)
    for p in swarm:
        assert p not in p.neighbors
        assert len(p.neighbors) <= SIM["n_neighbors"]
        assert len(out[p]) <= SIM["max_initiate"]
        assert out[p] <= p.neighbors
        for q in p.neighbors:
            assert p in q.neighbors                         # connections are symmetric
            assert (q in out[p]) != (p in out[q])           # opened by exactly one side
    assert reachable(swarm[0]) == set(swarm)                # every leecher can get pieces from the seed


def test_overlay_small_swarm_is_full_mesh():
    sim = {**SIM, "n_expected": 20}                          # 21 peers < n_neighbors
    _, _, swarm, _ = simulation.build(CFG, sim, 0)
    for p in swarm:
        assert p.neighbors == set(swarm) - {p}


def test_overlay_initiate_cap_binds():
    sim = {**SIM, "max_initiate": 3}
    _, _, swarm, out = simulation.build(CFG, sim, 0)
    assert max(len(out[p]) for p in swarm) == 3
    assert all(len(p.neighbors) <= SIM["n_neighbors"] for p in swarm)


def test_full_run():
    rows, series, _ = simulation.run_one(CFG, SIM, 0)
    leechers = [r for r in rows if r["kind"] == "leecher"]
    seeds = [r for r in rows if r["kind"] == "seed"]
    assert len(leechers) == SIM["n_expected"] and len(seeds) == SIM["n_seeds"]
    assert all(r["ct"] is not None and r["ct"] > 0 for r in leechers)
    assert all(r["down"] == CFG.n_pieces for r in leechers)
    assert sum(r["up"] for r in rows) == SIM["n_expected"] * CFG.n_pieces
    assert all(r["seed"] == 0 for r in rows)

    assert series and series[0]["t"] == 0
    assert [s["t"] for s in series] == sorted(s["t"] for s in series)
    assert series[0]["n_leechers"] == SIM["n_expected"]
    assert series[-1]["t"] == max(r["t_complete"] for r in leechers)   # stopped at all_done, final state sampled
    assert series[-1]["n_leechers"] == 0 and series[-1]["n_seeds"] == len(rows)


def test_run_stops_at_horizon():
    rows, series, _ = simulation.run_one(CFG, {**SIM, "until": 3}, 0)
    assert all(r["ct"] is None for r in rows if r["kind"] == "leecher")
    assert series[-1]["t"] == 3


def test_metrics_match_peers(monkeypatch):
    monkeypatch.setattr(Peer, "debug", True)                 # invariants checked on every event
    sim = small()
    env, m, swarm, _ = simulation.build(CFG, sim, 3)
    run_until_done(env, m, sim)
    assert m.all_done.triggered and m.n_done == sim["n_expected"]
    assert m.n_online == len(swarm)
    assert m.n_seeds == len(swarm)
    for piece in range(CFG.n_pieces):
        assert m.replicas[piece] == sum(piece in p.have for p in swarm)
    for p in swarm:
        p.check_invariants()
        r = m.rec[p.pid]
        if r["kind"] == "leecher":
            assert r["t_complete"] == p.stats.completion_time
            assert sorted(piece for _, piece, _ in p.stats.piece_log) == list(range(CFG.n_pieces))
    assert sum(p.stats.bytes_up for p in swarm) == sum(p.stats.bytes_down for p in swarm)


def test_choking_is_exercised(monkeypatch):
    '''Download spans several rechoke rounds: tit-for-tat and optimistic unchoke actually run.'''
    monkeypatch.setattr(Peer, "debug", True)
    cfg = dataclasses.replace(CFG, n_pieces=150)
    sim = small(n_expected=10)
    env, m, swarm, _ = simulation.build(cfg, sim, 4)
    rounds = set()
    orig = Peer._rechoke
    monkeypatch.setattr(Peer, "_rechoke", lambda self, rnd: (rounds.add(env.now), orig(self, rnd))[1])
    run_until_done(env, m, sim)
    assert m.n_done == sim["n_expected"]
    assert len(rounds) > cfg.optimistic_every                    # reaches round optimistic_every: one rotation after t=0
    assert sum(r["via_optimistic"] for r in m.rec.values()) > 0
    for p in swarm:
        p.check_invariants()


def test_determinism():
    run = lambda seed: repr(simulation.run_one(CFG, small(), seed))     # repr: entropy can be nan, and nan != nan
    assert run(5) == run(5)
    assert run(5) != run(6)


def test_random_policy_full_run(monkeypatch):
    monkeypatch.setattr(Peer, "debug", True)
    cfg = dataclasses.replace(CFG, choke_policy="random")
    rows, series, _ = simulation.run_one(cfg, small(), 0)
    assert all(r["ct"] is not None for r in rows if r["kind"] == "leecher")
    assert {r["policy"] for r in rows} == {s["policy"] for s in series} == {"random"}


@pytest.mark.parametrize("policy", ["rarest", "sequential", "random"])
def test_piece_policy_full_run(monkeypatch, policy):
    monkeypatch.setattr(Peer, "debug", True)
    cfg = dataclasses.replace(CFG, piece_policy=policy)
    rows, series, _ = simulation.run_one(cfg, small(), 0)
    assert all(r["ct"] is not None and r["down"] == cfg.n_pieces for r in rows if r["kind"] == "leecher")
    assert {r["piece_policy"] for r in rows} == {s["piece_policy"] for s in series} == {policy}


@pytest.mark.parametrize("change", [{"choke_policy": "random"}, {"piece_policy": "sequential"},
                                    {"piece_policy": "random"}])
def test_policies_share_the_same_overlay(change):
    '''Same seed, same overlay: runs of different policies can be compared pairwise.'''
    edges = lambda c: {p.pid: {q.pid for q in p.neighbors} for p in simulation.build(c, SIM, 0)[2]}
    assert edges(CFG) == edges(dataclasses.replace(CFG, **change))


def test_cli_policy_flag(tmp_path):
    script = Path(simulation.__file__)
    code = ("import sys, dataclasses, simulation as s;"
            "s.cfg = dataclasses.replace(s.cfg, n_pieces=10); s.sim['n_expected'] = 20;"
            f"sys.argv = ['simulation.py', '--seeds', '1', '--jobs', '1', '--policy', 'random', '--piece-policy', 'sequential', '--out', {str(tmp_path)!r}];"
            "s.main()")
    subprocess.run([sys.executable, "-c", code], cwd=script.parent, check=True, capture_output=True)
    conf = json.loads((tmp_path / "config.json").read_text())["cfg"]
    assert conf["choke_policy"] == "random" and conf["piece_policy"] == "sequential"
    peers = list(csv.DictReader(open(tmp_path / "peers.csv")))
    assert {r["policy"] for r in peers} == {"random"} and {r["piece_policy"] for r in peers} == {"sequential"}


def test_cli_capacity_sweep(tmp_path):
    script = Path(simulation.__file__)
    code = ("import sys, dataclasses, simulation as s;"
            "s.cfg = dataclasses.replace(s.cfg, n_pieces=10); s.sim['n_expected'] = 20;"
            "sys.argv = ['simulation.py', '--seeds', '2', '--jobs', '1', '--capacities', '1e6', '500000', '1e6',"
            f" '--out', {str(tmp_path)!r}];"
            "s.main()")
    subprocess.run([sys.executable, "-c", code], cwd=script.parent, check=True, capture_output=True)

    peers = list(csv.DictReader(open(tmp_path / "peers.csv")))
    series = list(csv.DictReader(open(tmp_path / "series.csv")))
    summary = list(csv.DictReader(open(tmp_path / "summary.csv")))
    conf = json.loads((tmp_path / "config.json").read_text())
    assert len(peers) == 2 * 2 * 21                             # the repeated 1e6 runs once
    assert {r["upload_bw"] for r in peers} == {r["upload_bw"] for r in series} == {"500000", "1000000"}
    assert all(r["up_cap"] == r["upload_bw"] for r in peers)    # the capacity reached the peers
    assert conf["sim"]["upload_bw"] == [500000, 1000000]
    assert [int(r["upload_bw"]) for r in summary] == [500000, 1000000]
    assert all(r["kind"] == "leecher" and r["up_cap"] == r["upload_bw"] for r in summary)
    assert all(r["n_runs"] == "2" and r["n_done"] == r["n_peers"] == "40" for r in summary)
    assert float(summary[0]["ct_mean"]) > float(summary[1]["ct_mean"])


def test_summarize_reports_unfinished_leechers():
    row = lambda seed, ct: {"upload_bw": 10, "seed": seed, "kind": "leecher", "up_cap": 10, "ct": ct}
    [s] = simulation.summarize([row(0, 2.0), row(0, 4.0), row(1, 6.0), row(1, None),
                                {"upload_bw": 10, "seed": 0, "kind": "seed", "up_cap": 10, "ct": 0.0}])
    assert (s["n_runs"], s["n_peers"], s["n_done"]) == (2, 4, 3)
    assert s["ct_mean"] == pytest.approx(4.0) and s["ct_max"] == 6.0
    [empty] = simulation.summarize([row(0, None)])
    assert empty["n_done"] == 0 and empty["ct_mean"] is None and empty["ct_max"] is None


def test_summarize_splits_kinds_and_capacities():
    row = lambda kind, cap, ct: {"upload_bw": None, "seed": 0, "kind": kind, "up_cap": cap, "ct": ct}
    rows = [row(FREE_RIDER, 0, 9.0), row("leecher", 500, 4.0), row("leecher", 100, 8.0),
            row("leecher", 500, 6.0), row("seed", 700, None)]
    summary = simulation.summarize(rows)
    assert [(r["kind"], r["up_cap"], r["n_peers"], r["ct_mean"]) for r in summary] == [
        ("leecher", 100, 1, 8.0), ("leecher", 500, 2, 5.0), (FREE_RIDER, 0, 1, 9.0)]


@pytest.mark.parametrize("bad", ["0", "-5", "abc", "inf", "nan"])
def test_capacity_rejects_invalid_values(bad):
    with pytest.raises(argparse.ArgumentTypeError):
        simulation._capacity(bad)


def test_cli_writes_outputs(tmp_path):
    script = Path(simulation.__file__)
    code = ("import runpy, sys, dataclasses, simulation as s;"
            "s.cfg = dataclasses.replace(s.cfg, n_pieces=10); s.sim['n_expected'] = 20;"
            f"sys.argv = ['simulation.py', '--seeds', '2', '--jobs', '1', '--out', {str(tmp_path)!r}];"
            "s.main()")
    subprocess.run([sys.executable, "-c", code], cwd=script.parent, check=True, capture_output=True)

    peers = list(csv.DictReader(open(tmp_path / "peers.csv")))
    series = list(csv.DictReader(open(tmp_path / "series.csv")))
    conf = json.loads((tmp_path / "config.json").read_text())
    assert len(peers) == 2 * 21 and {r["seed"] for r in peers} == {"0", "1"}
    assert {r["seed"] for r in series} == {"0", "1"}
    assert conf["seeds"] == [0, 1] and conf["cfg"]["n_pieces"] == 10
    pieces = list(csv.DictReader(open(tmp_path / "pieces.csv")))
    assert {r["seed"] for r in pieces} == {"0", "1"} and conf["sim"]["piece_dt"] == simulation.sim["piece_dt"]


# --- staggered arrivals ---

def test_arrival_times():
    n = 500
    sim = lambda kind, **kw: {**SIM, "n_expected": n, "arrivals": kind, **kw}
    times = lambda kind, **kw: simulation.arrival_times(sim(kind, **kw), random.Random(1))
    assert times("flash") == [0.0] * n
    assert times("constant", arrival_rate=2) == [k / 2 for k in range(1, n + 1)]
    for kind, kw in [("poisson", {"arrival_rate": 2}), ("uniform", {"arrival_window": 100}),
                     ("decay", {"arrival_tau": 30})]:
        t = times(kind, **kw)
        assert len(t) == n and t == sorted(t) and t[0] >= 0
        assert t == times(kind, **kw)                               # same rng seed, same times
    poisson = times("poisson", arrival_rate=2)
    gaps = [b - a for a, b in zip([0.0] + poisson, poisson)]
    assert statistics.mean(gaps) == pytest.approx(0.5, rel=0.15)    # exponential gaps with mean 1/rate
    assert max(times("uniform", arrival_window=100)) <= 100
    assert statistics.mean(times("uniform", arrival_window=100)) == pytest.approx(50, abs=5)
    assert statistics.mean(times("decay", arrival_tau=30)) == pytest.approx(30, rel=0.15)


@pytest.mark.parametrize("kind, param", [("poisson", {"arrival_rate": 4}), ("constant", {"arrival_rate": 4}),
                                         ("uniform", {"arrival_window": 15}), ("decay", {"arrival_tau": 5})])
def test_staggered_arrivals_full_run(monkeypatch, kind, param):
    monkeypatch.setattr(Peer, "debug", True)
    sim = small(arrivals=kind, **param)
    env, m, swarm, out = simulation.build(CFG, sim, 0)
    assert len(swarm) == sim["n_seeds"]                             # the other peers join during the run
    run_until_done(env, m, sim)
    assert m.all_done.triggered and m.n_done == sim["n_expected"]
    non_seed = [p for p in swarm if p.kind != "seed"]
    expected = simulation.arrival_times(sim, random.Random("arrivals-0"))
    assert [p.stats.arrival_time for p in non_seed] == pytest.approx(expected)
    for p in swarm:
        # out[p] keeps every connection p ever opened (refills add more): the cap is on the open ones
        assert len(p.neighbors) <= sim["n_neighbors"] and len(out[p] & p.neighbors) <= sim["max_initiate"]
        p.check_invariants()
        r = m.rec[p.pid]
        if r["kind"] != "seed":
            assert r["t_arrival"] == p.stats.arrival_time
            assert r["ct"] == pytest.approx(r["t_complete"] - r["t_arrival"]) and r["ct"] > 0


# --- free-riders ---

@pytest.mark.parametrize("fraction, n, expected", [(0.0, 200, 0), (0.25, 20, 5), (0.5, 5, 3), (0.1, 24, 2),
                                                   (1.0, 7, 7)])
def test_free_rider_count(fraction, n, expected):
    assert simulation.free_rider_count(fraction, n) == expected


def test_free_riders_full_run(monkeypatch):
    monkeypatch.setattr(Peer, "debug", True)
    sim = small(n_expected=20, free_riders=0.25)
    env, m, swarm, _ = simulation.build(CFG, sim, 0)
    run_until_done(env, m, sim)
    rows = list(m.rec.values())
    fr = [r for r in rows if r["kind"] == FREE_RIDER]
    assert len(fr) == 5 and sum(r["kind"] == "leecher" for r in rows) == 15
    assert all(r["ct"] is not None for r in rows if r["kind"] != "seed")
    assert all(r["up"] == 0 and r["up_cap"] == 0 for r in fr)
    gone = [p for p in swarm if p.kind == FREE_RIDER]
    assert all(not p.alive and p.stats.departure_time == p.stats.completion_time for p in gone)
    assert m.n_online == len(swarm) - len(gone)
    for piece in range(CFG.n_pieces):
        assert m.replicas[piece] == sum(piece in p.have for p in swarm if p.alive)
    gone_ids = {p.pid for p in gone}
    assert all(src not in gone_ids for p in swarm for _, _, src in p.stats.piece_log)


# --- heterogeneous capacities ---

@pytest.mark.parametrize("n, fractions, expected", [
    (10, [0.5, 0.5], [5, 5]),
    (15, [0.5, 0.3, 0.2], [8, 4, 3]),       # 7.5, 4.5, 3: the item left over goes to the first tie
    (7, [1 / 3, 1 / 3, 1 / 3], [3, 2, 2]),
    (3, [0.9, 0.1], [3, 0]),
])
def test_split_counts(n, fractions, expected):
    assert simulation.split_counts(n, fractions) == expected


@pytest.mark.parametrize("classes", [[], [(1, 0.5), (1, 0.5)], [(1, 0.5), (2, 0.4)], [(0, 1.0)], [(1, 1.5)]])
def test_invalid_capacity_classes(classes):
    with pytest.raises(ValueError):
        simulation.validate_capacity_classes(classes)


def test_capacity_classes_split_exactly_among_honest_leechers():
    classes = [(250000, 0.5), (1000000, 0.3), (5000000, 0.2)]
    _, m, _, _ = simulation.build(CFG, small(n_expected=20, free_riders=0.25, capacity_classes=classes), 0)
    rows = list(m.rec.values())
    assert Counter(r["up_cap"] for r in rows if r["kind"] == "leecher") == {250000: 8, 1000000: 4, 5000000: 3}
    assert {r["up_cap"] for r in rows if r["kind"] == FREE_RIDER} == {0}
    assert [r["up_cap"] for r in rows if r["kind"] == "seed"] == [SIM["upload_bw"]]
    assert {r["capacity_classes"] for r in rows} == {"250000:0.5 1000000:0.3 5000000:0.2"}
    assert {r["upload_bw"] for r in rows} == {None}


def test_seed_capacity():
    _, m, _, _ = simulation.build(CFG, small(n_seeds=2, seed_capacity=3000000), 0)
    assert {(r["kind"], r["up_cap"]) for r in m.rec.values()} == {("seed", 3000000), ("leecher", SIM["upload_bw"])}


@pytest.mark.parametrize("change", [{"choke_policy": "random"}, {"piece_policy": "sequential"}])
def test_policies_share_free_riders_capacities_and_arrivals(change):
    '''Same seed: the same peers are free-riders, with the same capacities and arrival times.'''
    sim = small(n_expected=30, free_riders=0.2, capacity_classes=[(500000, 0.5), (2000000, 0.5)],
                arrivals="poisson", arrival_rate=5)
    setup = lambda c: [(r["peer"], r["kind"], r["up_cap"], r["t_arrival"]) for r in simulation.run_one(c, sim, 0)[0]]
    assert setup(CFG) == setup(dataclasses.replace(CFG, **change))


def test_run_parameters_in_both_csv_files():
    rows, series, _ = simulation.run_one(CFG, small(n_expected=10, n_seeds=2), 0)
    assert {r["n_initial_seeds"] for r in rows} == {s["n_initial_seeds"] for s in series} == {2}
    assert {r["n_expected"] for r in rows} == {s["n_expected"] for s in series} == {10}
    assert {r["n_pieces"] for r in rows} == {s["n_pieces"] for s in series} == {CFG.n_pieces}
    assert series[-1]["n_seeds"] == 12                              # seeds online at the end: 2 + 10 completed


# --- command line ---

def run_cli(tmp_path, *args, check=True):
    script = Path(simulation.__file__)
    code = ("import sys, dataclasses, simulation as s;"
            "s.cfg = dataclasses.replace(s.cfg, n_pieces=10);"
            f"sys.argv = ['simulation.py', '--jobs', '1', '--out', {str(tmp_path)!r}, *{list(args)!r}];"
            "s.main()")
    return subprocess.run([sys.executable, "-c", code], cwd=script.parent, check=check, capture_output=True, text=True)


def test_cli_n_pieces(tmp_path):
    run_cli(tmp_path, "--seeds", "1", "--n-expected", "5", "--n-pieces", "7")
    assert json.loads((tmp_path / "config.json").read_text())["cfg"]["n_pieces"] == 7
    peers = list(csv.DictReader(open(tmp_path / "peers.csv")))
    assert {r["n_pieces"] for r in peers} == {"7"}
    assert all(r["down"] == "7" for r in peers if r["kind"] == "leecher")


def test_cli_new_options(tmp_path):
    run_cli(tmp_path, "--seeds", "1", "--n-expected", "20", "--n-seeds", "2", "--until", "500",
            "--free-riders", "0.25", "--capacity-classes", "5e5:0.6", "2e6:0.4", "--seed-capacity", "3e6",
            "--arrivals", "uniform", "--arrival-window", "5")
    conf = json.loads((tmp_path / "config.json").read_text())["sim"]
    assert (conf["n_expected"], conf["n_seeds"], conf["until"], conf["free_riders"]) == (20, 2, 500, 0.25)
    assert conf["capacity_classes"] == [[500000, 0.6], [2000000, 0.4]] and conf["seed_capacity"] == 3000000
    assert conf["upload_bw"] is None
    assert (conf["arrivals"], conf["arrival_window"]) == ("uniform", 5)
    peers = list(csv.DictReader(open(tmp_path / "peers.csv")))
    assert Counter(r["kind"] for r in peers) == {"seed": 2, "leecher": 15, FREE_RIDER: 5}
    assert Counter(r["up_cap"] for r in peers if r["kind"] == "leecher") == {"500000": 9, "2000000": 6}
    assert {r["up_cap"] for r in peers if r["kind"] == "seed"} == {"3000000"}
    assert all(0 <= float(r["t_arrival"]) <= 5 for r in peers if r["kind"] != "seed")
    assert {r["arrivals"] for r in peers} == {"uniform"} and {r["arrival_param"] for r in peers} == {"5.0"}
    summary = list(csv.DictReader(open(tmp_path / "summary.csv")))
    assert [(r["kind"], r["up_cap"], r["n_peers"], r["n_done"]) for r in summary] == [
        ("leecher", "500000", "9", "9"), ("leecher", "2000000", "6", "6"), (FREE_RIDER, "0", "5", "5")]


@pytest.mark.parametrize("args", [
    ["--arrivals", "poisson"],                                          # missing --arrival-rate
    ["--arrival-rate", "2"],                                            # not used by the default flash crowd
    ["--arrivals", "uniform", "--arrival-window", "5", "--arrival-rate", "2"],
    ["--capacities", "1e6", "--capacity-classes", "1e6:1"],
    ["--capacity-classes", "1e6:0.5", "2e6:0.4"],                       # fractions do not sum to 1
    ["--capacity-classes", "1e6"],                                      # no fraction
    ["--free-riders", "1.5"],
    ["--n-seeds", "0"],
    ["--n-expected", "-3"],
    ["--n-pieces", "0"],
    ["--until", "inf"],
    ["--seeding", "60"],                                                # no fraction
    ["--seeding", "5:0.5", "300:0.4"],                                  # fractions do not sum to 1
    ["--seeding", "5:0.5", "5:0.5"],                                    # same class twice
    ["--seeding", "-1:1"],
    ["--seeding", "nan:1"],
    ["--min-neighbors", "-1"],
])
def test_cli_rejects_invalid_options(tmp_path, args):
    res = run_cli(tmp_path, "--seeds", "1", *args, check=False)
    assert res.returncode == 2 and "error" in res.stderr


# --- seeding after completion and neighbor refill ---

def no_complete_pairs(swarm):
    return all(not (p.is_complete() and q.is_complete()) for p in swarm if p.alive for q in p.neighbors)


def test_seeding_times_split_and_draw():
    sim = {**SIM, "seeding": [(0, 0.5), (math.inf, 0.25), (100, 0.25)]}
    times = simulation.seeding_times(sim, 8, random.Random(0))
    assert Counter(mean for mean, _ in times) == {0: 4, math.inf: 2, 100: 2}
    for mean, t in times:
        assert t == mean if mean in (0, math.inf) else 0 < t < math.inf
    many = simulation.seeding_times({**SIM, "seeding": [(100, 1)]}, 20000, random.Random(1))
    assert statistics.mean(t for _, t in many) == pytest.approx(100, rel=0.03)    # exponential with that mean
    assert simulation.seeding_times(SIM, 3, random.Random(0)) == [(math.inf, math.inf)] * 3


@pytest.mark.parametrize("classes", [[], [(5, 0.5), (5, 0.5)], [(5, 0.5), (60, 0.4)], [(-1, 1.0)],
                                     [(math.nan, 1.0)], [(5, 1.5)]])
def test_invalid_seeding_classes(classes):
    with pytest.raises(ValueError):
        simulation.validate_seeding_classes(classes)


def test_leechers_never_leave_by_default():
    rows, _, _ = simulation.run_one(CFG, small(n_expected=20), 0)
    leechers = [r for r in rows if r["kind"] == "leecher"]
    assert all(r["t_leave"] is None and r["seed_class"] == r["seed_time"] == math.inf for r in leechers)
    assert {r["seeding"] for r in rows} == {None} and {r["min_neighbors"] for r in rows} == {SIM["min_neighbors"]}


def test_seeding_applies_to_honest_leechers_only(monkeypatch):
    monkeypatch.setattr(Peer, "debug", True)
    sim = small(n_expected=40, free_riders=0.25, seeding=[(0, 0.5), (math.inf, 0.5)])
    env, m, swarm, _ = simulation.build(CFG, sim, 0)
    run_until_done(env, m, sim)
    rec = m.rec
    honest = [p for p in swarm if p.kind == "leecher"]
    assert Counter(rec[p.pid]["seed_class"] for p in honest) == {0: 15, math.inf: 15}
    for p in swarm:
        r = rec[p.pid]
        if p.kind == FREE_RIDER:                                    # unchanged: leaves right after completing
            assert r["seed_class"] is None and r["t_leave"] == r["t_complete"] and not p.alive
        elif p.kind == "seed":                                      # the initial seed never leaves
            assert r["seed_class"] is None and r["t_leave"] is None and p.alive
        elif r["seed_class"] == 0:
            assert r["t_leave"] == r["t_complete"] and not p.alive
        else:
            assert r["t_leave"] is None and p.alive
    assert all(rec[p.pid]["up_seeding"] == 0 for p in swarm if p.kind in ("seed", FREE_RIDER))
    assert sum(rec[p.pid]["up_seeding"] for p in honest) > 0      # the peers that stayed served others
    assert m.n_online == sum(p.alive for p in swarm)
    assert m.n_seeds == sum(p.alive and p.is_complete() for p in swarm)
    for piece in range(CFG.n_pieces):
        assert m.replicas[piece] == sum(piece in p.have for p in swarm if p.alive)
    assert no_complete_pairs(swarm)


def test_churn_full_run_keeps_the_overlay_consistent(monkeypatch):
    '''Staggered arrivals + departures: never a link to a peer that left, never two complete peers linked.'''
    monkeypatch.setattr(Peer, "debug", True)
    sim = small(n_expected=50, n_seeds=2, arrivals="poisson", arrival_rate=5, free_riders=0.1,
                seeding=[(2, 0.8), (30, 0.2)])
    env, m, swarm, out = simulation.build(CFG, sim, 1)

    def checker():
        while True:
            for p in swarm:
                if p.alive:
                    assert all(q.alive for q in p.neighbors)
                    assert len(p.neighbors) <= sim["n_neighbors"]
                    assert len(out[p] & p.neighbors) <= sim["max_initiate"]
                    p.check_invariants()
            assert no_complete_pairs(swarm)
            yield env.timeout(0.5)

    env.process(checker())
    run_until_done(env, m, sim)
    assert m.n_done == sim["n_expected"]
    assert any(m.rec[p.pid]["t_leave"] is not None for p in swarm if p.kind == "leecher")


@pytest.mark.parametrize("min_neighbors", [0, 20])
def test_refill_after_departures(min_neighbors):
    sim = small(n_expected=80, min_neighbors=min_neighbors)
    env, m, swarm, _ = simulation.build(CFG, sim, 0)
    p = swarm[5]
    before = len(p.neighbors)
    leavers = sorted((q for q in p.neighbors if q.kind == "leecher"), key=lambda q: q.pid)[:before - 10]

    def depart():
        yield env.timeout(0.5)
        for q in leavers:
            q.leave()

    env.process(depart())
    env.run(until=0.6)
    if min_neighbors:
        assert len(p.neighbors) >= min_neighbors                  # refilled from the tracker
        assert all(q.alive for q in p.neighbors)
        lost_some = [q for q in swarm if q.alive and any(l in q.neighbors for l in leavers)]
        assert not lost_some
    else:
        assert len(p.neighbors) == 10                               # no refill: the losses stay


def test_seeding_is_deterministic_and_shared_across_policies():
    sim = small(n_expected=30, free_riders=0.2, seeding=[(1, 0.7), (math.inf, 0.3)], arrivals="poisson",
                arrival_rate=5)
    setup = lambda c: [(r["peer"], r["kind"], r["seed_class"], r["seed_time"]) for r in simulation.run_one(c, sim, 0)[0]]
    assert setup(CFG) == setup(dataclasses.replace(CFG, choke_policy="random"))
    run = lambda: repr(simulation.run_one(CFG, sim, 2))
    assert run() == run()


def test_cli_seeding_and_min_neighbors(tmp_path):
    run_cli(tmp_path, "--seeds", "1", "--n-expected", "20", "--free-riders", "0.25",
            "--seeding", "0:0.6", "inf:0.4", "--min-neighbors", "10")
    conf = json.loads((tmp_path / "config.json").read_text())["sim"]
    assert conf["seeding"] == [[0, 0.6], [math.inf, 0.4]] and conf["min_neighbors"] == 10
    peers = list(csv.DictReader(open(tmp_path / "peers.csv")))
    assert {r["seeding"] for r in peers} == {"0:0.6 inf:0.4"} and {r["min_neighbors"] for r in peers} == {"10"}
    honest = [r for r in peers if r["kind"] == "leecher"]
    assert Counter(float(r["seed_class"]) for r in honest) == {0: 9, math.inf: 6}
    assert all(r["t_leave"] == r["t_complete"] for r in honest if float(r["seed_class"]) == 0)
    assert all(r["t_leave"] == "" for r in honest if r["seed_class"] == "inf")
    assert all(r["t_leave"] == r["t_complete"] and r["seed_class"] == "" for r in peers if r["kind"] == FREE_RIDER)


# --- per-piece snapshots (pieces.csv) ---

def test_piece_snapshots_match_the_peers():
    '''Each snapshot counts, per piece, the honest leechers and free-riders online and still downloading.'''
    sim = small(n_expected=40, free_riders=0.3, seeding=[(1, 0.6), (math.inf, 0.4)], arrivals="poisson",
                arrival_rate=8)
    env, m, swarm, _ = simulation.build(CFG, sim, 2)
    checked = 0
    while not m.all_done.triggered:
        env.run(until=env.now + 0.5)
        m.sample_pieces()
        snap = m.pieces[-1]
        online = [p for p in swarm if p.alive]
        downloading = [p for p in online if not p.is_complete()]
        honest = [p for p in downloading if p.kind != FREE_RIDER]
        free = [p for p in downloading if p.kind == FREE_RIDER]
        assert snap["n_seeds"] == len(online) - len(downloading)
        assert (snap["n_honest"], snap["n_freeriders"]) == (len(honest), len(free))
        counts = lambda peers: [sum(i in p.have for p in peers) for i in range(CFG.n_pieces)]
        assert [int(c) for c in snap["honest"].split()] == counts(honest)
        assert [int(c) for c in snap["freerider"].split()] == counts(free)
        checked += bool(honest and free)
    assert checked >= 3                                     # both kinds were downloading in several snapshots


def test_piece_snapshots_every_piece_dt():
    _, _, pieces = simulation.run_one(CFG, small(piece_dt=0.5), 0)
    assert [p["t"] for p in pieces] == [k * 0.5 for k in range(len(pieces))] and len(pieces) > 2
    assert all(len(p["honest"].split()) == len(p["freerider"].split()) == CFG.n_pieces for p in pieces)
    _, _, none = simulation.run_one(CFG, small(piece_dt=0), 0)
    assert none == []


def test_piece_log_is_off_in_runs_and_changes_nothing():
    '''The simulation does not keep the per-peer receive log (memory); turning it on changes no result.'''
    assert simulation.cfg.keep_piece_log is False
    sim = small(n_expected=30, free_riders=0.2, seeding=[(1, 0.5), (math.inf, 0.5)], arrivals="poisson",
                arrival_rate=5, piece_dt=0.5)
    on = simulation.run_one(CFG, sim, 1)
    off = simulation.run_one(dataclasses.replace(CFG, keep_piece_log=False), sim, 1)
    assert repr(on) == repr(off)                                # repr: entropy can be nan, and nan != nan
