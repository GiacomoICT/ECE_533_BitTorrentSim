# Setup

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows (PowerShell: .venv\Scripts\Activate.ps1)
source .venv/bin/activate         # macOS / Linux
pip install -r src/requirements.txt
python -m pytest src              # run every test
```

# Simulation options

```bash
python src/sim/simulation.py [options]
```

| Option | Values | Default | Sets |
|---|---|---|---|
| `--seeds N` | integer | `5` | Replications (seeds `0..N-1`) |
| `--jobs N` | integer | one per run, up to CPU count | Parallel processes |
| `--out DIR` | path | `results/<timestamp>/` | Output directory |
| `--policy P` | `tft`, `random` | `tft` | Peer selection (regular unchoke slots) |
| `--piece-policy P` | `rarest`, `sequential`, `random` | `rarest` | Piece selection |
| `--n-expected N` | integer ≥ 1 | `200` | Non-seed peers joining the run (honest leechers + free-riders) |
| `--n-seeds N` | integer ≥ 1 | `1` | Peers starting with every piece |
| `--n-pieces N` | integer ≥ 1 | `200` | Pieces of the file, 256 KiB each: file size = N × 256 KiB (`200` = 50 MiB, `2000` = 500 MiB, `8192` = 2 GiB) |
| `--until T` | seconds > 0 | `3600` | Time cap of each run (a run stops earlier once every non-seed peer completes) |
| `--free-riders F` | fraction in `[0, 1]` | `0` | Fraction of the non-seed peers that are free-riders (rounded to the nearest integer, halves up) |
| `--capacities C [C ...]` | bytes/s, e.g. `5e5 1e6` | `1000000` | Upload capacity of every honest leecher; several values run a sweep |
| `--capacity-classes CAP:F [...]` | e.g. `250e3:0.5 1e6:0.3 5e6:0.2` | none | Heterogeneous capacities (see below); cannot be combined with `--capacities` |
| `--seed-capacity C` | bytes/s | same as the honest leechers (`--capacities` value), `1000000` with `--capacity-classes` | Upload capacity of the seeds |
| `--arrivals A` | `flash`, `poisson`, `constant`, `uniform`, `decay` | `flash` | Arrival process of the non-seed peers (see below) |
| `--arrival-rate R` | peers/s > 0 | none | Needed by `poisson` and `constant` |
| `--arrival-window T` | seconds > 0 | none | Needed by `uniform` |
| `--arrival-tau T` | seconds > 0 | none | Needed by `decay` |
| `--seeding MEAN:F [...]` | e.g. `5:0.83 300:0.17`, `0:0.8 inf:0.2` | none (honest leechers never leave) | Seeding classes of the honest leechers (see below) |
| `--min-neighbors N` | integer ≥ 0 | `20` | A peer that falls below N neighbors gets new ones from the tracker; `0` disables refills |
| `--piece-dt T` | seconds ≥ 0 | `100` | Interval between two per-piece snapshots written to `pieces.csv`; `0` writes none |

## Free-riders

A free-rider downloads like an honest leecher but never uploads: it never unchokes anyone,
answers every request with "choked", and leaves the swarm as soon as it holds the whole file
(`--seeding` does not apply to it). Its `up_cap` is recorded as 0. The run waits for the
free-riders too: it ends when every non-seed peer has completed (or at `--until`).

## Heterogeneous capacities

`--capacity-classes` splits the **honest leechers** (free-riders excluded) exactly into the
given classes; the fractions must sum to 1. When the fractions do not give whole numbers, each
class gets `floor(n * fraction)` peers and the peers left over go one each to the classes with
the largest fractional parts (earlier class first on ties). Which peer gets which class is random
but fixed by the seed, so runs that differ only in policy have the same capacities.

## Arrival processes

Seeds are always online from t=0. The non-seed peers arrive as follows:

| `--arrivals` | Arrival times of the `n_expected` peers |
|---|---|
| `flash` | All at t=0 (flash crowd; the behaviour before this option existed) |
| `poisson` | Exponential inter-arrival times with rate `--arrival-rate` |
| `constant` | One peer every `1/rate` s: the k-th at `k / rate` |
| `uniform` | Independent, uniform in `[0, --arrival-window]` |
| `decay` | Independent, exponential with mean `--arrival-tau`: an arrival rate that decays as `exp(-t/tau)` |

With a staggered process, each peer joins at its arrival time and connects to the peers online
at that moment (in random order, within `n_neighbors` / `max_initiate`). Completion time `ct`
is measured from the peer's own arrival.

## Leaving after completion

`--seeding MEAN:FRACTION [...]` gives the **honest leechers** (free-riders excluded) a seeding
time: how long a peer stays online as a seed after completing. The leechers are split exactly into
the classes, the same way as `--capacity-classes` (fractions sum to 1). Each peer then draws an
exponential seeding time with its class mean, so `MEAN` is the average, not a fixed time.
`0` = leaves as soon as it completes, `inf` = never leaves.

| Peers | After completing |
|---|---|
| Initial seeds | Never leave |
| Honest leechers | Stay their seeding time (without `--seeding`: never leave) |
| Free-riders | Leave at once, always |

Examples: `--seeding 5:0.83 300:0.17` (most leave within seconds, 17% "generous" peers stay ~5 min,
in the spirit of the measurement in which only 17% of peers stayed an hour or more after finishing),
`--seeding 60:1` (one exponential class: the seed departure rate γ = 1/60 of Qiu & Srikant's
fluid model), `--seeding 0:1` (everyone leaves at once). Seeding times are relative to the
simulated download time, so pick the means against the `ct` of your runs. Departures matter
most with staggered arrivals: with `flash`, everyone finishes at about the same time.

## Neighbor refill

Peers that lose neighbors get new ones, as a BitTorrent client re-announcing to the tracker:

- A neighbor is lost when it leaves, or when the connection is closed because **both peers are
  complete** (a peer that completes closes its connections to complete neighbors; two complete
  peers are never connected, the initial seeds included).
- At the end of that instant, every online peer left with fewer than `--min-neighbors` neighbors
  (default 20, the usual BitTorrent threshold) connects again to the peers online, in random
  order, within `n_neighbors` / `max_initiate`. A complete peer only connects to peers still
  downloading. `--min-neighbors 0` disables refills (connections are still closed).

## Examples

```bash
python src/sim/simulation.py                                  # defaults
python src/sim/simulation.py --seeds 10 --jobs 4 --out results/run1
python src/sim/simulation.py --policy random                  # random peer selection
python src/sim/simulation.py --piece-policy sequential        # sequential pieces
python src/sim/simulation.py --piece-policy random            # random pieces
python src/sim/simulation.py --capacities 250e3 500e3 1e6 2e6 # capacity sweep
python src/sim/simulation.py --policy random --piece-policy random --capacities 5e5 1e6 --seeds 10 --out results/combo
python src/sim/simulation.py --n-expected 1000 --n-seeds 2    # larger swarm
python src/sim/simulation.py --free-riders 0.2 --out results/fr_tft
python src/sim/simulation.py --free-riders 0.2 --policy random --out results/fr_random
python src/sim/simulation.py --capacity-classes 250e3:0.5 1e6:0.3 5e6:0.2 --seed-capacity 2e6
python src/sim/simulation.py --arrivals poisson --arrival-rate 2 --until 7200
python src/sim/simulation.py --arrivals decay --arrival-tau 60
python src/sim/simulation.py --arrivals poisson --arrival-rate 2 --seeding 5:0.83 300:0.17   # churn
python src/sim/simulation.py --arrivals poisson --arrival-rate 2 --seeding 0:1               # nobody seeds
```

## Output files

- `peers.csv`: one row per peer per seed. Besides the run parameters it holds `kind`
  (`seed`, `leecher`, `freerider`), `up_cap`, `t_arrival`, `ct` and the per-peer metrics, among them:
  `t_leave` (departure time, empty if still online at the end), `up_seeding` (pieces uploaded
  after completing; 0 for the initial seeds, whose uploads are all in `up`), and for honest
  leechers `seed_class` (mean of its seeding class) and `seed_time` (its drawn seeding time;
  `inf` = never leaves). `seed_class` and `seed_time` are empty for seeds and free-riders.
- `series.csv`: one row per sample per seed (`entropy`, `min_rep`, `n_absent`, `n_leechers`,
  `n_seeds`). `n_leechers` counts every online peer still downloading, free-riders included.
- `pieces.csv`: one row per snapshot (every `--piece-dt` seconds from t=0) per seed. `honest` and
  `freerider` list, piece 0 first and space-separated, how many honest leechers and how many
  free-riders still downloading hold each piece. `n_honest`, `n_freeriders` and `n_seeds` count the
  peers online; the seeds (initial seeds and honest leechers that completed) hold every piece and are
  in neither list.
- `summary.csv`: one row per (`upload_bw` of the run, `kind`, `up_cap`), seeds excluded, with
  `n_peers`, `n_done` and completion-time statistics.
- `config.json`: the `cfg` and `sim` parameters used.

Every row of `peers.csv` and `series.csv` carries the run parameters `policy`, `piece_policy`,
`upload_bw` (empty with capacity classes), `capacity_classes`, `seed_capacity`, `free_riders`,
`arrivals`, `arrival_param`, `seeding` (empty without `--seeding`), `min_neighbors`, `n_expected`,
`n_initial_seeds` and `n_pieces`.

# Plots

```bash
python src/analysis/plot_results.py DIR [DIR ...] [--out OUTDIR]
```

Reads `peers.csv` and `series.csv` from each result directory (default output:
`results/figures-<timestamp>/`) and writes:

| File | Content |
|---|---|
| `completion_cdf.png` | CDF of the completion time of the honest leechers, one curve per configuration. The y-axis is over every honest leecher, so a curve ending below 1 means some did not finish |
| `availability.png` | `entropy`, `min_rep` and `n_absent` over time, one thin line per run, coloured by configuration. Samples with no leecher online are left blank |
| `piece_availability.png` | Copies of every piece held by the honest leechers (blue) and by the free-riders (orange, stacked on top), one row per configuration (its first run with `pieces.csv`), at the snapshots just before 10%, 50% and 90% of the honest leechers and 50% of the free-riders had completed. Pieces are sorted by honest copies, so those the honest leechers lack are on the left; each panel counts the peers online and the pieces no honest leecher holds. Not written if no directory has `pieces.csv` |
| `freerider_ratio.png` | Per configuration with free-riders: mean over runs of (median free-rider `ct` / median honest `ct`) of each run, error bar = standard deviation over runs. Only free-riders and honest leechers that finished are counted (a warning says how many did not). Not written if no run has free-riders |
| `honest_entropy.png` | Normalized entropy of the piece copies over time, from the `pieces.csv` snapshots (every `--piece-dt` s), one thin line per run coloured by configuration: top, the copies held by the **honest leechers** still downloading only; bottom, by honest leechers + free-riders (the `entropy` of `availability.png`, at the snapshot times only). Snapshots with no copy are left blank. Not written if no directory has `pieces.csv` |
| `last_piece.png` | Wait for the last piece (`last_gap`, the time between a peer's last two pieces) of the honest leechers that finished: for every x, the fraction that waited longer than x, one curve per configuration, both axes logarithmic so the peers stuck on their last piece stay visible. The legend gives the fraction that waited more than 60 s (dotted line) |

A configuration is one combination of run parameters; the labels name only the parameters that
differ between the loaded directories. Runs of the same configuration are pooled.

```bash
# completion time under each piece-selection policy
python src/sim/simulation.py --seeds 10 --piece-policy rarest --out results/rarest
python src/sim/simulation.py --seeds 10 --piece-policy sequential --out results/sequential
python src/sim/simulation.py --seeds 10 --piece-policy random --out results/random
python src/analysis/plot_results.py results/rarest results/sequential results/random --out results/fig_pieces

# free-riders with and without tit-for-tat
python src/sim/simulation.py --seeds 10 --free-riders 0.2 --policy tft --out results/fr_tft
python src/sim/simulation.py --seeds 10 --free-riders 0.2 --policy random --out results/fr_random
python src/analysis/plot_results.py results/fr_tft results/fr_random --out results/fig_freeriders
```

# The project experiments

```bash
python src/run_experiments.py                      # every experiment
python src/run_experiments.py ablation             # packet 1: experiments 1-4
python src/run_experiments.py conditions           # packet 2: experiments 5-8
python src/run_experiments.py 1 4 5                # only experiments 1, 4 and 5 ([1 4 5] and 1,4,5 work too)
python src/run_experiments.py free_riders departures   # experiments 7 and 8, by name
python src/run_experiments.py --list               # packets, experiments, their runs, and which runs are done
python src/run_experiments.py 6 --dry-run          # print the commands only
python src/run_experiments.py 3 --plots-only       # figures from the runs already done
python src/run_experiments.py 4 --rerun --max-procs 5
python src/run_experiments.py --runs tft_random_fr25_cap15_60_25   # one run only (e.g. split an experiment over two PCs)
```

The experiments come in two packets. In each comparison the first run is the reference.

**`ablation`**: the baseline (random peer selection, random pieces, no free riders) and one choice at a time.

| # | Name | Runs compared |
|---|---|---|
| 1 | `baseline` | the baseline alone |
| 2 | `baseline_free_riders` | baseline vs baseline + 25% free riders |
| 3 | `piece_selection` | baseline (random pieces) vs rarest-first vs sequential, random peers, no free riders |
| 4 | `peer_selection` | baseline + 25% free riders vs tit-for-tat + 25% free riders, random pieces, leecher capacities `250e3:0.15 500e3:0.6 1e6:0.25` (both runs simulated for this experiment) |

**`conditions`**: the standard swarm (tit-for-tat, rarest-first, 25% free riders; 10 seeds) under harder conditions.

| # | Name | Runs compared |
|---|---|---|
| 5 | `flash_crowd` | Poisson arrivals vs all peers at t=0 |
| 6 | `file_size` | 50 MiB vs 500 MiB vs 2 GiB |
| 7 | `free_riders` | 0% vs 10% vs 25% vs 50% free riders |
| 8 | `departures` | calibrated seeding vs leaving at once (10 seeds) |

Unless the table says otherwise: tit-for-tat, rarest-first, 500 peers of which 25% free riders,
1 seed at 1e6 B/s, leecher capacities `250e3:0.55 500e3:0.3 1e6:0.15`, Poisson arrivals at 0.1/s,
seeding `5:0.7932 1500:0.2034 inf:0.0034`, 500 MiB (2000 pieces), 5 seeds, `--until 300000`.
The seeding is calibrated on the 500 MiB file and kept in seconds for the other sizes. In the measurement
it reproduces, 17% of peers stayed an hour or more after finishing and about 3.1% ten hours or more,
with downloads of about 240 kbps (a 500 MiB download: ~4.9 h). A 500 MiB download takes ~1500 s here,
about 12 times less, so the times are divided by 12: 17% stay 300 s or more and 3.1% 3000 s or more.

`src/run_experiments.py` holds this plan: the parameters shared by every run (`COMMON`), one entry
per configuration (`RUNS`) and the runs each experiment compares (`EXPERIMENTS`). An experiment
includes the reference runs its figures need, and a run shared by several experiments is simulated
once. Each run is one `simulation.py` call written to `results/experiments/<run>/`, with `sim.log`
(the simulator's output) and `command.txt` (written only when the run succeeds). A run whose
`command.txt` matches the current parameters is skipped, so the script can be stopped and restarted.
Several runs go at once, up to `--max-procs` simulation processes (default: CPU count - 2), longest
first. Experiment N's figures are written as `results/experiments/figures/N_<name>_completion_cdf.png`,
`N_<name>_availability.png`, `N_<name>_piece_availability.png`, `N_<name>_last_piece.png`,
`N_<name>_honest_entropy.png` (runs with `pieces.csv` only) and, with
free-riders, `N_<name>_freerider_ratio.png`.
