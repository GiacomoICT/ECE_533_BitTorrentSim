"""
    Figures from the CSV files written by src/sim/simulation.py.

    Reads peers.csv and series.csv from one or more result directories and writes:
        completion_cdf.png   CDF of the completion time of the honest leechers, one curve per configuration
        availability.png     entropy, min_rep and n_absent of the leecher-held copies over time, one line per run
        freerider_ratio.png  free-rider / honest median completion time per configuration
                             (written only if some run has free-riders that finished)
        piece_availability.png  copies of every piece held by honest leechers and by free-riders at four
                             moments of one run per configuration (from pieces.csv; written only if some
                             directory has it)
        last_piece.png       fraction of the honest leechers that waited longer than x for their last piece,
                             one curve per configuration, log-log (the last-piece problem)
        honest_entropy.png   entropy over time of the copies held by the honest leechers only, and by honest
                             leechers + free-riders, one line per run (from pieces.csv; written only if some
                             directory has it)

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
import matplotlib.patches
import matplotlib.ticker
import matplotlib.pyplot as plt

csv.field_size_limit(2**31 - 1)         # a pieces.csv cell lists one count per piece: longer than the default limit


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
        Per run: median completion time of the free-riders that finished divided by the median completion
        time of the honest leechers that finished (medians: a few very slow peers would dominate means). A run gives no ratio if no free-rider or no honest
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
    ratios = [statistics.median(v[FREE_RIDER]) / statistics.median(v["leecher"])
              for v in runs.values() if v[FREE_RIDER] and v["leecher"]]
    return ratios, sum(len(v[FREE_RIDER]) for v in runs.values()), sum(v["n_fr"] for v in runs.values())


def norm_entropy(counts):
    '''
        Shannon entropy of piece copy counts scaled to [0, 1], 1 = every piece equally replicated; nan when
        there is no copy. Same as metrics.norm_entropy, repeated so the simulator is not imported.
    '''
    total = sum(counts)
    if total == 0 or len(counts) < 2:
        return math.nan
    return -sum(c / total * math.log(c / total) for c in counts if c > 0) / math.log(len(counts))


def snapshot_entropies(dirs):
    '''
        Entropy of each pieces.csv snapshot of every directory that has one, as {(config, run): (times,
        honest, all)}, sorted by time: "honest" over the copies held by the honest leechers still downloading,
        "all" over those held by every peer still downloading (honest leechers + free-riders, the entropy of
        series.csv). nan when no peer of that kind holds a piece. The file is streamed: only the entropies are kept.
    '''
    runs = defaultdict(list)
    for i, d in enumerate(dirs):
        path = Path(d) / "pieces.csv"
        if not path.is_file():
            continue
        with open(path, newline="") as f:
            for r in csv.DictReader(f):
                honest = [int(x) for x in r["honest"].split()]
                both = [h + int(x) for h, x in zip(honest, r["freerider"].split())]
                runs[(tuple(r.get(c, "") for c in CONFIG_COLS), (i, r["seed"]))].append(
                    (float(r["t"]), norm_entropy(honest), norm_entropy(both)))
    return {k: tuple(map(list, zip(*sorted(v)))) for k, v in runs.items()}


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
    ax.set_ylabel("median free-rider ct / median honest ct")
    ax.set_title("Free-riders vs honest leechers")
    ax.set_ylim(0, max(m + s for m, s in zip(means, stds)) * 1.25)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return True


HONEST_COLOR, FREE_RIDER_COLOR = "#257de0", "#f47230"     # categorical slots 1-2 of a colour-blind-checked palette


def piece_moments(rows):
    '''
        Moments of one run (its peers.csv rows) shown by piece_availability.png, in time order, as
        [(label, time)]: when 10%, 50% and 90% of its honest leechers had completed, and when half of
        its free-riders had. A moment that never happened (too few peers finished) is left out.
    '''
    moments = []
    for kind, name, quantiles in (("leecher", "honest leechers", (0.1, 0.5, 0.9)), (FREE_RIDER, "free-riders", (0.5,))):
        n = sum(r["kind"] == kind for r in rows)
        done = sorted(float(r["t_complete"]) for r in rows if r["kind"] == kind and r["t_complete"] != "")
        for q in quantiles:
            k = math.ceil(q * n)                                # the k-th completion reaches the fraction q
            if n and k <= len(done):
                moments.append((f"{q:.0%} of {name} done", done[k - 1]))
    return sorted(moments, key=lambda m: m[1])


def select_snapshots(path, config, seed, times):
    '''
        Rows of pieces.csv (path) of one run, one per time: the last snapshot at or before that time (the
        first snapshot if all are later). Streams the file and keeps only those rows, since it can be large.
    '''
    best: dict[float, dict | None] = {t: None for t in times}
    first: dict | None = None
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            if r["seed"] != seed or tuple(r.get(c, "") for c in CONFIG_COLS) != config:
                continue
            ts = float(r["t"])
            if first is None or ts < float(first["t"]):
                first = r
            for t in times:
                if ts <= t and (best[t] is None or ts > float(best[t]["t"])):
                    best[t] = r
    return [best[t] or first for t in times] if first else []


def plot_piece_availability(dirs, peers, labels, path):
    '''
        Copies of every piece held by the peers still downloading: honest leechers (blue) with the
        free-riders' copies stacked on top (orange). One row per configuration, from the first of its runs
        that has pieces.csv; one panel per moment of piece_moments(). Pieces are sorted by honest copies, so
        those the honest leechers lack are on the left. The seeds online hold every piece: they are not drawn,
        only counted. Returns False, writing nothing, when no run has snapshots.
    '''
    have_pieces = {i for i, d in enumerate(dirs) if (Path(d) / "pieces.csv").is_file()}
    runs = defaultdict(lambda: defaultdict(list))               # config -> run -> peers rows
    for r in peers:
        if r["_run"][0] in have_pieces:
            runs[r["_config"]][r["_run"]].append(r)
    panels = []                                                 # (config label, run, [(moment, snapshot row)])
    for c, label in labels.items():
        if c not in runs:
            continue
        run = min(runs[c], key=lambda k: (k[0], int(k[1])))
        moments = piece_moments(runs[c][run])
        snaps = select_snapshots(Path(dirs[run[0]]) / "pieces.csv", c, run[1], [t for _, t in moments])
        cells = []                                              # (title, snapshot): moments sharing a snapshot share a panel
        for (moment, _), snap in zip(moments, snaps):
            if cells and cells[-1][1] is snap:
                cells[-1] = (f"{cells[-1][0]}\n{moment}", snap)
            else:
                cells.append((moment, snap))
        if cells:
            panels.append((label, run, cells))
    if not panels:
        return False

    ncols = max(len(p[2]) for p in panels)
    fig = plt.figure(figsize=(3.6 * ncols, 3.4 * len(panels) + 0.6), layout="constrained")
    subfigs = fig.subfigures(len(panels), 1, squeeze=False)[:, 0]
    for sub, (label, run, cells) in zip(subfigs, panels):
        axes = sub.subplots(1, ncols, squeeze=False)[0]         # own y-scale each: the swarm shrinks over time
        sub.suptitle(f"{label} (replication: seed {run[1]})", fontsize=10)
        for ax, (moment, snap) in zip(axes, cells):
            honest = [int(x) for x in snap["honest"].split()]
            free = [int(x) for x in snap["freerider"].split()]
            order = sorted(range(len(honest)), key=lambda i: (honest[i], free[i]))
            h = [honest[i] for i in order]
            top = [honest[i] + free[i] for i in order]
            edges = range(len(h) + 1)
            ax.stairs(h, edges, fill=True, color=HONEST_COLOR, lw=0)
            ax.stairs(top, edges, baseline=h, fill=True, color=FREE_RIDER_COLOR, lw=0)
            ax.stairs(h, edges, color="white", lw=0.6)          # thin gap between the two layers
            no_honest = sum(x == 0 for x in honest)
            only_free = sum(x == 0 and y > 0 for x, y in zip(honest, free))
            ax.text(0.03, 0.97, f"downloading: {snap['n_honest']} honest, {snap['n_freeriders']} free-riders\n"
                                f"seeds online (hold every piece): {snap['n_seeds']}\n"
                                f"pieces no honest leecher holds: {no_honest}\n"
                                f"   of which free-riders hold: {only_free}",
                    transform=ax.transAxes, va="top", ha="left", fontsize=7, color="#333333")
            ax.set_title(f"{moment}\nsnapshot t = {float(snap['t']):.0f} s", fontsize=8)
            ax.set_xlim(0, len(h))
            ax.set_ylim(0, max(1, max(top)) * 1.5)              # headroom for the text above the bars
            ax.yaxis.set_major_locator(matplotlib.ticker.MaxNLocator(integer=True))     # copies are whole peers
            ax.grid(axis="y", alpha=0.3)
            ax.tick_params(labelsize=7)
            ax.set_xlabel("pieces, sorted by honest copies", fontsize=8)
        for ax in axes[len(cells):]:
            ax.set_visible(False)
        axes[0].set_ylabel("peers holding the piece", fontsize=8)
    handles = [matplotlib.patches.Patch(color=HONEST_COLOR, label="honest leechers"),
               matplotlib.patches.Patch(color=FREE_RIDER_COLOR, label="free-riders")]
    fig.legend(handles=handles, loc="outside upper center", ncol=2, fontsize=8, frameon=False)
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return True


def plot_honest_entropy(dirs, labels, path):
    '''
        Normalized entropy of the piece copies over time, from the pieces.csv snapshots (snapshot_entropies):
        top, the copies held by the honest leechers still downloading; bottom, by honest leechers + free-riders,
        as the entropy of availability.png but only at the snapshot times. One thin line per run, coloured by
        configuration as in availability.png; snapshots with no copy are left blank. Returns False, writing
        nothing, when no directory has pieces.csv.
    '''
    runs = snapshot_entropies(dirs)
    if not runs:
        return False
    colors = plt.rcParams["axes.prop_cycle"].by_key()["color"]
    panels = ("normalized entropy\n(honest leechers only)", "normalized entropy\n(honest + free-riders)")
    fig, axes = plt.subplots(len(panels), 1, sharex=True, sharey=True, figsize=(8, 6.5))
    for k, (c, label) in enumerate(labels.items()):
        mine = [v for (rc, _), v in sorted(runs.items()) if rc == c]
        if not mine:
            print(f"warning: no pieces.csv for [{label}]: not in honest_entropy.png", file=sys.stderr)
            continue
        n = f"{len(mine)} run{'s' if len(mine) > 1 else ''}"
        for j, (t, honest, both) in enumerate(mine):
            for ax, y in zip(axes, (honest, both)):
                ax.plot(t, y, color=colors[k % len(colors)], lw=0.8, alpha=0.6,
                        label=f"{label} ({n})" if j == 0 and ax is axes[0] else None)
    for ax, ylabel in zip(axes, panels):
        ax.set_ylabel(ylabel)
        ax.grid(alpha=0.3)
    axes[0].set_title("Piece availability entropy among the peers downloading\n"
                      "(pieces.csv snapshots, one line per run)", fontsize=10)
    axes[-1].set_xlabel("time (s)")
    legend = axes[0].legend(fontsize=8)
    for line in legend.get_lines():          # legend lines thicker and opaque, unlike the run lines
        line.set_linewidth(2)
        line.set_alpha(1)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return True


LAST_PIECE_MARK = 60.0      # s: the legend of last_piece.png gives the fraction of honest leechers that waited longer


def last_piece_waits(rows):
    '''
        Wait for the last piece (last_gap: time between a peer's last two pieces, in s) of the honest leechers
        in rows that finished, sorted. Rows without the column (older result files) give none.
    '''
    return sorted(float(r["last_gap"]) for r in rows if r["kind"] == "leecher" and r.get("last_gap", "") != "")


def plot_last_piece(by_config, labels, path):
    '''
        Complementary CDF of the wait for the last piece of the honest leechers that finished: for every x,
        the fraction of them that waited longer than x, one curve per configuration (same colours as in
        availability.png). Both axes are logarithmic, so the few peers stuck on their last piece (the
        last-piece problem) stay visible. The legend gives the fraction that waited more than LAST_PIECE_MARK
        seconds, also marked by a dotted line. Returns False, writing nothing, when no configuration has data.
    '''
    colors = plt.rcParams["axes.prop_cycle"].by_key()["color"]
    fig, ax = plt.subplots(figsize=(8, 5))
    n_max, w_max = 0, 0.0
    for k, (c, label) in enumerate(labels.items()):
        waits = last_piece_waits(by_config.get(c, []))
        if not waits:
            continue
        n = len(waits)
        n_max, w_max = max(n_max, n), max(w_max, waits[-1])
        # (n - i) / n of the peers waited at least waits[i]; "pre" steps give exactly the fraction waiting longer
        # than x between two samples. A zero wait has no place on a log axis: it only lowers the first step.
        pts = [(w, (n - i) / n) for i, w in enumerate(waits) if w > 0]
        stuck = sum(w > LAST_PIECE_MARK for w in waits) / n
        ax.step([w for w, _ in pts], [y for _, y in pts], where="pre", color=colors[k % len(colors)],
                label=f"{label}: {stuck:.1%} wait > {LAST_PIECE_MARK:.0f} s ({n} peers)")
    if not n_max:
        plt.close(fig)
        return False
    ax.axvline(LAST_PIECE_MARK, color="gray", ls=":", lw=1)
    ax.text(LAST_PIECE_MARK * 1.05, 1.0, f"{LAST_PIECE_MARK:.0f} s", color="gray", fontsize=8, va="top")
    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_ylim(0.5 / n_max, 1.3)
    if w_max > 1:
        ax.set_xlim(left=0.1)       # nearly every peer waits longer than 0.1 s: shorter waits are only empty space
    ax.xaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v:g}"))
    ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{100 * v:g}%"))
    ax.set_xlabel("wait for the last piece: time between a peer's last two pieces (s)")
    ax.set_ylabel("honest leechers waiting longer")
    ax.set_title("Wait for the last piece (honest leechers)")
    ax.grid(alpha=0.3, which="major")
    ax.legend(fontsize=8, loc="lower left")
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
    if plot_piece_availability(a.dirs, peers, labels, out / "piece_availability.png"):
        written.append(out / "piece_availability.png")
    else:
        print("no directory has pieces.csv snapshots: piece_availability.png not written")
    if plot_last_piece(by_config, labels, out / "last_piece.png"):
        written.append(out / "last_piece.png")
    else:
        print("no honest leecher finished (or no last_gap column): last_piece.png not written")
    if plot_honest_entropy(a.dirs, labels, out / "honest_entropy.png"):
        written.append(out / "honest_entropy.png")
    else:
        print("no directory has pieces.csv snapshots: honest_entropy.png not written")
    print("wrote " + ", ".join(str(p) for p in written))


if __name__ == "__main__":
    main()
