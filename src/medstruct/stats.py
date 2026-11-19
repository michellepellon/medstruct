# How sure a count lets a reader be: the exact one-sided upper confidence bound on a
# rate of errors, in pure Python.
import math


def upper_bound(errors: int, trials: int, confidence: float = 0.95) -> float:
    """The highest error rate that `errors` in `trials` leaves plausible, at `confidence`.

    It is the exact one-sided upper bound of Clopper and Pearson: the rate p at which the
    chance of seeing `errors` or fewer is 1 - `confidence`. With 95% confidence, the true rate
    is at most this. With no trials, or when every trial is an error, the bound is 1.

    C. J. Clopper and E. S. Pearson, "The use of confidence or fiducial limits illustrated in
    the case of the binomial", Biometrika 26(4), 1934.

    Raises:
        ValueError: `errors` is not between 0 and `trials`, or `confidence` is not strictly
            between 0 and 1.
    """
    if not 0 <= errors <= trials:
        raise ValueError("errors must be between 0 and trials")
    if not 0 < confidence < 1:
        raise ValueError("confidence must be between 0 and 1")
    if errors == trials:
        return 1.0
    # The chance of `errors` or fewer falls as p rises, so halve the interval that holds p
    # until it stops shrinking.
    low, high = 0.0, 1.0
    while True:
        middle = (low + high) / 2
        if middle in (low, high):
            return high
        if _at_most(errors, trials, middle) > 1 - confidence:
            low = middle
        else:
            high = middle


def _at_most(errors: int, trials: int, rate: float) -> float:
    """The chance of `errors` or fewer in `trials`, each an error with chance `rate`."""
    # Each term in logarithms, so a large number of trials does not overflow.
    log_rate, log_rest = math.log(rate), math.log1p(-rate)
    whole = math.lgamma(trials + 1)
    return math.fsum(
        math.exp(
            whole
            - math.lgamma(k + 1)
            - math.lgamma(trials - k + 1)
            + k * log_rate
            + (trials - k) * log_rest
        )
        for k in range(errors + 1)
    )
