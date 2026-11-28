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
| `--until T` | seconds > 0 | `3600` | Time cap of each run (a run stops earlier once every non-seed peer completes) |
| `--free-riders F` | fraction in `[0, 1]` | `0` | Fraction of the non-seed peers that are free-riders (rounded to the nearest integer, halves up) |
| `--capacities C [C ...]` | bytes/s, e.g. `5e5 1e6` | `1000000` | Upload capacity of every honest leecher; several values run a sweep |
| `--capacity-classes CAP:F [...]` | e.g. `250e3:0.5 1e6:0.3 5e6:0.2` | none | Heterogeneous capacities (see below); cannot be combined with `--capacities` |
| `--seed-capacity C` | bytes/s | same as the honest leechers (`--capacities` value), `1000000` with `--capacity-classes` | Upload capacity of the seeds |
| `--arrivals A` | `flash`, `poisson`, `constant`, `uniform`, `decay` | `flash` | Arrival process of the non-seed peers (see below) |
| `--arrival-rate R` | peers/s > 0 | none | Needed by `poisson` and `constant` |
| `--arrival-window T` | seconds > 0 | none | Needed by `uniform` |
| `--arrival-tau T` | seconds > 0 | none | Needed by `decay` |

## Free-riders

A free-rider downloads like an honest leecher but never uploads: it never unchokes anyone,
answers every request with "choked", and leaves the swarm as soon as it holds the whole file.
Its `up_cap` is recorded as 0. The run waits for the free-riders too: it ends when every
non-seed peer has completed (or at `--until`).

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
```

## Output files

- `peers.csv`: one row per peer per seed. Besides the run parameters it holds `kind`
  (`seed`, `leecher`, `freerider`), `up_cap`, `t_arrival`, `ct` and the per-peer metrics.
- `series.csv`: one row per sample per seed (`entropy`, `min_rep`, `n_absent`, `n_leechers`,
  `n_seeds`). `n_leechers` counts every online peer still downloading, free-riders included.
- `summary.csv`: one row per (`upload_bw` of the run, `kind`, `up_cap`), seeds excluded, with
  `n_peers`, `n_done` and completion-time statistics.
- `config.json`: the `cfg` and `sim` parameters used.

Every row of `peers.csv` and `series.csv` carries the run parameters `policy`, `piece_policy`,
`upload_bw` (empty with capacity classes), `capacity_classes`, `seed_capacity`, `free_riders`,
`arrivals`, `arrival_param`, `n_expected` and `n_initial_seeds`.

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
| `freerider_ratio.png` | Per configuration with free-riders: mean over runs of (mean free-rider `ct` / mean honest `ct`) of each run, error bar = standard deviation over runs. Only free-riders and honest leechers that finished are counted (a warning says how many did not). Not written if no run has free-riders |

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
