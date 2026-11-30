"""
    Figures from the CSV files written by src/sim/simulation.py.

    Reads peers.csv and series.csv from one or more result directories and writes:
        completion_cdf.png   CDF of the completion time of the honest leechers, one curve per configuration
        availability.png     entropy, min_rep and n_absent of the leecher-held copies over time, one line per run
        freerider_ratio.png  free-rider / honest mean completion time per configuration
                             (written only if some run has free-riders that finished)

    A configuration is one combination of the run parameters in CONFIG_COLS. Curves and bars are
    labelled with the parameters that differ between the loaded configurations; the runs of one
    configuration (its seeds, possibly from several directories) are pooled.

    Usage (with the project venv):
        python src/analysis/plot_results.py results/rarest results/sequential results/random
        python src/analysis/plot_results.py results/fr_tft results/fr_random --out results/figures
"""
import argparse, csv, math, statistics, sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import matplotlib
matplotlib.use("Agg")                   # write files only, never open a window
import matplotlib.pyplot as plt


# run parameters that simulation.py writes in every row; older result files may lack some of them
CONFIG_COLS = ("policy", "piece_policy", "upload_bw", "capacity_classes", "seed_capacity",
               "free_riders", "arrivals", "arrival_param", "seeding", "min_neighbors",
               "n_expected", "n_initial_seeds", "n_pieces")
FREE_RIDER = "freerider"                # same value as peer.FREE_RIDER; repeated so the simulator is not imported


def load(dirs):
    '''
        Rows of peers.csv and series.csv of every directory, as dicts of strings, each with two extra
        keys: "_config" (tuple of the CONFIG_COLS values, "" when missing) and "_run" (directory index, seed).
    '''
    peers, series = [], []
    for i, d in enumerate(dirs):
        for name, rows in (("peers.csv", peers), ("series.csv", series)):
            with open(Path(d) / name, newline="") as f:
                for r in csv.DictReader(f):
                    r["_config"] = tuple(r.get(c, "") for c in CONFIG_COLS)
                    r["_run"] = (i, r["seed"])
                    rows.append(r)
    return peers, series


def config_labels(configs):
    '''{configuration: label}, each label naming only the parameters that differ between the configurations.'''
    configs = sorted(set(configs))
    varying = [j for j in range(len(CONFIG_COLS)) if len({c[j] for c in configs}) > 1]
    if not varying:
        return {c: "all runs" for c in configs}
    return {c: ", ".join(f"{CONFIG_COLS[j]}={c[j] or '-'}" for j in varying) for c in configs}


def completion_cdf(rows):
    '''
        Empirical CDF of the completion time of the honest leechers in rows, as (times, fractions, n).
        The fractions are over all n honest leechers, finished or not, so the curve ends below 1
        when some did not finish before the horizon.
    '''
    honest = [r for r in rows if r["kind"] == "leecher"]
    times = sorted(float(r["ct"]) for r in honest if r["ct"] != "")
    return times, [(k + 1) / len(honest) for k in range(len(times))], len(honest)


def freerider_ratios(rows):
    '''
        Per run: mean completion time of the free-riders that finished divided by the mean completion
        time of the honest leechers that finished. A run gives no ratio if no free-rider or no honest
        leecher finished. Returns (ratios, free-riders that finished, free-riders in total).
    '''
    runs = defaultdict(lambda: {"leecher": [], FREE_RIDER: [], "n_fr": 0})
    for r in rows:
        if r["kind"] not in ("leecher", FREE_RIDER):
            continue
        run = runs[r["_run"]]
        run["n_fr"] += r["kind"] == FREE_RIDER
        if r["ct"] != "":
            run[r["kind"]].append(float(r["ct"]))
    ratios = [statistics.mean(v[FREE_RIDER]) / statistics.mean(v["leecher"])
              for v in runs.values() if v[FREE_RIDER] and v["leecher"]]
    return ratios, sum(len(v[FREE_RIDER]) for v in runs.values()), sum(v["n_fr"] for v in runs.values())


def plot_completion_cdf(by_config, labels, path):
    fig, ax = plt.subplots(figsize=(8, 5))
    for c, label in labels.items():
        times, fracs, n = completion_cdf(by_config.get(c, []))
        if not times:
            if n:
                print(f"warning: no honest leecher finished in [{label}]", file=sys.stderr)
            continue
        ax.step([0.0] + times, [0.0] + fracs, where="post", label=f"{label} ({len(times)}/{n} done)")
    ax.set_xlabel("completion time (s)")
    ax.set_ylabel("fraction of honest leechers done")
    ax.set_title("Download completion time of the honest leechers")
    ax.set_ylim(0, 1.02)
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def plot_availability(series, labels, path):
    '''
        Entropy, min_rep and n_absent over time: one thin line per run, coloured by configuration.
        The three columns describe the copies held by leechers, so samples with no leecher online
        (n_leechers == 0) are left blank instead of being drawn.
    '''
    runs = defaultdict(list)
    for r in series:
        runs[(r["_config"], r["_run"])].append(r)
    colors = plt.rcParams["axes.prop_cycle"].by_key()["color"]
    panels = (("entropy", "normalized entropy"),
              ("min_rep", "min_rep\n(fewest leecher copies)"),
              ("n_absent", "n_absent\n(pieces no leecher holds)"))
    fig, axes = plt.subplots(len(panels), 1, sharex=True, figsize=(8, 9))
    for k, (c, label) in enumerate(labels.items()):
        color = colors[k % len(colors)]
        first = True
        for (rc, _), rows in runs.items():
            if rc != c:
                continue
            t = [float(r["t"]) for r in rows]
            live = [int(r["n_leechers"]) > 0 for r in rows]
            for ax, (col, _) in zip(axes, panels):
                y = [float(r[col]) if ok else math.nan for r, ok in zip(rows, live)]
                ax.plot(t, y, color=color, lw=0.8, alpha=0.6, label=label if first and ax is axes[0] else None)
            first = False
    for ax, (_, ylabel) in zip(axes, panels):
        ax.set_ylabel(ylabel)
        ax.grid(alpha=0.3)
    axes[0].set_title("Piece availability among leechers (one line per run)")
    axes[-1].set_xlabel("time (s)")
    legend = axes[0].legend(fontsize=8)
    for line in legend.get_lines():          # legend lines thicker and opaque, unlike the run lines
        line.set_linewidth(2)
        line.set_alpha(1)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def plot_freerider_ratio(by_config, labels, path):
    '''
        One bar per configuration with free-riders: mean over its runs of the per-run ratio
        (see freerider_ratios), error bar = standard deviation over the runs (none with a single run).
        Returns False, writing nothing, when no configuration has a ratio.
    '''
    names, means, stds, counts = [], [], [], []
    for c, label in labels.items():
        ratios, done, total = freerider_ratios(by_config.get(c, []))
        if done < total:
            print(f"warning: {total - done}/{total} free-riders did not finish in [{label}]; "
                  "the ratio uses only those that did", file=sys.stderr)
        if ratios:
            names.append(label)
            means.append(statistics.mean(ratios))
            stds.append(statistics.stdev(ratios) if len(ratios) > 1 else 0.0)
            counts.append(len(ratios))
    if not names:
        return False
    fig, ax = plt.subplots(figsize=(max(5, 1.8 * len(names)), 4.5))
    x = list(range(len(names)))
    ax.bar(x, means, yerr=stds, capsize=4, color="#4c72b0")
    ax.axhline(1, color="gray", ls="--", lw=1)          # 1 = free-riders as fast as honest leechers
    for xi, m, s, n in zip(x, means, stds, counts):
        ax.text(xi, m + s, f"{m:.2f}\n{n} run{'s' if n > 1 else ''}", ha="center", va="bottom", fontsize=8)
    ax.set_xticks(x, names, rotation=15 if len(names) > 2 else 0, ha="right" if len(names) > 2 else "center",
                  fontsize=8)
    ax.set_ylabel("mean free-rider ct / mean honest ct")
    ax.set_title("Free-riders vs honest leechers")
    ax.set_ylim(0, max(m + s for m, s in zip(means, stds)) * 1.25)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return True


def main():
    ap = argparse.ArgumentParser(description="Plot the CSV files written by src/sim/simulation.py.")
    ap.add_argument("dirs", type=Path, nargs="+", help="result directories holding peers.csv and series.csv")
    ap.add_argument("--out", type=Path, default=None, help="output directory (default: results/figures-<timestamp>/)")
    a = ap.parse_args()
    for d in a.dirs:
        for name in ("peers.csv", "series.csv"):
            if not (d / name).is_file():
                ap.error(f"{d / name} not found")
    out = a.out or Path(__file__).resolve().parents[2] / "results" / datetime.now().strftime("figures-%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)

    peers, series = load(a.dirs)
    labels = config_labels([r["_config"] for r in peers] + [r["_config"] for r in series])
    by_config = defaultdict(list)
    for r in peers:
        by_config[r["_config"]].append(r)

    written = [out / "completion_cdf.png", out / "availability.png"]
    plot_completion_cdf(by_config, labels, written[0])
    plot_availability(series, labels, written[1])
    if plot_freerider_ratio(by_config, labels, out / "freerider_ratio.png"):
        written.append(out / "freerider_ratio.png")
    else:
        print("no run has free-riders that finished: freerider_ratio.png not written")
    print("wrote " + ", ".join(str(p) for p in written))


if __name__ == "__main__":
    main()
