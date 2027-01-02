"""Correlations between metrics, outlier days and weekend patterns."""

import statistics
from datetime import date, datetime, timedelta
from typing import Callable, Literal, Optional

from fastapi import HTTPException, Query
from pydantic import BaseModel

import stats

from . import data
from .comparisons import FOOD_LOG_BEHAVIORS, behavior_days, food_log_behaviors
from .data import MEASUREMENT_BY_METRIC, MetricName, complete_days
from .trends import compare_metric_days
from .web import app


class HealthCorrelationResponse(BaseModel):
    metric_a: str
    metric_b: str
    days: int
    matched_point_count: int
    correlation_coefficient: float
    strength: Literal["none", "weak", "moderate", "strong", "very strong"]
    # "none" = no more than a weak relationship; "inconclusive" = can't tell.
    direction: Literal["positive", "negative", "none", "inconclusive"]
    # 95% confidence interval of correlation_coefficient.
    ci95_low: Optional[float] = None
    ci95_high: Optional[float] = None
    is_conclusive: bool = False  # the same-day interval excludes zero
    is_sparse: bool
    data_quality_note: Optional[str] = None
    best_lag_days: Optional[int] = None
    best_lag_correlation_coefficient: Optional[float] = None
    best_lag_matched_point_count: Optional[int] = None
    # Whether the best lag is stronger than luck explains, given how many
    # lags were tried. If false, don't report the lag as a finding.
    best_lag_is_conclusive: Optional[bool] = None
    lags_tested: Optional[int] = None


# Absolute-value bands for describing a Pearson correlation coefficient in
# plain terms - standard rough convention (not a rigid statistical
# standard, but a widely-used rule of thumb), so the LLM doesn't have to
# interpret a raw -0.42 itself.
def classify_correlation_strength(r: float) -> Literal["none", "weak", "moderate", "strong", "very strong"]:
    abs_r = abs(r)
    if abs_r < 0.1:
        return "none"
    if abs_r < 0.3:
        return "weak"
    if abs_r < 0.5:
        return "moderate"
    if abs_r < 0.7:
        return "strong"
    return "very strong"


CORRELATION_MIN_PAIRS = 4  # a confidence interval needs more than 3
# An interval entirely inside +/- this (the "weak" band) rules out anything
# stronger, which is as close to "no relationship" as data can get.
CORRELATION_NEGLIGIBLE_R = 0.3


@app.get("/health-correlation", response_model=HealthCorrelationResponse)
def get_health_correlation(
    metric_a: MetricName = Query(..., description="First metric field name"),
    metric_b: MetricName = Query(..., description="Second metric field name"),
    days: int = Query(30, gt=0, le=730, description="How many days back to query"),
    max_lag_days: int = Query(
        0,
        ge=0,
        le=14,
        description=(
            "If > 0, also test lagged correlations from -max_lag_days to +max_lag_days "
            "(metric_a's value on day D vs metric_b's value on day D+lag) and report "
            "whichever lag maximizes |r|, alongside the same-day (lag=0) result. "
            "Positive best_lag_days means metric_a leads metric_b by that many days."
        ),
    ),
):
    """Window: last `days` (default 30). Baseline: none (pairs dates). n:
    `matched_point_count` (and `best_lag_matched_point_count` for the lag).

    Compute the Pearson correlation between two metrics over the same
    date range, aligned by matching dates (a metric with no reading on a
    given day is simply excluded from that day's pair, not filled with a
    guess). Offloads correlation math onto deterministic code instead of
    asking an LLM to eyeball two lists of numbers and guess whether they
    move together. direction is "inconclusive" when the 95% confidence
    interval (ci95_low..high) includes zero and stronger than weak
    relationships can't be ruled out: then report no relationship either
    way, whatever the coefficient. The interval allows for each metric
    drifting slowly, which makes unrelated series look correlated.

    Same-day correlation (lag=0) can understate a real relationship where
    one metric predicts the OTHER on a later day rather than moving with it
    same-day (e.g. poor sleep/low HRV predicting elevated stress the next
    day, not the same day) - max_lag_days optionally searches for this. The
    best of many lags looks strong by luck alone, so best_lag_is_conclusive
    says whether it survives correction for `lags_tested`."""
    if metric_a == metric_b:
        raise HTTPException(status_code=422, detail="metric_a and metric_b must be different metrics.")

    measurement_a = MEASUREMENT_BY_METRIC[metric_a]
    measurement_b = MEASUREMENT_BY_METRIC[metric_b]
    points_a = complete_days(metric_a, data.query_daily(metric_a, measurement_a, days))
    points_b = complete_days(metric_b, data.query_daily(metric_b, measurement_b, days))

    if not points_a:
        raise HTTPException(status_code=404, detail=f"No data found for {metric_a} in the last {days} days.")
    if not points_b:
        raise HTTPException(status_code=404, detail=f"No data found for {metric_b} in the last {days} days.")

    values_by_date_a = {p.date: p.value for p in points_a}
    values_by_date_b = {p.date: p.value for p in points_b}
    shared_dates = sorted(set(values_by_date_a) & set(values_by_date_b))

    if len(shared_dates) < CORRELATION_MIN_PAIRS:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Only {len(shared_dates)} overlapping date(s) between {metric_a} and {metric_b} "
                f"in the last {days} days - not enough shared data to compute a meaningful correlation."
            ),
        )

    # Two slowly drifting series look correlated by accident, so how alike
    # each one's consecutive days are widens the interval.
    phi_product = stats.lag1_autocorrelation([values_by_date_a]) * stats.lag1_autocorrelation([values_by_date_b])
    same_day = stats.correlate_days(values_by_date_a, values_by_date_b, 0, phi_product)

    # No correlation is computable against a constant series, which is a
    # real, reportable answer, not an error to surface as a 500.
    if same_day is None:
        return HealthCorrelationResponse(
            metric_a=metric_a,
            metric_b=metric_b,
            days=days,
            matched_point_count=len(shared_dates),
            correlation_coefficient=0.0,
            strength="none",
            direction="none",
            is_sparse=len(shared_dates) < 5,
            data_quality_note=f"{metric_a} or {metric_b} had no variance (a constant value) in this period - correlation is undefined.",
        )

    r = round(same_day.r, 3)
    strength = classify_correlation_strength(r)
    is_conclusive = same_day.p_value < stats.ALPHA
    direction: Literal["positive", "negative", "none", "inconclusive"]
    if max(abs(bound) for bound in same_day.ci95) < CORRELATION_NEGLIGIBLE_R and strength == "none":
        direction = "none"
    elif is_conclusive:
        direction = "positive" if r > 0 else "negative"
    else:
        direction = "inconclusive"
    is_sparse = len(shared_dates) < 5
    quality_note = (
        f"Only {len(shared_dates)} overlapping data points - correlation may not be reliable." if is_sparse else None
    )

    best_lag_days: Optional[int] = None
    best_lag_r: Optional[float] = None
    best_lag_n: Optional[int] = None

    best_lag_is_conclusive: Optional[bool] = None
    lags_tested: Optional[int] = None

    if max_lag_days > 0:
        by_lag = {
            lag: stats.correlate_days(values_by_date_a, values_by_date_b, lag, phi_product)
            for lag in sorted(range(-max_lag_days, max_lag_days + 1), key=abs)
        }
        tested = {lag: result for lag, result in by_lag.items() if result is not None}
        # On a tie, the lag closest to the same day.
        best_lag_days = max(tested, key=lambda lag: abs(tested[lag].r))
        best = tested[best_lag_days]
        best_lag_r, best_lag_n = round(best.r, 3), best.n
        lags_tested = len(tested)
        # Bonferroni, over every lag: the best one can have fewer pairs than
        # another, so the smallest p-value isn't necessarily its own.
        best_lag_is_conclusive = best.p_value * lags_tested < stats.ALPHA

    return HealthCorrelationResponse(
        metric_a=metric_a,
        metric_b=metric_b,
        days=days,
        matched_point_count=len(shared_dates),
        correlation_coefficient=r,
        strength=strength,
        direction=direction,
        ci95_low=round(same_day.ci95[0], 3),
        ci95_high=round(same_day.ci95[1], 3),
        is_conclusive=is_conclusive,
        is_sparse=is_sparse,
        data_quality_note=quality_note,
        best_lag_days=best_lag_days,
        best_lag_correlation_coefficient=best_lag_r,
        best_lag_matched_point_count=best_lag_n,
        best_lag_is_conclusive=best_lag_is_conclusive,
        lags_tested=lags_tested,
    )


class OutlierPoint(BaseModel):
    date: str
    value: float
    modified_z_score: float


class HealthOutliersResponse(BaseModel):
    metric: str
    days: int
    point_count: int
    median: float
    mad: float
    outliers: list[OutlierPoint]
    is_sparse: bool
    data_quality_note: Optional[str] = None


MODIFIED_Z_SCORE_THRESHOLD = 3.5  # Iglewicz & Hoaglin's recommended cutoff


def compute_modified_z_scores(values: list[float]) -> tuple[float, float, list[float]]:
    """Modified z-score (Iglewicz & Hoaglin): 0.6745 * (x - median) / MAD,
    where MAD is the median absolute deviation from the median. Robust to
    the same outliers it's trying to detect, unlike a mean/SD-based z-score
    where a single wild point inflates the SD used to judge it - see
    feedback-js-float-equality-variance-check for the same underlying lesson
    (a naive stat can be corrupted by the exact data it's meant to catch)."""
    median = statistics.median(values)
    abs_deviations = [abs(v - median) for v in values]
    mad = statistics.median(abs_deviations)
    if mad == 0:
        # Every value equals the median (or all but a minority do) - can't
        # form a ratio. Report zero scores rather than dividing by zero;
        # a constant series has no meaningful notion of "how many MADs away."
        return median, 0.0, [0.0] * len(values)
    z_scores = [0.6745 * (v - median) / mad for v in values]
    return median, mad, z_scores


@app.get("/health-outliers", response_model=HealthOutliersResponse)
def get_health_outliers(
    metric: MetricName = Query(..., description="Metric field name to query"),
    days: int = Query(30, gt=0, le=730, description="How many days back to query"),
):
    """Window: last `days` (default 30). Baseline: the same window's median
    and MAD; |modified z| > 3.5 is an outlier. n: `point_count`.

    Flag individual data points that are unusual relative to the rest of
    the period, using the modified z-score (median + MAD based), not a
    mean/SD-based z-score. MAD-based detection is robust to the outliers
    themselves - a single extreme reading barely moves a median, but can
    meaningfully inflate a standard deviation, which would make a mean/SD
    z-score under-flag the very point it should catch."""
    measurement = MEASUREMENT_BY_METRIC[metric]
    points = complete_days(metric, data.query_daily(metric, measurement, days))

    if not points:
        raise HTTPException(status_code=404, detail=f"No data found for {metric} in the last {days} days.")
    if len(points) < 4:
        raise HTTPException(
            status_code=422,
            detail=f"Only {len(points)} data point(s) for {metric} in the last {days} days - need at least 4 to compute meaningful outlier scores.",
        )

    values = [p.value for p in points]
    median, mad, z_scores = compute_modified_z_scores(values)

    outliers = [
        OutlierPoint(date=p.date, value=p.value, modified_z_score=round(z, 3))
        for p, z in zip(points, z_scores)
        if abs(z) > MODIFIED_Z_SCORE_THRESHOLD
    ]
    outliers.sort(key=lambda o: abs(o.modified_z_score), reverse=True)

    is_sparse = len(points) < 7
    quality_note = (
        f"Only {len(points)} data points - outlier detection is less reliable with so few points." if is_sparse else None
    )
    if mad == 0:
        quality_note = ((quality_note + " ") if quality_note else "") + f"{metric} had no variance (a constant value) in this period - outlier detection is undefined."

    return HealthOutliersResponse(
        metric=metric,
        days=days,
        point_count=len(points),
        median=round(median, 2),
        mad=round(mad, 4),
        outliers=outliers,
        is_sparse=is_sparse,
        data_quality_note=quality_note,
    )


# Minimum distinct weekend/weekday occurrences required before a
# weekday-vs-weekend comparison is considered meaningful, not just noise
# from a handful of days. A "weekend effect" in RHR/HRV is a real published
# finding in large wearable cohorts - but with only 1-2 weekends of data, a difference is as likely to
# be sampling noise as a real pattern. Chosen as a real minimum rather than
# the bare "can compute at all" floor used elsewhere (e.g. outliers' 4-point
# floor), since day-of-week comparisons are more sensitive to small-N noise
# than a plain trend/outlier check on the full series.
WEEKEND_PATTERN_MIN_OCCURRENCES = 4


class WeekendPatternResponse(BaseModel):
    metric: str
    days: int
    weekday_mean: float
    weekend_mean: float
    weekday_point_count: int
    weekend_point_count: int
    percent_difference: float
    direction: Literal["higher_on_weekends", "higher_on_weekdays", "no_meaningful_difference", "inconclusive"]
    smallest_worthwhile_change: Optional[float] = None
    # 95% confidence interval of the difference, in the metric's units.
    difference_ci95_low: Optional[float] = None
    difference_ci95_high: Optional[float] = None


@app.get("/health-weekend-pattern", response_model=WeekendPatternResponse)
def get_health_weekend_pattern(
    metric: MetricName = Query(..., description="Metric field name to query"),
    days: int = Query(60, gt=0, le=730, description="How many days back to query"),
):
    """Window: last `days` (default 60). Baseline: the weekday mean. n:
    `weekday_point_count` / `weekend_point_count`.

    Compares a metric's weekday mean against its weekend mean (Saturday/
    Sunday) over the window, classifying whether there's a real
    weekend-vs-weekday difference. Published wearable-cohort research shows
    a genuine, individually-detectable "weekend effect" in resting HR/HRV
    (systematically different weekday vs weekend patterns, not attributable
    to chance) - this tests for the same pattern in whichever metric is
    requested. Same test as /health-trend: a difference counts only when it
    reaches 0.5 * SD of the weekday values and its 95% confidence interval
    (difference_ci95_low..high, weekend minus weekday) excludes zero;
    "inconclusive" means the days can't settle it. Requires at least
    WEEKEND_PATTERN_MIN_OCCURRENCES distinct weekend AND weekday points -
    below that, a difference is as likely to be small-sample noise as a
    real pattern, so this 422s rather than reporting an unreliable split."""
    measurement = MEASUREMENT_BY_METRIC[metric]
    points = complete_days(metric, data.query_daily(metric, measurement, days))

    if not points:
        raise HTTPException(status_code=404, detail=f"No data found for {metric} in the last {days} days.")

    weekday_values: dict[str, float] = {}
    weekend_values: dict[str, float] = {}
    for p in points:
        # datetime.weekday(): Monday=0 ... Sunday=6. Saturday=5, Sunday=6.
        if datetime.strptime(p.date, "%Y-%m-%d").weekday() >= 5:
            weekend_values[p.date] = p.value
        else:
            weekday_values[p.date] = p.value

    if len(weekday_values) < WEEKEND_PATTERN_MIN_OCCURRENCES or len(weekend_values) < WEEKEND_PATTERN_MIN_OCCURRENCES:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Only {len(weekday_values)} weekday and {len(weekend_values)} weekend point(s) for {metric} "
                f"in the last {days} days - need at least {WEEKEND_PATTERN_MIN_OCCURRENCES} of each to compare "
                "reliably."
            ),
        )

    comparison = compare_metric_days(metric, weekend_values, weekday_values)
    direction: Literal["higher_on_weekends", "higher_on_weekdays", "no_meaningful_difference", "inconclusive"] = {
        "higher": "higher_on_weekends", "lower": "higher_on_weekdays", "same": "no_meaningful_difference"
    }.get(comparison.result.verdict(), "inconclusive")  # type: ignore[assignment]

    return WeekendPatternResponse(
        metric=metric,
        days=days,
        weekday_mean=round(statistics.fmean(weekday_values.values()), 2),
        weekend_mean=round(statistics.fmean(weekend_values.values()), 2),
        weekday_point_count=len(weekday_values),
        weekend_point_count=len(weekend_values),
        percent_difference=comparison.percent_difference,
        direction=direction,
        smallest_worthwhile_change=comparison.smallest_worthwhile_change,
        difference_ci95_low=comparison.ci95_low,
        difference_ci95_high=comparison.ci95_high,
    )


# Several patterns in one request, each judged knowing how many were tried.
# Asked one at a time, a dozen questions would turn up something by luck about
# every other time. Fewer days than this on either side isn't compared.
PATTERN_MIN_DAYS = 7
PATTERN_MIN_PAIRS = 14


class PatternGroup(BaseModel):
    name: str
    mean: Optional[float] = None
    values: list[float]


class DayPattern(BaseModel):
    # What the days are split by, and the metric compared.
    by: Literal["active_day", "alcohol", "caffeine", "weekday", "sleepTimeSeconds", "sleepScore"]
    metric: str
    # "groups": the day after a "yes" day against the day after a "no" day.
    # "pairs": both measured on the same day. "weekdays": weekends against weekdays.
    kind: Literal["groups", "pairs", "weekdays"]
    # higher/lower: after a "yes" day, when `by` is higher, or on weekends.
    verdict: Literal["higher", "lower", "same", "inconclusive", "not_enough_days"]
    day_count: int
    difference: Optional[float] = None  # of the means: groups and weekdays
    correlation_coefficient: Optional[float] = None  # pairs
    # What to draw. Pairs are split at the median of `by`, lower half first.
    groups: list[PatternGroup]


class DayPatternsResponse(BaseModel):
    days: int
    compared: int
    patterns: list[DayPattern]


@app.get("/health-day-patterns", response_model=DayPatternsResponse)
def get_health_day_patterns(days: int = Query(90, gt=0, le=730, description="How many days back to query")):
    """Window: last `days` (default 90). Baseline: the other group of days. n:
    `day_count` per pattern.

    What goes with what in your own days, all in one answer: resting heart
    rate, HRV and sleep after active days, and after alcohol or caffeine when
    those are logged; HRV against time asleep; steps against the night before;
    and steps and sleep on weekdays against weekends. Uses the tests of
    /health-active-rest-comparison, /health-lifestyle-effects,
    /health-correlation and /health-weekend-pattern, but corrects every
    p-value for how many were compared (Benjamini and Hochberg 1995), so a
    pattern can be clear there and "inconclusive" here. Only "higher" and
    "lower" are findings. They are patterns, not proof that one thing causes
    the other."""
    def read(metric: str) -> dict[str, float]:
        return {p.date: p.value for p in complete_days(metric, data.query_daily(metric, MEASUREMENT_BY_METRIC[metric], days))}

    def first(*metrics: str) -> tuple[str, dict[str, float]]:
        """The first of these that the device gives."""
        for metric in metrics:
            if got := read(metric):
                return metric, got
        return metrics[0], {}

    steps = read("totalSteps")
    asleep = read("sleepTimeSeconds")
    hrv_name, hrv = first("avgOvernightHrv", "avgOvernightHrvSdnn")
    sleep_name, sleep = first("sleepScore", "sleepTimeSeconds")
    outcomes = [("restingHeartRate", read("restingHeartRate")), (hrv_name, hrv), (sleep_name, sleep)]

    found: list[DayPattern] = []
    # Each pattern that was compared, its p-value, and its verdict given an adjusted one.
    judged: list[tuple[DayPattern, float, Callable[[float], str]]] = []

    def group(name: str, values: dict[str, float]) -> PatternGroup:
        return PatternGroup(name=name, values=[v for _, v in sorted(values.items())],
                            mean=round(statistics.fmean(values.values()), 2) if values else None)

    def compare(by: str, kind: str, metric: str, yes: dict[str, float], no: dict[str, float],
                other_days: dict[str, float], groups: list[PatternGroup]) -> None:
        pattern = DayPattern(by=by, metric=metric, kind=kind, verdict="not_enough_days",  # type: ignore[arg-type]
                             day_count=len(yes) + len(no), groups=groups)
        found.append(pattern)
        if min(len(yes), len(no)) < PATTERN_MIN_DAYS:
            return
        result = compare_metric_days(metric, yes, no, other_days).result
        pattern.difference = round(statistics.fmean(yes.values()) - statistics.fmean(no.values()), 2)
        judged.append((pattern, result.p_value, result.verdict))

    def after(by: str, yes_days: set[str], no_days: set[str]) -> None:
        for metric, values in outcomes:
            yes, no = ({d: values[d] for d in (_next_day(x) for x in xs) if d in values} for xs in (yes_days, no_days))
            compare(by, "groups", metric, yes, no, {d: v for d, v in values.items() if d not in yes and d not in no},
                    [group("yes", yes), group("no", no)])

    def pair(by: str, metric: str, a: dict[str, float], b: dict[str, float]) -> None:
        shared = sorted(a.keys() & b.keys())
        middle = statistics.median([a[d] for d in shared]) if shared else 0.0
        pattern = DayPattern(by=by, metric=metric, kind="pairs", verdict="not_enough_days", day_count=len(shared),  # type: ignore[arg-type]
                             groups=[group("lower", {d: b[d] for d in shared if a[d] <= middle}),
                                     group("higher", {d: b[d] for d in shared if a[d] > middle})])
        found.append(pattern)
        if len(shared) < PATTERN_MIN_PAIRS:
            return
        got = stats.correlate_days(a, b, 0, stats.lag1_autocorrelation([a]) * stats.lag1_autocorrelation([b]))
        if got is None:  # a constant series
            pattern.verdict = "inconclusive"
            return
        pattern.correlation_coefficient = round(got.r, 3)

        def verdict(p_value: float) -> str:
            if p_value < stats.ALPHA and classify_correlation_strength(got.r) != "none":
                return "higher" if got.r > 0 else "lower"
            return "same" if max(abs(x) for x in got.ci95) < CORRELATION_NEGLIGIBLE_R else "inconclusive"

        judged.append((pattern, got.p_value, verdict))

    _, moved = first("activeKilocalories", "totalSteps")
    middle = statistics.median(moved.values()) if moved else 0.0
    after("active_day", {d for d, v in moved.items() if v > middle}, {d for d, v in moved.items() if v <= middle})
    eaten = food_log_behaviors(days)
    for name, *_ in FOOD_LOG_BEHAVIORS:
        status, _ = behavior_days(name, days, eaten[name])
        after(name.lower(), {d for d, v in status.items() if v >= 0.5}, {d for d, v in status.items() if v < 0.5})
    pair("sleepTimeSeconds", hrv_name, asleep, hrv)
    pair(sleep_name, "totalSteps", sleep, steps)
    for metric, values in (("totalSteps", steps), (sleep_name, sleep)):
        on = [{d: v for d, v in values.items() if date.fromisoformat(d).weekday() == k} for k in range(7)]
        compare("weekday", "weekdays", metric, on[5] | on[6], on[0] | on[1] | on[2] | on[3] | on[4], {},
                [group(name, x) for name, x in zip(("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"), on)])

    if not any(p.day_count for p in found):
        raise HTTPException(status_code=404, detail=f"No data found in the last {days} days.")
    for (pattern, _, verdict), p_value in zip(judged, stats.adjust_p_values([p for _, p, _ in judged])):
        pattern.verdict = verdict(p_value)  # type: ignore[assignment]
    return DayPatternsResponse(days=days, compared=len(judged), patterns=found)


def _next_day(day: str) -> str:
    return (date.fromisoformat(day) + timedelta(days=1)).isoformat()
