"""Growth models fitted to an experiment's first infections. NumPy only, no matplotlib.

The observations are ``(τ_k, k)``: τ is seconds since the earliest seeded
infection and k the cumulative number of infected nodes. Four models are fitted
by least squares (see the README's "Growth models and conditioning"):

========== ================================ ==================
Model      I(τ)                             Fitted parameters
========== ================================ ==================
linear     a·τ + b                          a, b
quadratic  a·τ² + b·τ + c                   a, b, c
exponential a·exp(r·τ)                      a, r
logistic   N / (1 + exp(−r·(τ − τ₀)))       N, r, τ₀
========== ================================ ==================

Every fit works on normalised time ``z = (τ − mean τ) / std τ`` and solves with
``numpy.linalg.lstsq``; the exponential and logistic models start from a
log/logit linearised guess and are refined by Gauss–Newton on raw counts.
Parameters are reported in original time; R² is computed on raw counts. A model
that cannot be fitted is returned as "not fitted" with its reason, never raised.
"""

from dataclasses import dataclass, field

import numpy as np

MODELS = ("linear", "quadratic", "exponential", "logistic")
LABELS = {"linear": "Linear", "quadratic": "Quadratic", "exponential": "Exponential",
          "logistic": "Logistic (SI)"}
PARAMETERS = {"linear": ("a", "b"), "quadratic": ("a", "b", "c"), "exponential": ("a", "r"),
              "logistic": ("N", "r", "tau0")}
FITTED, NOT_FITTED = "fitted", "not fitted"
MAX_ITERATIONS = 100
STEP_TOLERANCE = 1e-10  # relative: stop when |step| ≤ tol·(|θ| + tol)
# When no fraction of a step lowers the error, the fit has stalled. That is convergence only
# if the full step was already this small (float noise at the minimum); otherwise not fitted.
STALL_TOLERANCE = 1e-6
TIE_TOLERANCE = 1e-9  # adjusted R² this close counts as a tie


class _NotFitted(Exception):
    """A model could not be fitted; the message is the reason shown to the user."""


def _finite(value):
    """``value`` as a float, or ``None`` when it is undefined (NaN, ±Infinity or ``None``)."""
    if value is None:
        return None
    value = float(value)
    return value if np.isfinite(value) else None


@dataclass(frozen=True)
class Fit:
    """One growth model's result.

    ``status`` is ``FITTED`` or ``NOT_FITTED`` (``reason`` says why).
    ``parameters`` are in original time (empty when not fitted). ``r2`` and
    ``adj_r2`` are ``None`` when not fitted or undefined (every count equal).
    """

    model: str
    status: str
    reason: str | None = None
    parameters: dict = field(default_factory=dict)
    r2: float | None = None
    adj_r2: float | None = None
    nodes: int = 0
    _curve: object = field(default=None, repr=False, compare=False)

    @property
    def fitted(self):
        return self.status == FITTED

    @property
    def label(self):
        return LABELS[self.model]

    def predict(self, taus):
        """The model's infection count at each τ (seconds since the earliest seed)."""
        if self._curve is None:
            raise ValueError(f"the {self.model} model was not fitted")
        with np.errstate(over="ignore", invalid="ignore"):
            return self._curve(np.asarray(taus, dtype=float))

    def equation(self, latex=False):
        """``I = …`` with the fitted parameters (LaTeX math when ``latex``), or ``None``."""
        if not self.fitted:
            return None
        p = self.parameters
        tau = r"\tau" if latex else "τ"
        if self.model == "linear":
            text = f"{_number(p['a'], latex)}{tau}{_signed(p['b'], latex)}"
        elif self.model == "quadratic":
            square = r"\tau^2" if latex else "τ²"
            text = (f"{_number(p['a'], latex)}{square}{_signed(p['b'], latex)}{tau}"
                    f"{_signed(p['c'], latex)}")
        elif self.model == "exponential":
            if latex:
                text = rf"{_number(p['a'], latex)}\,e^{{{_number(p['r'], latex)}\tau}}"
            else:
                text = f"{_number(p['a'], latex)}·exp({_number(p['r'], latex)}τ)"
        else:
            shift = f"{tau}{_signed(-p['tau0'], latex)}"
            exponent = f"-{_number(p['r'], latex)}({shift})"
            power = f"e^{{{exponent}}}" if latex else f"exp({exponent})"
            text = f"{_number(p['N'], latex)}/(1 + {power})"
        return f"$I = {text}$" if latex else f"I = {text}"


def _number(value, latex=False):
    """Four significant figures; ``1.2\\times10^{5}`` in LaTeX instead of ``1.2e+05``."""
    text = f"{value:.4g}"
    if latex and "e" in text:
        mantissa, exponent = text.split("e")
        return rf"{mantissa}\times10^{{{int(exponent)}}}"
    return text


def _signed(value, latex=False):
    """`` + 1.2`` or `` - 1.2``, to follow another term."""
    return f" {'-' if value < 0 else '+'} {_number(abs(value), latex)}"


def _not_fitted(model, reason, nodes):
    return Fit(model, NOT_FITTED, reason=reason, nodes=nodes)


def _solve(matrix, values, what="design matrix"):
    """Least-squares coefficients of ``matrix @ x ≈ values``; raises when rank-deficient."""
    coefficients, _, rank, _ = np.linalg.lstsq(matrix, values, rcond=None)
    if rank < matrix.shape[1] or not np.all(np.isfinite(coefficients)):
        raise _NotFitted(f"singular {what}")
    return coefficients


def _gauss_newton(curve, jacobian, theta, values):
    """Refine ``theta`` so ``curve(theta)`` fits ``values``; Gauss–Newton with step halving.

    Each step solves ``J δ ≈ residual`` with ``lstsq``. Raises ``_NotFitted``
    when a Jacobian is singular, the fit stalls away from a minimum, or the
    iteration cap is reached.
    """
    def small(step, theta, tolerance):
        return np.linalg.norm(step) <= tolerance * (np.linalg.norm(theta) + tolerance)

    theta = np.asarray(theta, dtype=float)
    cost = np.sum((values - curve(theta)) ** 2)
    for _ in range(MAX_ITERATIONS):
        residual = values - curve(theta)
        matrix = jacobian(theta)
        if not np.all(np.isfinite(matrix)):
            raise _NotFitted("did not converge (overflow)")
        step = _solve(matrix, residual, "Jacobian")
        if small(step, theta, STEP_TOLERANCE):
            return theta
        scale = 1.0
        while True:
            candidate = theta + scale * step
            new_cost = np.sum((values - curve(candidate)) ** 2)
            if np.isfinite(new_cost) and new_cost < cost:
                break
            scale /= 2
            if small(scale * step, theta, STEP_TOLERANCE):  # no step lowers the error
                if small(step, theta, STALL_TOLERANCE):
                    return theta  # already at the minimum, up to rounding
                raise _NotFitted("did not converge (stalled)")
        theta, cost = candidate, new_cost
    raise _NotFitted(f"did not converge in {MAX_ITERATIONS} iterations")


def _fit_linear(z, y, mean, std, nodes):
    c0, c1 = _solve(np.column_stack([np.ones_like(z), z]), y)
    a = c1 / std
    return {"a": a, "b": c0 - c1 * mean / std}, lambda t: c0 + c1 * (t - mean) / std


def _fit_quadratic(z, y, mean, std, nodes):
    c0, c1, c2 = _solve(np.column_stack([np.ones_like(z), z, z * z]), y)
    parameters = {
        "a": c2 / std ** 2,
        "b": c1 / std - 2 * c2 * mean / std ** 2,
        "c": c0 - c1 * mean / std + c2 * mean ** 2 / std ** 2,
    }

    def curve(t):
        u = (t - mean) / std
        return c0 + c1 * u + c2 * u * u
    return parameters, curve


def _fit_exponential(z, y, mean, std, nodes):
    # In z: I = A·exp(s·z), where s = r·std and A = a·exp(r·mean).
    if np.any(y <= 0):
        raise _NotFitted("a count ≤ 0 has no logarithm for an initial guess")
    c0, c1 = _solve(np.column_stack([np.ones_like(z), z]), np.log(y))

    def model(theta):
        with np.errstate(over="ignore", invalid="ignore"):
            return theta[0] * np.exp(theta[1] * z)

    def jacobian(theta):
        with np.errstate(over="ignore", invalid="ignore"):
            grow = np.exp(theta[1] * z)
            return np.column_stack([grow, theta[0] * z * grow])

    big_a, s = _gauss_newton(model, jacobian, [np.exp(c0), c1], y)
    r = s / std
    with np.errstate(over="ignore", under="ignore"):
        a = big_a * np.exp(-r * mean)
    return {"a": a, "r": r}, lambda t: big_a * np.exp(s * (t - mean) / std)


def _fit_logistic(z, y, mean, std, nodes):
    # In z: I = N / (1 + exp(−s·(z − z0))), where s = r·std and z0 = (τ0 − mean)/std.
    # N is fitted too. The node count only seeds the guess (it bounds N for a full run).
    if nodes <= 0:
        raise _NotFitted("no nodes")
    inside = (y > 0) & (y < nodes)
    if np.count_nonzero(inside) < 2 or np.ptp(z[inside]) == 0:
        raise _NotFitted("too few infections below N for an initial guess")
    logit = np.log(y[inside] / (nodes - y[inside]))
    c0, s0 = _solve(np.column_stack([np.ones(np.count_nonzero(inside)), z[inside]]), logit)
    if s0 == 0:
        raise _NotFitted("no growth for an initial guess")

    def model(theta):
        with np.errstate(over="ignore"):
            return theta[0] / (1 + np.exp(-theta[1] * (z - theta[2])))

    def jacobian(theta):
        with np.errstate(over="ignore"):
            share = 1 / (1 + np.exp(-theta[1] * (z - theta[2])))
        slope = theta[0] * share * (1 - share)
        return np.column_stack([share, slope * (z - theta[2]), -slope * theta[1]])

    big_n, s, z0 = _gauss_newton(model, jacobian, [float(nodes), s0, -c0 / s0], y)
    if not big_n > 0:
        raise _NotFitted("parameters out of range")

    def curve(t):
        return big_n / (1 + np.exp(-s * ((t - mean) / std - z0)))
    return {"N": big_n, "r": s / std, "tau0": mean + std * z0}, curve


_FITTERS = {"linear": _fit_linear, "quadratic": _fit_quadratic,
            "exponential": _fit_exponential, "logistic": _fit_logistic}


def _goodness(values, predictions, parameters):
    """``(R², adjusted R²)`` on raw counts; ``(None, None)`` when every count is equal."""
    n = len(values)
    ss_tot = np.sum((values - values.mean()) ** 2)
    if ss_tot == 0:
        return None, None
    r2 = 1 - np.sum((values - predictions) ** 2) / ss_tot
    adj = 1 - (1 - r2) * (n - 1) / (n - parameters - 1)
    return _finite(r2), _finite(adj)


def _fit(model, taus, counts, nodes):
    p = len(PARAMETERS[model])
    if len(taus) < p + 2:
        return _not_fitted(model, f"needs ≥ {p + 2} infections", nodes)
    mean, std = taus.mean(), taus.std()
    if not std > 0 or not np.isfinite(std):
        return _not_fitted(model, "all infections at the same time", nodes)
    try:
        parameters, curve = _FITTERS[model]((taus - mean) / std, counts, mean, std, nodes)
    except _NotFitted as error:
        return _not_fitted(model, str(error), nodes)
    parameters = {name: _finite(value) for name, value in parameters.items()}
    with np.errstate(over="ignore", invalid="ignore"):
        predictions = curve(taus)
    if any(value is None for value in parameters.values()) or not np.all(np.isfinite(predictions)):
        return _not_fitted(model, "parameters out of range", nodes)
    r2, adj = _goodness(counts, predictions, p)
    return Fit(model, FITTED, parameters=parameters, r2=r2, adj_r2=adj, nodes=nodes, _curve=curve)


def fit_growth_models(taus, counts, nodes):
    """``{model: Fit}`` for every model in ``MODELS``, in that order.

    ``taus`` are seconds since the earliest seeded infection, ``counts`` the
    cumulative infection count at each, and ``nodes`` the experiment's node count, which only seeds the logistic's
    initial guess (its N is fitted).
    """
    taus = np.asarray(taus, dtype=float)
    counts = np.asarray(counts, dtype=float)
    return {model: _fit(model, taus, counts, nodes) for model in MODELS}


def best_model(fits):
    """The fitted model with the highest adjusted R² (ties: fewer parameters), or ``None``."""
    ranked = [fit for fit in fits.values() if fit.fitted and fit.adj_r2 is not None]
    if not ranked:
        return None
    top = max(fit.adj_r2 for fit in ranked)
    tied = [fit for fit in ranked if fit.adj_r2 >= top - TIE_TOLERANCE]
    return min(tied, key=lambda fit: (len(PARAMETERS[fit.model]), MODELS.index(fit.model))).model


def no_fit_reason(fits):
    """Why no model was fitted: the linear model's reason, or ``None`` when one was.

    The linear model needs the fewest infections and, with distinct times, cannot
    be singular, so when it is not fitted its reason holds for every model.
    """
    if any(fit.fitted for fit in fits.values()):
        return None
    return fits["linear"].reason


def metrics(fits):
    """The raw numbers for ``summary.json``; ``None`` (JSON ``null``) wherever undefined."""
    return {
        model: {
            "status": fit.status,
            "reason": fit.reason,
            "parameters": {name: _finite(value) for name, value in fit.parameters.items()},
            "r2": _finite(fit.r2),
            "adj_r2": _finite(fit.adj_r2),
        }
        for model, fit in fits.items()
    }
