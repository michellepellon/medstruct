# Tests for the exact upper confidence bound on an error rate, checked against values
# from an independent implementation.
import pytest

from medstruct.stats import upper_bound

# Reference values from SciPy 1.18.1, run outside the project with
# `uv run --no-project --with scipy python`: the one-sided upper bound is
# `scipy.stats.beta.ppf(confidence, errors + 1, trials - errors)`, and each value was checked
# against `binomtest(errors, trials).proportion_ci(confidence_level=2 * confidence - 1,
# method="exact").high`, which agreed to within 2e-16.
REFERENCES = [
    (0, 1, 0.95, 0.95),
    (0, 10, 0.95, 0.2588655508930522),
    (1, 10, 0.95, 0.39416330243650466),
    (0, 100, 0.95, 0.029513049607039925),
    (2, 50, 0.95, 0.12061415542204412),
    (5, 100, 0.95, 0.1022533776432745),
    (3, 1000, 0.95, 0.007735244718479458),
    (17, 400, 0.95, 0.06306890007654116),
    (1, 20, 0.99, 0.2887903679930198),
    (0, 30, 0.90, 0.07388127187120652),
    (9, 10, 0.95, 0.9948838031081763),
    (50, 10000, 0.95, 0.006324499770793829),
    (500, 1000, 0.95, 0.5264822687643087),
]


@pytest.mark.parametrize(("errors", "trials", "confidence", "expected"), REFERENCES)
def test_the_bound_matches_an_independent_implementation(errors, trials, confidence, expected):
    assert upper_bound(errors, trials, confidence) == pytest.approx(expected, rel=1e-9, abs=1e-12)


def test_the_confidence_is_95_percent_by_default():
    assert upper_bound(1, 10) == upper_bound(1, 10, 0.95)


def test_with_no_errors_the_bound_has_its_closed_form():
    for trials in (1, 7, 250):
        assert upper_bound(0, trials) == pytest.approx(1 - 0.05 ** (1 / trials), rel=1e-9)


def test_with_no_trials_the_bound_is_1():
    assert upper_bound(0, 0) == 1.0


def test_when_every_trial_is_an_error_the_bound_is_1():
    assert upper_bound(4, 4) == 1.0


@pytest.mark.parametrize(
    ("errors", "trials", "confidence"),
    [(-1, 10, 0.95), (11, 10, 0.95), (1, -1, 0.95), (1, 10, 0.0), (1, 10, 1.0)],
)
def test_counts_or_a_confidence_out_of_range_are_refused(errors, trials, confidence):
    with pytest.raises(ValueError):
        upper_bound(errors, trials, confidence)
