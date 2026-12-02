"""
    Runs the experiments of the project (all, or the ones chosen), then plots their comparisons.

    Experiments, in two packets (numbers, names and packet names all work on the command line):
        ablation   - the baseline (random peer and piece selection, no free riders) and one choice at a time:
            1 baseline              the baseline alone
            2 baseline_free_riders  baseline vs baseline + 25% free riders
            3 piece_selection       baseline vs rarest-first vs sequential pieces (no free riders)
            4 peer_selection        baseline + 25% free riders vs tit-for-tat + 25% free riders, both with
                                    leecher capacities 250e3:0.15 500e3:0.6 1e6:0.25
        conditions - the standard swarm (tit-for-tat, rarest-first, 25% free riders) under harder conditions:
            5 flash_crowd           Poisson arrivals vs all peers at t=0
            6 file_size             50 MiB vs 500 MiB vs 2 GiB
            7 free_riders           0% vs 10% vs 25% vs 50% free riders
            8 departures            calibrated seeding vs leechers leaving at once

    An experiment is the set of runs its figures compare, references included: e.g. 5 (flash crowd)
    also needs the same swarm with Poisson arrivals. Each run is one configuration simulated for
    several seeds: one call of src/sim/simulation.py, written to results/experiments/<run>/
    (peers.csv, series.csv, summary.csv, config.json, plus sim.log with the simulator's output and
    command.txt with the exact command). Each experiment's figures are one call of
    src/analysis/plot_results.py over its runs, saved as
    results/experiments/figures/<number>_<experiment>_<figure>.png.

    A run whose directory already holds the results of the same command is skipped, so the script
    can be stopped and started again: it only runs what is missing. A run shared by several
    experiments (e.g. the standard swarm, in every "conditions" experiment) is simulated once.

    Usage (from the project root, with the project venv):
        python src/run_experiments.py                       # every experiment
        python src/run_experiments.py ablation              # packet 1: experiments 1-4
        python src/run_experiments.py conditions            # packet 2: experiments 5-8
        python src/run_experiments.py 1 4 5                 # experiments 1, 4 and 5 ([1 4 5] and 1,4,5 work too)
        python src/run_experiments.py free_riders flash_crowd
        python src/run_experiments.py --list                # experiments, their runs, and which runs are done
        python src/run_experiments.py 6 --dry-run           # print the commands, run nothing
        python src/run_experiments.py 3 --plots-only        # figures from the runs already done
        python src/run_experiments.py 4 --rerun             # run experiment 4 again, even runs already done
        python src/run_experiments.py --max-procs 4         # at most 4 simulation processes at once
        python src/run_experiments.py --runs tft_random_fr25_cap15_60_25   # only this run (e.g. one per machine)
"""
import argparse, os, shutil, subprocess, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SIM = ROOT / "src" / "sim" / "simulation.py"
PLOT = ROOT / "src" / "analysis" / "plot_results.py"

# Parameters shared by every run (simulation.py options). Each run below overrides some of them;
# None removes an option.
COMMON = {
    "--seeds": "5",
    "--policy": "tft",
    "--piece-policy": "rarest",
    "--n-expected": "500",                                  # honest leechers + free-riders
    "--free-riders": "0.25",
    "--n-seeds": "1",
    "--capacity-classes": ["250e3:0.55", "500e3:0.3", "1e6:0.15"],
    "--seed-capacity": "1e6",                               # bytes/s
    "--arrivals": "poisson",
    "--arrival-rate": "0.1",                                # peers/s: the 500 peers arrive over ~5000 s, about
                                                            # 3x a 500 MiB download, so the swarm reaches a steady state
    # Seeding time after completing, calibrated on the 500 MiB file and then kept in seconds for every file
    # size. Measurement (Pouwelse et al., cited by Bharambe et al.): 17% of peers stay >= 1 h after finishing,
    # ~3.1% >= 10 h, with a 240 kbps average download (a 500 MiB download: ~4.9 h). Here 500 MiB takes
    # ~1500 s, ~12x less, so the times are divided by 12: 17% stay >= 300 s and 3.1% >= 3000 s. 20.34% with
    # mean 1500 s plus 0.34% that never leave give exactly those two points; the rest leave within seconds.
    "--seeding": ["5:0.7932", "1500:0.2034", "inf:0.0034"],
    "--n-pieces": "2000",                                   # 2000 x 256 KiB = 500 MiB
    "--until": "300000",                                    # s, effectively no cap: a run stops once every
                                                            # peer is done, and slow free-riders can take
                                                            # >30000 s once only the seed serves them
}

# Leecher capacities of the peer-selection experiment (4), used by both its runs instead of COMMON's.
PEER_SELECTION_CAPACITIES = ["250e3:0.15", "500e3:0.6", "1e6:0.25"]

# run name (= directory name: <peer selection>_<piece selection>_fr<% free riders>[_<what else differs>])
#   -> (description, overrides of COMMON)
RUNS = {
    # ablation: the baseline and one choice at a time
    "random_random_fr0":        ("Baseline: random peer selection, random pieces, no free riders",
                                 {"--policy": "random", "--piece-policy": "random", "--free-riders": "0"}),
    "random_random_fr25":       ("Baseline + 25% free riders",
                                 {"--policy": "random", "--piece-policy": "random"}),
    "random_rarest_fr0":        ("Piece selection: rarest first (random peers, no free riders)",
                                 {"--policy": "random", "--free-riders": "0"}),
    "random_sequential_fr0":    ("Piece selection: sequential (random peers, no free riders)",
                                 {"--policy": "random", "--piece-policy": "sequential", "--free-riders": "0"}),
    "random_random_fr25_cap15_60_25": ("Peer selection reference: baseline + 25% free riders, capacities "
                                       "250e3:0.15 500e3:0.6 1e6:0.25",
                                       {"--policy": "random", "--piece-policy": "random",
                                        "--capacity-classes": PEER_SELECTION_CAPACITIES}),
    "tft_random_fr25_cap15_60_25":    ("Peer selection: tit-for-tat (random pieces, 25% free riders), capacities "
                                       "250e3:0.15 500e3:0.6 1e6:0.25",
                                       {"--piece-policy": "random", "--capacity-classes": PEER_SELECTION_CAPACITIES}),
    # conditions: the standard swarm (COMMON) and one harder condition at a time
    "tft_rarest_fr25":          ("Standard swarm: tit-for-tat, rarest first, 25% free riders (the reference "
                                 "of every condition)", {"--seeds": "10"}),
    "tft_rarest_fr25_flash":    ("Flash crowd: all 500 peers at t=0",
                                 {"--arrivals": "flash", "--arrival-rate": None}),
    "tft_rarest_fr25_50MiB":    ("File size 50 MiB (200 pieces)", {"--n-pieces": "200"}),
    "tft_rarest_fr25_2GiB":     ("File size 2 GiB (8192 pieces)", {"--n-pieces": "8192"}),
    "tft_rarest_fr0":           ("Free riders 0%", {"--free-riders": "0"}),
    "tft_rarest_fr10":          ("Free riders 10%", {"--free-riders": "0.1"}),
    "tft_rarest_fr50":          ("Free riders 50%", {"--free-riders": "0.5"}),
    "tft_rarest_fr25_depart0s": ("Worst-case departures: leechers leave as soon as they finish",
                                 {"--seeding": ["0:1"], "--seeds": "10"}),
}

# experiment number -> (name, runs its figures compare). plot_results.py labels each curve with the
# parameters that differ between the runs. The first run of each comparison is its reference.
EXPERIMENTS = {
    1: ("baseline",             ["random_random_fr0"]),
    2: ("baseline_free_riders", ["random_random_fr0", "random_random_fr25"]),
    3: ("piece_selection",      ["random_random_fr0", "random_rarest_fr0", "random_sequential_fr0"]),
    4: ("peer_selection",       ["random_random_fr25_cap15_60_25", "tft_random_fr25_cap15_60_25"]),
    5: ("flash_crowd",          ["tft_rarest_fr25", "tft_rarest_fr25_flash"]),
    6: ("file_size",            ["tft_rarest_fr25_50MiB", "tft_rarest_fr25", "tft_rarest_fr25_2GiB"]),
    7: ("free_riders",          ["tft_rarest_fr0", "tft_rarest_fr10", "tft_rarest_fr25", "tft_rarest_fr50"]),
    8: ("departures",           ["tft_rarest_fr25", "tft_rarest_fr25_depart0s"]),
}

# packet name -> (description, its experiments)
PACKETS = {
    "ablation":   ("baseline (random peers and pieces, no free riders) and one choice at a time", [1, 2, 3, 4]),
    "conditions": ("standard swarm (tit-for-tat, rarest first, 25% free riders) under harder conditions",
                   [5, 6, 7, 8]),
}
FIGURE_FILES = ("completion_cdf.png", "availability.png", "freerider_ratio.png", "piece_availability.png",
                "last_piece.png", "honest_entropy.png")


def select_experiments(tokens):
    '''
        Experiment numbers chosen on the command line, in increasing order (all of them if none).
        Accepts numbers, experiment names or packet names, separated by spaces or commas, with or
        without brackets: "1 4 5", "[1 4 5]", "1,4,5", "free_riders flash-crowd", "ablation".
        Raises ValueError on an unknown one.
    '''
    by_name = {name: n for n, (name, _) in EXPERIMENTS.items()}
    chosen = set()
    for token in tokens:
        for part in token.replace("[", " ").replace("]", " ").replace(",", " ").split():
            key = part.lower().replace("-", "_")
            if key in PACKETS:
                chosen.update(PACKETS[key][1])
                continue
            n = int(key) if key.isdigit() else by_name.get(key)
            if n not in EXPERIMENTS:
                raise ValueError(f"unknown experiment {part!r}: use 1-{len(EXPERIMENTS)}, a name "
                                 f"({', '.join(by_name)}) or a packet ({', '.join(PACKETS)})")
            chosen.add(n)
    return sorted(chosen) or list(EXPERIMENTS)


def figure_set(n):
    '''File name prefix of experiment n's figures, e.g. "4_free_riders".'''
    return f"{n}_{EXPERIMENTS[n][0]}"


def options(name):
    '''simulation.py options of a run: COMMON with the run's overrides.'''
    opts = {**COMMON, **RUNS[name][1]}
    return {k: v for k, v in opts.items() if v is not None}


def command(name, out_dir, max_procs):
    opts = options(name)
    args = [sys.executable, str(SIM), "--out", str(out_dir / name),
            "--jobs", str(min(int(opts["--seeds"]), max_procs))]
    for k, v in opts.items():
        args += [k, *v] if isinstance(v, list) else [k, v]
    return args


def signature(name):
    '''The part of the command that defines the results (not --out or --jobs), as saved in command.txt.'''
    opts = options(name)
    return " ".join(f"{k} {' '.join(v) if isinstance(v, list) else v}" for k, v in opts.items())


def is_done(name, out_dir):
    d = out_dir / name
    marker = d / "command.txt"
    return (d / "config.json").is_file() and marker.is_file() and marker.read_text().strip() == signature(name)


def cost(name):
    '''Rough relative duration of a run, so the longest ones start first. Its seeds run in parallel, so the
       file size sets the duration; more seeds only break ties.'''
    opts = options(name)
    return int(opts["--n-pieces"]), int(opts["--seeds"])


def run_simulations(names, out_dir, max_procs, dry_run):
    '''Run the given simulations, several at once while their processes fit in max_procs. Returns the failed ones.'''
    pending = sorted(names, key=cost, reverse=True)
    running = {}                                        # name -> (Popen, log file, jobs, start time)
    failed = []
    t_start = time.time()
    while pending or running:
        used = sum(j for _, _, j, _ in running.values())
        for name in list(pending):
            jobs = min(int(options(name)["--seeds"]), max_procs)
            if used + jobs > max_procs:
                continue
            cmd = command(name, out_dir, max_procs)
            pending.remove(name)
            if dry_run:
                print(" ".join(cmd))
                continue
            (out_dir / name).mkdir(parents=True, exist_ok=True)
            (out_dir / name / "command.txt").unlink(missing_ok=True)       # not done until it succeeds
            log = open(out_dir / name / "sim.log", "w")
            log.write(" ".join(cmd) + "\n\n")
            log.flush()
            running[name] = (subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, cwd=ROOT), log, jobs,
                             time.time())
            used += jobs
            print(f"[{_clock(t_start)}] start  {name} ({options(name)['--seeds']} seeds, {jobs} processes)",
                  flush=True)
        for name, (proc, log, _, t0) in list(running.items()):
            if proc.poll() is None:
                continue
            log.close()
            del running[name]
            minutes = (time.time() - t0) / 60
            if proc.returncode == 0:
                (out_dir / name / "command.txt").write_text(signature(name) + "\n")
                print(f"[{_clock(t_start)}] done   {name} in {minutes:.1f} min", flush=True)
            else:
                failed.append(name)
                print(f"[{_clock(t_start)}] FAILED {name} (exit code {proc.returncode}) after {minutes:.1f} min, "
                      f"see {out_dir / name / 'sim.log'}", flush=True)
        if running:
            time.sleep(5)
    return failed


def keep_awake():
    '''On Windows, ask the OS not to idle-sleep while this script runs; released automatically when it exits.
       It does not stop a sleep chosen by the user or a closed laptop lid.'''
    if sys.platform == "win32":
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)


def _clock(t0):
    s = int(time.time() - t0)
    return f"{s // 3600:d}:{s // 60 % 60:02d}:{s % 60:02d}"


def plot(fig_set, runs, out_dir, dry_run):
    '''Plot the given runs into out_dir/figures/<fig_set>_<figure>.png. Returns True on success.'''
    fig_dir = out_dir / "figures"
    dirs = [str(out_dir / r) for r in runs]
    if dry_run:
        print(" ".join([sys.executable, str(PLOT), *dirs, "--out", str(fig_dir / fig_set)]))
        return True
    fig_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=fig_dir) as tmp:
        res = subprocess.run([sys.executable, str(PLOT), *dirs, "--out", tmp], cwd=ROOT,
                             capture_output=True, text=True)
        (fig_dir / f"{fig_set}.log").write_text(res.stdout + res.stderr)
        if res.returncode != 0:
            print(f"FAILED figure set {fig_set}, see {fig_dir / (fig_set + '.log')}")
            return False
        written = []
        for f in FIGURE_FILES:
            target = fig_dir / f"{fig_set}_{f}"
            target.unlink(missing_ok=True)              # e.g. an old freerider_ratio.png that is no longer made
            if (Path(tmp) / f).is_file():
                shutil.move(str(Path(tmp) / f), target)
                written.append(target.name)
    print(f"figures {fig_set}: {', '.join(written)}")
    return True


def main():
    ap = argparse.ArgumentParser(
        description="Run the experiments of the project and plot their comparisons.",
        epilog="experiments: " + ", ".join(f"{n} {name}" for n, (name, _) in EXPERIMENTS.items())
               + "; packets: " + ", ".join(f"{p} ({'-'.join(map(str, (e[0], e[-1])))})" for p, (_, e) in PACKETS.items()))
    ap.add_argument("experiments", nargs="*", metavar="EXPERIMENT",
                    help=f"experiments to run, by number (1-{len(EXPERIMENTS)}), name or packet "
                         f"({', '.join(PACKETS)}), e.g. 1 4 5, [1 4 5], 1,4,5 or ablation (default: all)")
    ap.add_argument("--out", type=Path, default=ROOT / "results" / "experiments",
                    help="base output directory (default results/experiments)")
    ap.add_argument("--rerun", action="store_true",
                    help="run the chosen experiments again, even the runs already done (references included)")
    ap.add_argument("--plots-only", action="store_true", help="only make the figures, from the runs already done")
    ap.add_argument("--no-plots", action="store_true", help="only run the simulations")
    ap.add_argument("--max-procs", type=int, default=max(1, (os.cpu_count() or 2) - 2),
                    help="simulation processes running at once (default: CPU count - 2)")
    ap.add_argument("--runs", nargs="+", metavar="RUN",
                    help="simulate only these runs (names from --list), e.g. to split an experiment across machines; "
                         "figures only for the experiments whose runs are all done (default experiments: the ones "
                         "using these runs)")
    ap.add_argument("--dry-run", action="store_true", help="print the commands without running them")
    ap.add_argument("--list", action="store_true", help="list the experiments and their runs, and exit")
    a = ap.parse_args()
    try:
        experiments = select_experiments(a.experiments)
    except ValueError as e:
        ap.error(str(e))
    if a.runs:
        unknown = [r for r in a.runs if r not in RUNS]
        if unknown:
            ap.error(f"unknown run {', '.join(unknown)}: use one of {', '.join(RUNS)}")
        if not a.experiments:                           # the experiments these runs belong to
            experiments = [n for n, (_, runs) in EXPERIMENTS.items() if set(runs) & set(a.runs)]

    if a.list:
        for packet, (about, members) in PACKETS.items():
            shown = [n for n in members if n in experiments]
            if shown:
                print(f"[{packet}] {about}")
            for n in shown:
                name, runs = EXPERIMENTS[n]
                print(f"  {n} {name}")
                for r in runs:
                    print(f"      {r:30s} {'done' if is_done(r, a.out) else '    '}  {RUNS[r][0]}")
        return

    names = list(dict.fromkeys(a.runs or [r for n in experiments for r in EXPERIMENTS[n][1]]))   # each run once
    print("experiments: " + ", ".join(figure_set(n) for n in experiments))
    failed = []
    if not a.plots_only:
        todo = [n for n in names if a.rerun or not is_done(n, a.out)]
        skipped = [n for n in names if n not in todo]
        if skipped:
            print(f"already done, skipped: {', '.join(skipped)}")
        if todo:
            if not a.dry_run:
                keep_awake()
            print(f"{len(todo)} runs to do, up to {a.max_procs} processes at once -> {a.out}")
            failed = run_simulations(todo, a.out, a.max_procs, a.dry_run)

    if not a.no_plots:
        for n in experiments:
            runs = EXPERIMENTS[n][1]
            missing = [r for r in runs if not is_done(r, a.out)]
            if missing and not a.dry_run:
                print(f"figures {figure_set(n)}: skipped, missing runs {', '.join(missing)}")
                continue
            plot(figure_set(n), runs, a.out, a.dry_run)

    if failed:
        print(f"FAILED runs: {', '.join(failed)}")
        sys.exit(1)


if __name__ == "__main__":
    main()
