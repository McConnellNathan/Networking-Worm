# Analysis output

Every **experiment** gets **analysis output**: LaTeX-ready graphs and tables written from its
recorded history. A **comparison** puts two to eight experiments side by side. Terms are
defined in [GLOSSARY.md](../GLOSSARY.md).

- [Per-experiment output](#per-experiment-output)
- [Growth models](#growth-models)
- [Experiment comparisons](#experiment-comparisons)

## Per-experiment output

After each experiment, `make experiment` writes LaTeX-ready graphs and tables for it into
`./output/<experiment name>/` (the name made folder-safe) and prints that folder:

| File | What it shows |
| --- | --- |
| `topology.pdf` / `.png` | Nodes clustered by network, routers between clusters, links as lines; colour is final health, initially infected nodes are outlined |
| `infection_curve.pdf` / `.png` | Cumulative infected nodes (and %) over time |
| `traffic.pdf` / `.png` | Background and infection messages sent over time (all zero without background messages) |
| `infection_heatmap.pdf` / `.png` | Each node's state (healthy, infected, offline) over time |
| `growth_models.pdf` / `.png` | The observed cumulative infections against the fitted growth models (see [Growth models](#growth-models)) |
| `summary.tex` | `tabular` table for `\input{}` (needs `\usepackage{booktabs}`): name, ID, topology, nodes, initially infected, final infected count and %, start/end, duration, end reason, time to 50% and 100% infected, best-fitting growth model (`---` if never reached) |
| `summary.json` / `.html` | The same table for the UI; the JSON also has the raw numbers |
| `growth_models.tex` / `.json` / `.html` | One row per growth model: status, equation with its parameters, R² and adjusted R² |
| `manifest.json` | The files above and the `analysis_version` that wrote them |

Files that already exist are kept. To make them again, or for an experiment recorded earlier, run
from the repository root (by ID or exact name):

```bash
python3 -m analysis <experiment-id-or-name> [--force]   # --library PATH, --output-root PATH
```

Output written by an older version of the analysis (an older or missing `analysis_version` in
its `manifest.json`) is rewritten in full the next time it is opened in the replay or made with
that command, so it gains the newer figures and tables. A folder whose manifest names another
experiment is never written into. Neither is a folder whose `manifest.json` cannot be read,
because its owner cannot be checked: delete that folder (or fix the file) to make the output
again.

A failed analysis is reported with that command but does not fail the experiment: its recorded
history is already in the library.

`make replays` shows the same output in an **Analysis** panel under each replay: the figures as
images, the summary table, and download links for the `.pdf` and `.tex` files. An experiment with no
output yet gets it written on first view (a spinner shows meanwhile); without matplotlib the panel
says how to install it. `python3 replay.py --output-dir PATH` reads and writes another output root
(default `./output`). The panel's files come from two read-only, loopback-only routes:
`GET /api/experiments/<id>/analysis` (the manifest plus its folder's `slug`) and
`GET /output/<slug>/<file>`, which serves only files that folder's manifest lists, never a path
with `..`, a `/` inside a segment, or a symlink leading out of the output root.

The analysis needs **matplotlib**, the project's only third-party Python package. `make setup`
installs it (`python3-matplotlib`). To install it on its own:

```bash
sudo dnf install python3-matplotlib                            # Fedora
python3 -m pip install --user matplotlib                       # or with pip, anywhere
```

Without it the experiment still runs and is recorded, and the summary says how to install it.


## Growth models

The `growth_models` figure and table compare how the infection actually spread with four growth
models, fitted by least squares to the experiment's **first infections**: one point (τ_k, k) per
node, the k-th node to be infected at τ_k. Seeded infections (the nodes the start command
infected) are included. The step plot's (0, 0) start point and end-of-experiment padding are not.

| Model | I(τ) | Differential equation | Fitted parameters (p) |
| --- | --- | --- | --- |
| Linear | `a·τ + b` | `dI/dτ = a` | a, b (2) |
| Quadratic | `a·τ² + b·τ + c` | `dI/dτ = 2a·τ + b` | a, b, c (3) |
| Exponential | `a·exp(r·τ)` | `dI/dτ = r·I` | a, r (2) |
| Logistic (SI) | `N / (1 + exp(−r·(τ − τ₀)))` | `dI/dτ = r·I·(1 − I/N)` | N, r, τ₀ (3) |

Assumptions:

- **τ origin**: τ is seconds since the earliest seeded infection, not since the experiment
  started, so start-up time does not count as growth. (With no seeded infection recorded, it
  is the first infection.) The figure draws each model over the observed span, shifted back
  onto the "time since start" axis.
- **Fitted N**: the logistic N is a fitted parameter, so it can settle below or above the
  experiment's node count. The node count only seeds the initial guess.
- **Minimum points**: adjusted R² needs n ≥ p + 2 infections, so 4 for the linear and
  exponential models, and 5 for the quadratic and logistic. A model with fewer is shown as
  *not fitted (needs ≥ k infections)*. So is a model whose infections all happened at the
  same moment, or whose fit is singular or does not converge, with the reason given. A
  model that was not fitted is left out of the plot and the ranking. Every file is still
  written.

How the fits are made (NumPy only, no SciPy): time is normalised, `z = (τ − mean τ) / std τ`,
and every least-squares problem is solved with `numpy.linalg.lstsq`, never by forming the
normal equations or a matrix inverse. The linear and quadratic models are a direct fit. The
exponential and logistic models start from a linearised guess (`ln I` against τ, or
`logit(I/N)` against τ using only the points with 0 < I < N, with N the node count). They are then refined by
Gauss–Newton on the raw counts, with step halving, an iteration cap of 100 and a relative
step tolerance of 10⁻¹⁰. Parameters are reported in original time.

R² and adjusted R² are computed on the raw infection counts:
`R² = 1 − SS_res/SS_tot` and `adj R² = 1 − (1 − R²)(n − 1)/(n − p − 1)`. When every count is
equal (SS_tot = 0), R² is undefined and the model is not ranked. The **best-fitting model**
is the fitted model with the highest adjusted R². A tie goes to the model with fewer
parameters. The figure draws it on top of the others and tags it "best fit".

How to read the `growth_models` figure:

- **Time window**: the x-axis shows only the infection window, from just before the earliest
  seeded infection to the last first infection, with a little padding. The flat tail after
  the last infection is left out (the `infection_curve` figure still shows the whole run).
- **Observed data**: the black step curve, with a point at each first infection. These points
  are what the models are fitted to.
- **Models**: each model has one colour and one line style, shared by the growth figures:
  linear solid, quadratic dashed, exponential dash-dot, logistic dotted. All are drawn at the
  same width and without markers.
- **Legend**: model names and tags only: "best fit", "not fitted" and "exceeds N". The
  equations, adjusted R² and the reasons a model was not fitted are in the growth model table.
- **N**: a thin grey line marks the node count N. Any part of a fitted curve above it is
  physically impossible. It is drawn faded in the model's own line style, never clamped, and
  the model's legend entry says "exceeds N". The y-axis stops at 1.5 N, and a curve cut there
  is marked with ▲.
- **Residuals**: the lower panel shows observed − predicted, in nodes, at each first infection
  for each fitted model, with a zero line. A good fit stays close to zero with no pattern; a
  model that is above then below then above again is the wrong shape for the data.

New metrics in `summary.json` → `metrics`. A value that is undefined is `null`, never `NaN`
or `Infinity`:

| Key | Meaning |
| --- | --- |
| `best_growth_model` | `linear`, `quadratic`, `exponential`, `logistic` or `null` |
| `growth.<model>.status` | `fitted` or `not fitted` |
| `growth.<model>.reason` | Why it was not fitted, or `null` |
| `growth.<model>.parameters` | The fitted parameters in original time (`a`, `b`, `c`, `r`, `N`, `tau0`) |
| `growth.<model>.r2`, `.adj_r2` | R² and adjusted R² on raw counts |

A good fit describes the observed curve. It does not show that the model's mechanism is how
the worm spread.

## Experiment comparisons

A comparison shows how propagation grew across two to eight experiments. In `make replays`,
tick the experiments on the dashboard and press **Compare selected**. The button is enabled
only with 2–8 ticked; eight is about as many colours as stay distinguishable. The comparison
view shows a table, then the chart, then every file as a download. **Back** returns to the
dashboard with the selection kept.

The `growth_comparison` chart draws each experiment's own **best-fitting model** (the one its
growth model table ranks first; nothing is fitted again):

- **Aligned at the seed**: x is τ, seconds since that experiment's earliest seeded infection.
- **% of nodes**: y is the percentage of that experiment's node count, with a grey line at 100 %.
- **Colour** is the experiment. **Line style** is the model, as in `growth_models`.
- Each curve covers only its experiment's observed span, with no extrapolation, and its
  observed first infections are faint points behind it.
- An experiment with no fitted model is drawn as points only, labelled "<name> — not fitted".
  The table says why.
- A curve above 100 % is drawn faded there, never clamped, and its legend entry says
  "exceeds N". The y-axis stops at 150 %, and a curve cut there is marked with ▲.

The `comparison` table has one row per experiment: name, topology, nodes, best-fitting model
(or "not fitted: <reason>"), its equation in nodes as fitted, adjusted R², final % infected,
and the **average infection time** (the mean gap between first infections, from the last
seeded infection on). An undefined value is `---` in LaTeX, `—` in the UI and `null` in the
JSON's `metrics`, never `NaN` or `Infinity`.

There is **no common observation time**: each experiment is compared over its whole observed
span.

Files go to `./output/comparisons/<slug>/`, where the slug is built from the sorted experiment
names, so the same selection in any order gives the same folder:

| File | What it holds |
| --- | --- |
| `growth_comparison.pdf` / `.png` | The chart |
| `comparison.tex` | The table as a `tabular` (needs `\usepackage{booktabs}`) |
| `comparison.json` / `.html` | The same table for the UI; the JSON's `metrics.experiments` has the raw numbers |
| `manifest.json` | Each experiment's run ID and name, the files above and the `analysis_version` |

A folder is reused while its experiments and `analysis_version` match. Output from an older
version is rewritten. A folder held by another set of experiments is refused and left as it
is. Renaming an experiment gives its later comparisons a new folder and leaves the old one
alone.

