"""
    Script starting the simulation.

    1) Create the seeds and the non-seed peers (honest leechers and free-riders)
    2) Let the non-seed peers join: all at t=0 (flash crowd) or staggered in time, see arrival_times()
    3) Let them leave: free-riders as soon as they complete, honest leechers after a seeding time
       drawn from their seeding class (see seeding_times()); the initial seeds never leave.
       Peers that lose too many neighbors get new ones from the tracker (see Tracker)
    4) Collect statistics

    Usage (from anywhere, with the project venv):
        python src/sim/simulation.py                 # 5 seeds, results/<timestamp>/
        python src/sim/simulation.py --seeds 10 --jobs 4 --out results/tft
        python src/sim/simulation.py --seeds 10 --policy random --out results/random
        python src/sim/simulation.py --seeds 10 --piece-policy sequential --out results/sequential
        python src/sim/simulation.py --seeds 10 --capacities 250e3 500e3 1e6 2e6 --out results/sweep
        python src/sim/simulation.py --seeds 10 --free-riders 0.2 --out results/fr_tft
        python src/sim/simulation.py --seeds 10 --arrivals poisson --arrival-rate 2 --out results/poisson
        python src/sim/simulation.py --seeds 10 --capacity-classes 250e3:0.5 1e6:0.3 5e6:0.2 --out results/classes
        python src/sim/simulation.py --seeds 10 --arrivals poisson --arrival-rate 2 --seeding 5:0.83 300:0.17 --out results/churn

    Writes peers.csv (one row per peer per seed), series.csv (one row per sample per seed),
    pieces.csv (per-piece copies held by honest leechers and free-riders, one row per snapshot per seed),
    summary.csv (one row per run capacity, peer kind and peer capacity) and config.json
    (the cfg and sim used) into the output directory. See src/USAGE.md for every option.
"""
import argparse, csv, dataclasses, json, math, os, statistics, time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from pathlib import Path

import metrics, simpy, peer, random


# Protocol parameters, read by every Peer (must be a peer.Config, Peer uses attribute access)
cfg = peer.Config(
        n_regular_unchoke=4,
        n_pieces=200,               # 200 x 256 KiB = 50 MiB: downloads last several rechoke rounds
        block_size=16384,
        share_idle_bandwidth=True,
        rechoke_interval=10,        # seconds, as in BitTorrent
        optimistic_every=3,         # rechoke rounds -> optimistic unchoke rotates every 30 s
        piece_size=262144,
        keep_piece_log=False,       # per-peer receive log, read only by the tests: saves ~half the memory
)

# Simulation-level parameters (not part of peer.Config)
sim = {
        "n_expected": 200,          # non-seed peers joining the run (honest leechers + free-riders)
        "n_seeds": 1,               # peers starting with every piece
        "upload_bw": 1000000,       # bytes/s of every honest leecher, unless capacity_classes is set
        "seed_capacity": None,      # bytes/s of the seeds; None = same as upload_bw
        "capacity_classes": None,   # [(bytes/s, fraction), ...] split exactly among the honest leechers, or None
        "free_riders": 0.0,         # fraction of the n_expected non-seed peers that never upload
        "arrivals": "flash",        # arrival process of the non-seed peers, one of ARRIVALS
        "arrival_rate": None,       # peers/s, used by "poisson" and "constant"
        "arrival_window": None,     # seconds, used by "uniform"
        "arrival_tau": None,        # seconds, used by "decay"
        "seeding": None,            # [(mean seconds, fraction), ...] seeding classes of the honest leechers;
                                    # None = they never leave. Free-riders always leave as soon as they complete
        "until": 3600,              # safety cap, seconds (the run stops as soon as every non-seed peer completes)
        "sample_dt": 1.0,           # seconds between two rows of the series
        "piece_dt": 100.0,          # seconds between two per-piece snapshots (pieces.csv); 0 = none
        "n_neighbors": 50,          # max neighbors per peer (initiated + accepted)
        "max_initiate": 40,         # max connections a peer opens itself; the rest are left for incoming
        "min_neighbors": 20,        # a peer that falls below this many neighbors asks the tracker again; 0 = never
}

ARRIVALS = ("flash", "poisson", "constant", "uniform", "decay")
# sim key holding the parameter each staggered arrival process needs
ARRIVAL_PARAM = {"poisson": "arrival_rate", "constant": "arrival_rate",
                 "uniform": "arrival_window", "decay": "arrival_tau"}
KIND_ORDER = {"leecher": 0, peer.FREE_RIDER: 1}     # row order in summary.csv


def connect(p, candidates, rng, out, n_neighbors, max_initiate):
    '''
        p contacts the candidates in random order and opens connections until it has
        initiated max_initiate of them or has n_neighbors neighbors.
        A candidate that already has n_neighbors refuses the connection, and two complete
        peers never connect (they have nothing to exchange).
        out[p] is the set of peers p initiated a connection to.
    '''
    done = p.is_complete()
    cands = [q for q in candidates if q is not p and q not in p.neighbors and not (done and q.is_complete())]
    rng.shuffle(cands)
    for q in cands:
        n_out = len(out[p] & p.neighbors)          # still-open connections p initiated
        if n_out >= max_initiate or len(p.neighbors) >= n_neighbors:
            break
        if len(q.neighbors) >= n_neighbors:
            continue                                # q is full
        p.add_neighbor(q)
        q.add_neighbor(p)
        out[p].add(q)


class Tracker:
    '''
        Refills neighbor lists. Every online peer reports each neighbor it loses (the neighbor left,
        or the connection between two complete peers was closed). Once the current instant's events
        are processed, each reporting peer that is still online with fewer than min_neighbors
        neighbors contacts the tracker again, which returns every online peer, and connect()s to
        them with the same limits as on arrival. min_neighbors = 0 disables refills.
    '''

    def __init__(self, env, swarm, rng, out, sim):
        self.env, self.swarm, self.rng, self.out = env, swarm, rng, out
        self.n_neighbors, self.max_initiate = sim["n_neighbors"], sim["max_initiate"]
        self.min_neighbors = sim["min_neighbors"]
        self.pending = set()
        self.n_refills = 0

    def neighbor_lost(self, p):
        if self.min_neighbors <= 0:
            return
        if not self.pending:
            self.env.process(self._refill())
        self.pending.add(p)

    def _refill(self):
        yield self.env.timeout(0)       # wait for the rest of this instant, e.g. a whole departure
        pending, self.pending = sorted(self.pending, key=lambda p: p.pid), set()
        online = [q for q in self.swarm if q.alive]
        for p in pending:
            if p.alive and len(p.neighbors) < self.min_neighbors:
                connect(p, online, self.rng, self.out, self.n_neighbors, self.max_initiate)
                self.n_refills += 1


def arrival_times(sim, rng):
    '''
        Arrival time of each of the n_expected non-seed peers, in increasing order.
        flash:    every peer at t=0
        poisson:  exponential inter-arrival times with rate arrival_rate (peers/s)
        constant: one peer every 1/arrival_rate s, the k-th (k = 1..n) at k/arrival_rate
        uniform:  n independent times uniform in [0, arrival_window]
        decay:    n independent times exponential with mean arrival_tau, i.e. an arrival rate
                  that decays as exp(-t/arrival_tau) (a Poisson process with that rate, given n arrivals)
    '''
    n, kind = sim["n_expected"], sim["arrivals"]
    if kind == "flash":
        return [0.0] * n
    if kind == "poisson":
        times, t = [], 0.0
        for _ in range(n):
            t += rng.expovariate(sim["arrival_rate"])
            times.append(t)
        return times
    if kind == "constant":
        return [k / sim["arrival_rate"] for k in range(1, n + 1)]
    if kind == "uniform":
        return sorted(rng.uniform(0, sim["arrival_window"]) for _ in range(n))
    if kind == "decay":
        return sorted(rng.expovariate(1 / sim["arrival_tau"]) for _ in range(n))
    raise ValueError(f"arrivals must be one of {ARRIVALS}, got {kind!r}")


def free_rider_count(fraction, n):
    '''Number of free-riders among n non-seed peers: fraction * n rounded to the nearest integer (halves up).'''
    return math.floor(fraction * n + 0.5)


def split_counts(n, fractions):
    '''
        Split n items into groups whose sizes follow the fractions as closely as possible
        (largest remainder method): each group gets floor(n * f), and the items left over go
        one each to the groups with the largest fractional parts (ties: earlier group first).
    '''
    total = sum(fractions)
    exact = [n * f / total for f in fractions]
    counts = [math.floor(x) for x in exact]
    order = sorted(range(len(fractions)), key=lambda i: (-round(exact[i] - counts[i], 9), i))
    for i in order[: n - sum(counts)]:
        counts[i] += 1
    return counts


def _validate_classes(classes, what, value_ok, value_text):
    '''Raise ValueError unless classes is a non-empty list of (value, fraction in (0, 1]) summing to 1.'''
    if not classes:
        raise ValueError(f"{what} classes must not be empty")
    values = [v for v, _ in classes]
    if len(set(values)) != len(values):
        raise ValueError(f"{what} classes list the same {what} twice")
    if not all(value_ok(v) for v in values) or any(not 0 < f <= 1 for _, f in classes):
        raise ValueError(f"{what} classes need {value_text} and fractions in (0, 1]")
    total = sum(f for _, f in classes)
    if abs(total - 1) > 1e-6:
        raise ValueError(f"{what} class fractions must sum to 1, got {total:g}")


def validate_capacity_classes(classes):
    '''Raise ValueError unless classes is a non-empty list of (capacity > 0, fraction in (0, 1]) summing to 1.'''
    _validate_classes(classes, "capacity", lambda c: c > 0, "capacities > 0")


def validate_seeding_classes(classes):
    '''Raise ValueError unless classes is a non-empty list of (mean >= 0 or inf, fraction in (0, 1]) summing to 1.'''
    _validate_classes(classes, "seeding", lambda m: m >= 0, "mean seeding times >= 0 (or inf)")   # nan fails too


def seeding_times(sim, n_honest, rng):
    '''
        (class mean, seeding time) of each honest leecher, in seconds. Without seeding classes every
        one stays forever (inf, inf). Otherwise the classes are split exactly (split_counts), the list
        is shuffled with rng, and each peer draws an exponential seeding time with its class mean:
        mean 0 = leaves as soon as it completes, mean inf = never leaves.
    '''
    classes = sim["seeding"]
    if not classes:
        return [(math.inf, math.inf)] * n_honest
    validate_seeding_classes(classes)
    counts = split_counts(n_honest, [f for _, f in classes])
    means = [m for (m, _), k in zip(classes, counts) for _ in range(k)]
    rng.shuffle(means)
    draw = lambda m: m if m == 0 or math.isinf(m) else rng.expovariate(1 / m)
    return [(m, draw(m)) for m in means]


def format_seeding(classes):
    '''Seeding classes as written in the CSV files, e.g. "5:0.83 300:0.17" or "0:0.8 inf:0.2".'''
    return " ".join(f"{m:g}:{f:g}" for m, f in classes)


def honest_capacities(sim, n_honest, rng):
    '''
        Upload capacity of each honest leecher. Without capacity_classes every one gets upload_bw;
        otherwise the classes are split exactly (split_counts) and the list is shuffled with rng.
    '''
    classes = sim["capacity_classes"]
    if not classes:
        return [sim["upload_bw"]] * n_honest
    validate_capacity_classes(classes)
    counts = split_counts(n_honest, [f for _, f in classes])
    caps = [c for (c, _), k in zip(classes, counts) for _ in range(k)]
    rng.shuffle(caps)
    return caps


def format_classes(classes):
    '''Capacity classes as written in the CSV files, e.g. "250000:0.5 1000000:0.5".'''
    return " ".join(f"{c}:{f:g}" for c, f in classes)


def _arrivals(env, times, make, swarm, rng, out, sim, n_seeds):
    '''
        Create each non-seed peer at its arrival time and connect it to the peers online at
        that moment, as a tracker returning every online peer would (connect() shuffles them).
    '''
    for j, t in enumerate(times):
        yield env.timeout(max(0.0, t - env.now))   # max: guards against float rounding of env.now
        p = make(n_seeds + j)
        connect(p, [q for q in swarm if q.alive], rng, out, sim["n_neighbors"], sim["max_initiate"])


def build(cfg, sim, seed):
    '''
        Create the environment, the metrics and the swarm (peers + overlay), without running it.
        Peer ids 0..n_seeds-1 are the seeds, the following ones the non-seed peers in arrival order.
        With staggered arrivals only the seeds exist when build() returns: the other peers are
        created during the run and appended to the returned swarm list.
        Free-riders, capacities, seeding times and arrival times come from their own random streams,
        so runs that differ only in policy share them.
        Seeding classes apply to the honest leechers only: free-riders leave as soon as they
        complete and the initial seeds never leave.
    '''
    env = simpy.Environment()
    n_seeds, n = sim["n_seeds"], sim["n_expected"]
    classes = sim["capacity_classes"]
    seeding = sim["seeding"]
    seed_cap = sim["upload_bw"] if sim["seed_capacity"] is None else sim["seed_capacity"]
    arrival_key = ARRIVAL_PARAM.get(sim["arrivals"])

    free = set(random.Random(f"free-riders-{seed}").sample(range(n), free_rider_count(sim["free_riders"], n)))
    honest = [j for j in range(n) if j not in free]
    cap_of = dict(zip(honest, honest_capacities(sim, len(honest), random.Random(f"capacities-{seed}"))))
    seeding_of = dict(zip(honest, seeding_times(sim, len(honest), random.Random(f"seeding-{seed}"))))

    m = metrics.Metrics(env, cfg.n_pieces, n_expected=n,
                        params={"seed": seed, "policy": cfg.choke_policy, "piece_policy": cfg.piece_policy,
                                "upload_bw": None if classes else sim["upload_bw"],
                                "capacity_classes": format_classes(classes) if classes else None,
                                "seed_capacity": seed_cap, "free_riders": sim["free_riders"],
                                "arrivals": sim["arrivals"],
                                "arrival_param": sim[arrival_key] if arrival_key else None,
                                "seeding": format_seeding(seeding) if seeding else None,
                                "min_neighbors": sim["min_neighbors"],
                                # not "n_seeds": series.csv already has that column (seeds online)
                                "n_expected": n, "n_initial_seeds": n_seeds, "n_pieces": cfg.n_pieces})
    swarm, out = [], {}
    overlay = random.Random(f"overlay-{seed}")     # separate stream from the peers' rngs
    tracker = Tracker(env, swarm, overlay, out, sim)
    hooks = dict(on_leave=m.on_leave, metrics=m, on_neighbor_lost=tracker.neighbor_lost)

    def make(i):
        rng = random.Random(f"peer-{seed}-{i}")
        j = i - n_seeds
        if i < n_seeds:
            p = peer.Peer(env, i, cfg, rng, seed_cap, initial_pieces=range(cfg.n_pieces), **hooks)
        elif j in free:                            # never uploads, so its capacity is recorded as 0
            p = peer.Peer(env, i, cfg, rng, 0, kind=peer.FREE_RIDER, **hooks)
        else:
            mean, seed_time = seeding_of[j]
            p = peer.Peer(env, i, cfg, rng, cap_of[j], seed_time=None if math.isinf(seed_time) else seed_time,
                          **hooks)
            m.rec[i].update(seed_class=mean, seed_time=seed_time)
        swarm.append(p)
        out[p] = set()
        return p

    if sim["arrivals"] == "flash":
        for i in range(n_seeds + n):
            make(i)
        for p in overlay.sample(swarm, len(swarm)):    # peers contact the swarm in random order
            connect(p, swarm, overlay, out, sim["n_neighbors"], sim["max_initiate"])
    else:
        seeds = [make(i) for i in range(n_seeds)]
        for p in overlay.sample(seeds, len(seeds)):
            connect(p, seeds, overlay, out, sim["n_neighbors"], sim["max_initiate"])
        times = arrival_times(sim, random.Random(f"arrivals-{seed}"))
        env.process(_arrivals(env, times, make, swarm, overlay, out, sim, n_seeds))

    return env, m, swarm, out


def run_one(cfg, sim, seed):
    env, m, _, _ = build(cfg, sim, seed)
    env.process(m.sampler(sim["sample_dt"]))
    if sim["piece_dt"] > 0:
        env.process(m.piece_sampler(sim["piece_dt"]))
    env.run(until=env.any_of([m.all_done, env.timeout(sim["until"])]))      # all non-seed peers done, or horizon
    if not m.series or m.series[-1]["t"] != env.now:
        m.sample()                                  # make the series end on the final state
    return list(m.rec.values()), m.series, m.pieces


def _run_seed(args):
    cfg, sim, seed = args
    t0 = time.perf_counter()
    rows, series, pieces = run_one(cfg, sim, seed)
    return seed, rows, series, pieces, time.perf_counter() - t0


def write_csv(path, rows):
    fields = list(dict.fromkeys(k for r in rows for k in r))     # union of keys, first-seen order
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, restval="")
        w.writeheader()
        w.writerows(rows)


def summarize(rows):
    '''
        One row per (upload capacity of the run, peer kind, peer upload capacity); seeds are left out.
        upload_bw is empty for runs with capacity classes, up_cap is 0 for free-riders.
        Completion times cover only the peers that finished, so compare n_done with n_peers
        before trusting them.
    '''
    groups = defaultdict(list)
    for r in rows:
        if r["kind"] != "seed":
            groups[(r["upload_bw"], r["kind"], r["up_cap"])].append(r)
    summary = []
    for key in sorted(groups, key=lambda k: (k[0] or 0, KIND_ORDER.get(k[1], len(KIND_ORDER)), k[2])):
        grp = groups[key]
        cts = [r["ct"] for r in grp if r["ct"] is not None]
        per_seed = defaultdict(list)
        for r in grp:
            if r["ct"] is not None:
                per_seed[r["seed"]].append(r["ct"])
        seed_means = [statistics.mean(v) for v in per_seed.values()]
        summary.append({
            "upload_bw": key[0],
            "kind": key[1],
            "up_cap": key[2],
            "n_runs": len({r["seed"] for r in grp}),
            "n_peers": len(grp),
            "n_done": len(cts),
            "ct_mean": statistics.mean(cts) if cts else None,
            "ct_std_across_seeds": statistics.stdev(seed_means) if len(seed_means) > 1 else None,
            "ct_median": statistics.median(cts) if cts else None,
            "ct_max": max(cts, default=None),
        })
    return summary


def _capacity(s):
    '''CLI upload capacity in bytes/s; scientific notation such as 5e5 is accepted.'''
    try:
        value = int(float(s))
    except (ValueError, OverflowError):
        raise argparse.ArgumentTypeError(f"invalid capacity {s!r}")
    if value <= 0:
        raise argparse.ArgumentTypeError(f"capacity must be positive, got {s!r}")
    return value


def _capacity_class(s):
    '''CLI capacity class CAPACITY:FRACTION, e.g. 250e3:0.5 -> (250000, 0.5).'''
    cap, sep, frac = s.partition(":")
    if not sep:
        raise argparse.ArgumentTypeError(f"capacity class must look like CAPACITY:FRACTION, got {s!r}")
    try:
        frac = float(frac)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid fraction in {s!r}")
    if not 0 < frac <= 1:
        raise argparse.ArgumentTypeError(f"fraction must be in (0, 1], got {s!r}")
    return _capacity(cap), frac


def _seeding_class(s):
    '''CLI seeding class MEAN:FRACTION, mean seeding time in seconds (0 = leave at once, inf = never), e.g. 300:0.17.'''
    mean, sep, frac = s.partition(":")
    if not sep:
        raise argparse.ArgumentTypeError(f"seeding class must look like MEAN:FRACTION, got {s!r}")
    try:
        mean, frac = float(mean), float(frac)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid number in {s!r}")
    if not mean >= 0:                              # also rejects nan
        raise argparse.ArgumentTypeError(f"mean seeding time must be >= 0 (or inf), got {s!r}")
    if not 0 < frac <= 1:
        raise argparse.ArgumentTypeError(f"fraction must be in (0, 1], got {s!r}")
    return mean, frac


def _non_negative_int(s):
    try:
        value = int(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid integer {s!r}")
    if value < 0:
        raise argparse.ArgumentTypeError(f"must be at least 0, got {s!r}")
    return value


def _positive_int(s):
    try:
        value = int(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid integer {s!r}")
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {s!r}")
    return value


def _positive_float(s):
    try:
        value = float(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid number {s!r}")
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError(f"must be a positive finite number, got {s!r}")
    return value


def _non_negative_float(s):
    try:
        value = float(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid number {s!r}")
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError(f"must be a finite number >= 0, got {s!r}")
    return value


def _fraction(s):
    try:
        value = float(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid fraction {s!r}")
    if not 0 <= value <= 1:
        raise argparse.ArgumentTypeError(f"fraction must be in [0, 1], got {s!r}")
    return value


def _run_label(run_sim):
    return "capacity classes" if run_sim["capacity_classes"] else f"{run_sim['upload_bw']} B/s"


def main():
    ap = argparse.ArgumentParser(description="Run the BitTorrent swarm simulation for several seeds.")
    ap.add_argument("--seeds", type=int, default=5, help="number of replications, seeds 0..N-1 (default 5)")
    ap.add_argument("--jobs", type=int, default=None, help="parallel processes (default: one per run, up to the CPU count)")
    ap.add_argument("--out", type=Path, default=None, help="output directory (default: results/<timestamp>/)")
    ap.add_argument("--policy", choices=peer.CHOKE_POLICIES, default=cfg.choke_policy,
                    help=f"how regular unchoke slots are filled (default {cfg.choke_policy})")
    ap.add_argument("--piece-policy", choices=peer.PIECE_POLICIES, default=cfg.piece_policy,
                    help=f"which piece a peer requests next (default {cfg.piece_policy})")
    ap.add_argument("--n-expected", type=_positive_int, default=sim["n_expected"],
                    help=f"non-seed peers joining the run, free-riders included (default {sim['n_expected']})")
    ap.add_argument("--n-seeds", type=_positive_int, default=sim["n_seeds"],
                    help=f"peers starting with every piece (default {sim['n_seeds']})")
    ap.add_argument("--n-pieces", type=_positive_int, default=cfg.n_pieces,
                    help=f"pieces of the file, each {cfg.piece_size // 1024} KiB "
                         f"(default {cfg.n_pieces} = {cfg.n_pieces * cfg.piece_size / 2**20:g} MiB)")
    ap.add_argument("--until", type=_positive_float, default=sim["until"],
                    help=f"time cap of each run in seconds (default {sim['until']})")
    ap.add_argument("--free-riders", type=_fraction, default=sim["free_riders"], metavar="FRACTION",
                    help=f"fraction of the non-seed peers that never upload (default {sim['free_riders']})")
    caps = ap.add_mutually_exclusive_group()
    caps.add_argument("--capacities", type=_capacity, nargs="+", default=None, metavar="BYTES_PER_S",
                      help=f"upload capacities to sweep, applied to every honest leecher (default: {sim['upload_bw']})")
    caps.add_argument("--capacity-classes", type=_capacity_class, nargs="+", default=None, metavar="CAP:FRACTION",
                      help="heterogeneous capacities: the honest leechers are split exactly into these classes")
    ap.add_argument("--seed-capacity", type=_capacity, default=sim["seed_capacity"], metavar="BYTES_PER_S",
                    help="upload capacity of the seeds (default: same as the honest leechers' --capacities value, "
                         f"or {sim['upload_bw']} with --capacity-classes)")
    ap.add_argument("--arrivals", choices=ARRIVALS, default=sim["arrivals"],
                    help=f"arrival process of the non-seed peers (default {sim['arrivals']})")
    ap.add_argument("--arrival-rate", type=_positive_float, default=None, metavar="PEERS_PER_S",
                    help="arrival rate for --arrivals poisson and constant")
    ap.add_argument("--arrival-window", type=_positive_float, default=None, metavar="SECONDS",
                    help="window [0, T] for --arrivals uniform")
    ap.add_argument("--arrival-tau", type=_positive_float, default=None, metavar="SECONDS",
                    help="decay time constant for --arrivals decay")
    ap.add_argument("--seeding", type=_seeding_class, nargs="+", default=None, metavar="MEAN:FRACTION",
                    help="seeding classes of the honest leechers: each stays an exponential time with that mean "
                         "after completing (0 = leaves at once, inf = never). Default: they never leave. "
                         "Free-riders always leave at once")
    ap.add_argument("--min-neighbors", type=_non_negative_int, default=sim["min_neighbors"], metavar="N",
                    help=f"a peer below N neighbors gets new ones from the tracker; 0 = never (default {sim['min_neighbors']})")
    ap.add_argument("--piece-dt", type=_non_negative_float, default=sim["piece_dt"], metavar="SECONDS",
                    help="seconds between two snapshots of every piece's copies held by honest leechers and "
                         f"free-riders (pieces.csv); 0 = none (default {sim['piece_dt']:g})")
    a = ap.parse_args()

    # each staggered process needs exactly its own parameter; flags it does not use are rejected
    needed = ARRIVAL_PARAM.get(a.arrivals)
    arrival = {}
    for key in ("arrival_rate", "arrival_window", "arrival_tau"):
        value = getattr(a, key)
        if value is not None and key != needed:
            ap.error(f"--{key.replace('_', '-')} is not used by --arrivals {a.arrivals}")
        arrival[key] = value if value is not None else sim[key]
    if needed and arrival[needed] is None:
        ap.error(f"--arrivals {a.arrivals} needs --{needed.replace('_', '-')}")

    classes = a.capacity_classes or sim["capacity_classes"]
    if classes and a.capacities:
        ap.error("--capacities cannot be combined with capacity classes")
    if classes:
        try:
            validate_capacity_classes(classes)
        except ValueError as e:
            ap.error(str(e))
    seeding = a.seeding or sim["seeding"]
    if seeding:
        try:
            validate_seeding_classes(seeding)
        except ValueError as e:
            ap.error(str(e))

    run_cfg = dataclasses.replace(cfg, choke_policy=a.policy, piece_policy=a.piece_policy, n_pieces=a.n_pieces)
    base = {**sim, **arrival, "n_expected": a.n_expected, "n_seeds": a.n_seeds, "until": a.until,
            "free_riders": a.free_riders, "seed_capacity": a.seed_capacity, "capacity_classes": classes,
            "arrivals": a.arrivals, "seeding": seeding, "min_neighbors": a.min_neighbors, "piece_dt": a.piece_dt}
    if classes:
        if base["seed_capacity"] is None:
            base["seed_capacity"] = sim["upload_bw"]
        tasks = [(run_cfg, base, s) for s in range(a.seeds)]
        capacity_text = f"capacity classes {format_classes(classes)}"
        run_conf = {**base, "upload_bw": None}
    else:
        capacities = sorted(set(a.capacities or [sim["upload_bw"]]))
        tasks = [(run_cfg, {**base, "upload_bw": c}, s) for c in capacities for s in range(a.seeds)]
        capacity_text = f"capacities {capacities} B/s"
        run_conf = {**base, "upload_bw": capacities[0] if len(capacities) == 1 else capacities}
    seed_text = "same as leechers" if base["seed_capacity"] is None else f"{base['seed_capacity']} B/s"
    arrival_text = a.arrivals if not needed else f"{a.arrivals} ({needed}={arrival[needed]:g})"
    seeding_text = f"seeding {format_seeding(seeding)}" if seeding else "leechers never leave"

    out = a.out or Path(__file__).resolve().parents[2] / "results" / datetime.now().strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    jobs = a.jobs or min(len(tasks), os.cpu_count() or 1)
    print(f"policy {a.policy}, piece policy {a.piece_policy}, {capacity_text}, seed capacity {seed_text}, "
          f"{a.n_expected} non-seed peers ({free_rider_count(a.free_riders, a.n_expected)} free-riders) "
          f"+ {a.n_seeds} seed(s), arrivals {arrival_text}, {seeding_text}, min neighbors {a.min_neighbors}, "
          f"{a.seeds} seeds, {jobs} jobs, "
          f"{run_cfg.n_pieces} x {run_cfg.piece_size // 1024} KiB pieces -> {out}")

    all_rows, all_series, all_pieces, incomplete = [], [], [], 0
    with ProcessPoolExecutor(max_workers=jobs) as ex:
        for (_, run_sim, _), (seed, rows, series, pieces, wall) in zip(tasks, ex.map(_run_seed, tasks)):
            peers_ = [r for r in rows if r["kind"] != "seed"]
            done = [r for r in peers_ if r["ct"] is not None]
            incomplete += len(peers_) - len(done)
            honest = sorted(r["ct"] for r in done if r["kind"] == "leecher")
            n_fr = sum(r["kind"] == peer.FREE_RIDER for r in peers_)
            fr_done = sum(r["kind"] == peer.FREE_RIDER for r in done)
            med = f"{honest[len(honest) // 2]:.1f}" if honest else "-"
            print(f"  {_run_label(run_sim)}, seed {seed}: {len(done)}/{len(peers_)} non-seed peers done "
                  f"({fr_done}/{n_fr} free-riders), median honest ct {med} s, "
                  f"ended t={series[-1]['t']:.1f} s, wall {wall:.1f} s")
            all_rows += rows
            all_series += series
            all_pieces += pieces

    write_csv(out / "peers.csv", all_rows)
    write_csv(out / "series.csv", all_series)
    written = [out / "peers.csv", out / "series.csv"]
    (out / "pieces.csv").unlink(missing_ok=True)       # never leave the snapshots of an earlier run
    if all_pieces:
        write_csv(out / "pieces.csv", all_pieces)
        written.append(out / "pieces.csv")
    summary = summarize(all_rows)
    write_csv(out / "summary.csv", summary)
    (out / "config.json").write_text(json.dumps(
        {"cfg": dataclasses.asdict(run_cfg), "sim": run_conf, "seeds": list(range(a.seeds))}, indent=2))

    fmt = lambda v: "-" if v is None else f"{v:.1f}"
    for r in summary:
        bw = "capacity classes" if r["upload_bw"] is None else f"{r['upload_bw']} B/s"
        print(f"  {bw}, {r['kind']} up_cap {r['up_cap']}: {r['n_done']}/{r['n_peers']} done, "
              f"mean ct {fmt(r['ct_mean'])} s, median {fmt(r['ct_median'])} s, max {fmt(r['ct_max'])} s")
    if incomplete:
        print(f"WARNING: {incomplete} non-seed peers did not complete before until={a.until} s")
    print("wrote " + ", ".join(str(p) for p in [*written, out / "summary.csv", out / "config.json"]))


if __name__ == "__main__":
    main()
