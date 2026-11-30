"""
    Runs the experiments of the project (all, or the ones chosen), then plots their comparisons.

    Experiments (numbers as in the project plan; the names work too):
        1 baseline         4 free_riders      7 departures
        2 tit_for_tat      5 flash_crowd
        3 piece_selection  6 file_size

    An experiment is the set of runs its figures compare, references included: e.g. 5 (flash crowd)
    also needs the same swarm with Poisson arrivals. Each run is one configuration simulated for
    several seeds: one call of src/sim/simulation.py, written to results/experiments/<run>/
    (peers.csv, series.csv, summary.csv, config.json, plus sim.log with the simulator's output and
    command.txt with the exact command). Each experiment's figures are one call of
    src/analysis/plot_results.py over its runs, saved as
    results/experiments/figures/<number>_<experiment>_<figure>.png.

    A run whose directory already holds the results of the same command is skipped, so the script
    can be stopped and started again: it only runs what is missing. A run shared by several
    experiments (e.g. "Tit-for-tat" and "Piece selection / random") is simulated once.

    Usage (from the project root, with the project venv):
        python src/run_experiments.py                       # every experiment
        python src/run_experiments.py 1 4 5                 # experiments 1, 4 and 5 ([1 4 5] and 1,4,5 work too)
        python src/run_experiments.py free_riders flash_crowd
        python src/run_experiments.py --list                # experiments, their runs, and which runs are done
        python src/run_experiments.py 6 --dry-run           # print the commands, run nothing
        python src/run_experiments.py 3 --plots-only        # figures from the runs already done
        python src/run_experiments.py 4 --rerun             # run experiment 4 again, even runs already done
        python src/run_experiments.py --max-procs 4         # at most 4 simulation processes at once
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
    "--arrival-rate": "0.5",                                # peers/s
    "--seeding": ["5:0.83", "300:0.17"],                    # "paper base" departures
    "--n-pieces": "2000",                                   # 2000 x 256 KiB = 500 MiB
    "--until": "300000",                                    # s, effectively no cap: a run stops once every
                                                            # peer is done, and slow free-riders can take
                                                            # >30000 s once only the seed serves them
}

# run name (= directory name: <peer selection>_<piece selection>_fr<% free riders>[_<what else differs>])
#   -> (description, overrides of COMMON)
RUNS = {
    "random_random_fr25":       ("Baseline: random peer selection, random pieces",
                                 {"--policy": "random", "--piece-policy": "random"}),
    "tft_random_fr25":          ("Tit-for-tat, random pieces (also Piece selection / random)",
                                 {"--piece-policy": "random"}),
    "tft_rarest_fr25":          ("Piece selection / rarest first (also Free riders 25%, and the reference "
                                 "of flash crowd, file size and departures)", {}),
    "tft_sequential_fr25":      ("Piece selection / sequential", {"--piece-policy": "sequential"}),
    "tft_rarest_fr0":           ("Free riders 0%", {"--free-riders": "0"}),
    "tft_rarest_fr10":          ("Free riders 10%", {"--free-riders": "0.1"}),
    "tft_rarest_fr50":          ("Free riders 50%", {"--free-riders": "0.5"}),
    "tft_rarest_fr25_flash":    ("Flash crowd: all 500 peers at t=0",
                                 {"--arrivals": "flash", "--arrival-rate": None}),
    "tft_rarest_fr25_50MiB":    ("File size 50 MiB (200 pieces)", {"--n-pieces": "200"}),
    "tft_rarest_fr25_2GiB":     ("File size 2 GiB (8192 pieces), 2 seeds", {"--n-pieces": "8192", "--seeds": "2"}),
    "tft_rarest_fr25_depart0s": ("Worst-case departures: leechers leave as soon as they finish",
                                 {"--seeding": ["0:1"]}),
}

# experiment number -> (name, runs its figures compare). plot_results.py labels each curve with the
# parameters that differ between the runs. The first run of 2, 5 and 7 is the reference they are
# compared with.
EXPERIMENTS = {
    1: ("baseline",        ["random_random_fr25"]),
    2: ("tit_for_tat",     ["random_random_fr25", "tft_random_fr25"]),    # free riders with/without TFT
    3: ("piece_selection", ["tft_random_fr25", "tft_rarest_fr25", "tft_sequential_fr25"]),
    4: ("free_riders",     ["tft_rarest_fr0", "tft_rarest_fr10", "tft_rarest_fr25", "tft_rarest_fr50"]),
    5: ("flash_crowd",     ["tft_rarest_fr25", "tft_rarest_fr25_flash"]),
    6: ("file_size",       ["tft_rarest_fr25_50MiB", "tft_rarest_fr25", "tft_rarest_fr25_2GiB"]),
    7: ("departures",      ["tft_rarest_fr25", "tft_rarest_fr25_depart0s"]),
}
FIGURE_FILES = ("completion_cdf.png", "availability.png", "freerider_ratio.png")


def select_experiments(tokens):
    '''
        Experiment numbers chosen on the command line, in increasing order (all of them if none).
        Accepts numbers or names, separated by spaces or commas, with or without brackets:
        "1 4 5", "[1 4 5]", "1,4,5", "free_riders flash-crowd". Raises ValueError on an unknown one.
    '''
    by_name = {name: n for n, (name, _) in EXPERIMENTS.items()}
    chosen = set()
    for token in tokens:
        for part in token.replace("[", " ").replace("]", " ").replace(",", " ").split():
            key = part.lower().replace("-", "_")
            n = int(key) if key.isdigit() else by_name.get(key)
            if n not in EXPERIMENTS:
                raise ValueError(f"unknown experiment {part!r}: use 1-{len(EXPERIMENTS)} or a name "
                                 f"({', '.join(by_name)})")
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
    '''Rough relative cost of a run, so the longest ones start first.'''
    opts = options(name)
    return int(opts["--n-pieces"]) * int(opts["--seeds"])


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
        epilog="experiments: " + ", ".join(f"{n} {name}" for n, (name, _) in EXPERIMENTS.items()))
    ap.add_argument("experiments", nargs="*", metavar="EXPERIMENT",
                    help=f"experiments to run, by number (1-{len(EXPERIMENTS)}) or name, e.g. 1 4 5, "
                         "[1 4 5] or 1,4,5 (default: all)")
    ap.add_argument("--out", type=Path, default=ROOT / "results" / "experiments",
                    help="base output directory (default results/experiments)")
    ap.add_argument("--rerun", action="store_true",
                    help="run the chosen experiments again, even the runs already done (references included)")
    ap.add_argument("--plots-only", action="store_true", help="only make the figures, from the runs already done")
    ap.add_argument("--no-plots", action="store_true", help="only run the simulations")
    ap.add_argument("--max-procs", type=int, default=max(1, (os.cpu_count() or 2) - 2),
                    help="simulation processes running at once (default: CPU count - 2)")
    ap.add_argument("--dry-run", action="store_true", help="print the commands without running them")
    ap.add_argument("--list", action="store_true", help="list the experiments and their runs, and exit")
    a = ap.parse_args()
    try:
        experiments = select_experiments(a.experiments)
    except ValueError as e:
        ap.error(str(e))

    if a.list:
        for n in experiments:
            name, runs = EXPERIMENTS[n]
            print(f"{n} {name}")
            for r in runs:
                print(f"    {r:26s} {'done' if is_done(r, a.out) else '    '}  {RUNS[r][0]}")
        return

    names = list(dict.fromkeys(r for n in experiments for r in EXPERIMENTS[n][1]))   # each run once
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
