"""Growth models fitted to first infections (``analysis.growth``), NumPy only.

Synthetic observations come from known generating parameters, so every
expected value below is that parameter, not something recomputed by the fit.
"""
import json
import math

import pytest

np = pytest.importorskip("numpy", reason="the growth models need NumPy (installed with matplotlib)")

from analysis import growth  # noqa: E402

MODELS = ("linear", "quadratic", "exponential", "logistic")


def _times_for(inverse, counts):
    """The τ at which each count k is reached, from a generating model's inverse."""
    return [inverse(k) for k in counts]


def test_linear_data_recovers_its_slope_and_intercept_and_ranks_linear_best():
    # I = 0.5τ + 1, so I = k at τ = 2(k − 1).
    counts = list(range(1, 11))
    taus = [2.0 * (k - 1) for k in counts]

    fits = growth.fit_growth_models(taus, counts, nodes=20)

    linear = fits["linear"]
    assert linear.status == "fitted"
    assert linear.parameters["a"] == pytest.approx(0.5)
    assert linear.parameters["b"] == pytest.approx(1.0)
    assert linear.r2 == pytest.approx(1.0)
    assert linear.adj_r2 == pytest.approx(1.0)
    # The quadratic fits it perfectly too (a = 0) but has one more parameter.
    assert growth.best_model(fits) == "linear"


def test_quadratic_data_recovers_its_coefficients():
    # I = 0.25τ² + 0.5τ + 1 on τ = 0..8: not integers, but fitting only needs (τ, I) pairs.
    taus = [float(t) for t in range(9)]
    counts = [0.25 * t * t + 0.5 * t + 1 for t in taus]

    fits = growth.fit_growth_models(taus, counts, nodes=100)

    quadratic = fits["quadratic"]
    assert quadratic.status == "fitted"
    assert quadratic.parameters == pytest.approx({"a": 0.25, "b": 0.5, "c": 1.0})
    assert growth.best_model(fits) == "quadratic"


def test_exponential_data_recovers_its_scale_and_rate():
    # I = 2·exp(0.3τ): I = k at τ = ln(k/2)/0.3.
    counts = list(range(2, 30))
    taus = _times_for(lambda k: math.log(k / 2) / 0.3, counts)

    fits = growth.fit_growth_models(taus, counts, nodes=1000)

    exponential = fits["exponential"]
    assert exponential.status == "fitted"
    assert exponential.parameters["a"] == pytest.approx(2.0, rel=1e-6)
    assert exponential.parameters["r"] == pytest.approx(0.3, rel=1e-6)
    assert growth.best_model(fits) == "exponential"


def test_logistic_data_recovers_its_capacity_rate_and_inflection():
    # I = 40 / (1 + exp(−0.8(τ − 6))): I = k at τ = 6 − ln(40/k − 1)/0.8.
    nodes = 40
    counts = list(range(1, nodes))
    taus = _times_for(lambda k: 6 - math.log(nodes / k - 1) / 0.8, counts)

    fits = growth.fit_growth_models(taus, counts, nodes=nodes)

    logistic = fits["logistic"]
    assert logistic.status == "fitted"
    assert logistic.parameters["N"] == pytest.approx(40.0, rel=1e-6)
    assert logistic.parameters["r"] == pytest.approx(0.8, rel=1e-6)
    assert logistic.parameters["tau0"] == pytest.approx(6.0, rel=1e-6)
    assert set(logistic.parameters) == {"N", "r", "tau0"}
    assert growth.best_model(fits) == "logistic"


def test_logistic_capacity_is_free_and_may_differ_from_the_node_count():
    # The curve levels off at N = 30 although the experiment has 40 nodes.
    capacity = 30.0
    counts = list(range(1, 30))
    taus = _times_for(lambda k: 5 - math.log(capacity / k - 1) / 0.6, counts)

    logistic = growth.fit_growth_models(taus, counts, nodes=40)["logistic"]

    assert logistic.status == "fitted"
    assert logistic.parameters["N"] == pytest.approx(30.0, rel=1e-5)
    assert logistic.parameters["r"] == pytest.approx(0.6, rel=1e-5)
    assert logistic.parameters["tau0"] == pytest.approx(5.0, rel=1e-5)
    assert "30" in logistic.equation()


def test_the_logistic_needs_five_points_for_its_three_parameters():
    fits = growth.fit_growth_models([0.0, 1.0, 2.0, 3.0], [1, 2, 3, 4], nodes=10)

    assert fits["logistic"].status == "not fitted"
    assert fits["logistic"].reason == "needs ≥ 5 infections"


def test_a_large_time_offset_still_recovers_the_parameters_in_original_time():
    # Normalised time keeps a poorly scaled τ (here offset by 1e6 s) well conditioned.
    counts = list(range(1, 11))
    taus = [1e6 + 2.0 * (k - 1) for k in counts]

    linear = growth.fit_growth_models(taus, counts, nodes=20)["linear"]

    assert linear.parameters["a"] == pytest.approx(0.5, rel=1e-9)
    assert linear.parameters["b"] == pytest.approx(1.0 - 0.5 * 1e6, rel=1e-9)
    assert linear.predict([1e6, 1e6 + 18]) == pytest.approx([1.0, 10.0])


def test_predictions_are_in_infection_counts_over_original_time():
    nodes = 40
    counts = list(range(1, nodes))
    taus = _times_for(lambda k: 6 - math.log(nodes / k - 1) / 0.8, counts)
    fits = growth.fit_growth_models(taus, counts, nodes=nodes)

    assert fits["logistic"].predict([6.0]) == pytest.approx([20.0])
    assert fits["exponential"].predict([0.0])[0] == pytest.approx(fits["exponential"].parameters["a"])


# --- not fitted: reported, never raised ----------------------------------------

def test_empty_input_fits_nothing_and_ranks_nothing():
    fits = growth.fit_growth_models([], [], nodes=4)

    assert list(fits) == list(MODELS)
    for fit in fits.values():
        assert fit.status == "not fitted"
        assert fit.r2 is None and fit.adj_r2 is None and fit.parameters == {}
    assert fits["linear"].reason == "needs ≥ 4 infections"
    assert fits["quadratic"].reason == "needs ≥ 5 infections"
    assert growth.best_model(fits) is None


def test_too_few_points_skips_only_the_models_that_need_more():
    # n = 4: enough for p = 2 (n ≥ p + 2) but not for the quadratic's p = 3.
    fits = growth.fit_growth_models([0.0, 1.0, 2.0, 3.0], [1, 2, 3, 4], nodes=10)

    assert fits["quadratic"].status == "not fitted"
    assert fits["quadratic"].reason == "needs ≥ 5 infections"
    assert fits["linear"].status == "fitted"
    assert growth.best_model(fits) != "quadratic"


def test_all_simultaneous_infections_have_zero_time_variance():
    fits = growth.fit_growth_models([0.0] * 6, [1, 2, 3, 4, 5, 6], nodes=6)

    for fit in fits.values():
        assert fit.status == "not fitted"
        assert fit.reason == "all infections at the same time"
    assert growth.best_model(fits) is None


def test_a_logistic_without_points_below_n_has_no_initial_guess():
    # Every count reaches N, so logit(I/N) is undefined everywhere.
    fits = growth.fit_growth_models([0.0, 1.0, 2.0, 3.0, 4.0], [4, 4, 4, 4, 4], nodes=4)

    assert fits["logistic"].status == "not fitted"
    assert "initial guess" in fits["logistic"].reason


def test_a_constant_count_leaves_r2_undefined_and_unranked():
    # SS_tot = 0: every count equal.
    fits = growth.fit_growth_models([0.0, 1.0, 2.0, 3.0], [3, 3, 3, 3], nodes=10)

    assert fits["linear"].status == "fitted"
    assert fits["linear"].r2 is None and fits["linear"].adj_r2 is None
    assert growth.best_model(fits) is None


def test_ties_go_to_the_model_with_fewer_parameters():
    fits = growth.fit_growth_models([0.0, 1.0, 2.0, 3.0, 4.0], [1, 2, 3, 4, 5], nodes=50)

    assert fits["linear"].adj_r2 == pytest.approx(1.0)
    assert fits["quadratic"].adj_r2 == pytest.approx(1.0)
    assert growth.best_model(fits) == "linear"


@pytest.mark.parametrize("taus, counts, nodes", [
    ([], [], 0),
    ([0.0, 0.0, 0.0, 0.0, 0.0], [1, 2, 3, 4, 5], 5),
    ([0.0, 1.0, 2.0, 3.0], [3, 3, 3, 3], 10),
    ([0.0, 1.0, 2.0, 3.0, 50.0], [1, 2, 3, 4, 5], 5),
])
def test_metrics_are_strict_json_with_null_for_undefined_values(taus, counts, nodes):
    fits = growth.fit_growth_models(taus, counts, nodes=nodes)

    text = json.dumps(growth.metrics(fits), allow_nan=False)  # raises on NaN or Infinity

    for model in MODELS:
        entry = json.loads(text)[model]
        assert set(entry) >= {"status", "reason", "parameters", "r2", "adj_r2"}


def test_equations_carry_their_parameters():
    counts = list(range(1, 11))
    fits = growth.fit_growth_models([2.0 * (k - 1) for k in counts], counts, nodes=20)

    assert fits["linear"].equation() == "I = 0.5τ + 1"
    assert fits["linear"].equation(latex=True) == r"$I = 0.5\tau + 1$"
    assert fits["quadratic"].equation() is not None
    assert growth.fit_growth_models([], [], nodes=4)["linear"].equation() is None
