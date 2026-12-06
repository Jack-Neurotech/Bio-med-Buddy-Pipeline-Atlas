"""Shared personal-baseline service. Each metric is configured separately.

Rules from the specification (section 12):
- sample SD with explicit degrees of freedom (ddof=1);
- zero variance or too few sessions never divide; the baseline reads "building" or z is omitted;
- the test session is never part of its own reference (no leakage);
- % change only where the denominator is meaningful;
- every snapshot is versioned and records its inputs and exclusions.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import math
import statistics

METHOD_VERSION = 'atlas-baseline/2'
# Owner decision 2026-12-05: at least 2 earlier sessions (any number more is used), exactly 1 test per comparison.
# With n = 2 the sample SD has 1 degree of freedom, so the personal range is wide and imprecise; reports say so.
MIN_BASELINE_SESSIONS = 2


@dataclass(frozen=True)
class MetricConfig:
    metric_id: str
    label: str
    unit: str
    min_sessions: int = MIN_BASELINE_SESSIONS
    transform: str | None = None          # 'log' models ln(value); the reference is reported back in the original unit
    threshold_sd: float = 3.0             # flag when |z| >= threshold (configurable hypothesis, not a validated cut-off)
    pct_meaningful: bool = True           # False for metrics where % of the mean is not meaningful
    higher_is: str | None = None          # optional context only; flags stay purely directional


@dataclass
class Snapshot:
    metric_id: str
    version: str
    method: str
    n: int
    mean: float | None
    sd: float | None
    ddof: int
    transform: str | None
    reference_value: float | None         # in the metric's own unit (inverse-transformed if needed)
    reference_low: float | None
    reference_high: float | None
    values: list[float]
    input_ids: list[str]
    excluded: list[dict] = field(default_factory=list)
    state: str = 'established'            # or 'building'

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def _forward(x: float, transform: str | None) -> float:
    return math.log(x) if transform == 'log' else x


def _inverse(x: float, transform: str | None) -> float:
    return math.exp(x) if transform == 'log' else x


def fit(cfg: MetricConfig, history: list[tuple[str, float | None, str]], *, exclude_ids: set[str] = frozenset()) -> Snapshot:
    """history: (input_id, value, quality). Invalid, excluded and non-finite values are left out with a reason."""
    used, ids, excluded = [], [], []
    for input_id, value, quality in history:
        if input_id in exclude_ids:
            excluded.append({'input_id': input_id, 'reason': 'test session cannot be part of its own reference'})
        elif value is None or not math.isfinite(value):
            excluded.append({'input_id': input_id, 'reason': 'metric not available'})
        elif quality not in ('valid',):
            excluded.append({'input_id': input_id, 'reason': f'quality {quality}'})
        elif cfg.transform == 'log' and value <= 0:
            excluded.append({'input_id': input_id, 'reason': 'non-positive value cannot be log-transformed'})
        else:
            used.append(float(value))
            ids.append(input_id)
    digest = hashlib.sha256(json.dumps([cfg.metric_id, METHOD_VERSION, ids, used]).encode()).hexdigest()[:12]
    version = f'b-{digest}'
    if len(used) < cfg.min_sessions:
        return Snapshot(cfg.metric_id, version, METHOD_VERSION, len(used), None, None, 1, cfg.transform,
                        None, None, None, used, ids, excluded, state='building')
    xs = [_forward(v, cfg.transform) for v in used]
    mean = statistics.fmean(xs)
    sd = statistics.stdev(xs) if len(xs) >= 2 else 0.0
    k = cfg.threshold_sd
    low = _inverse(mean - k * sd, cfg.transform) if sd > 0 else None
    high = _inverse(mean + k * sd, cfg.transform) if sd > 0 else None
    return Snapshot(cfg.metric_id, version, METHOD_VERSION, len(used), mean, sd, 1, cfg.transform,
                    _inverse(mean, cfg.transform), low, high, used, ids, excluded)


def compare(cfg: MetricConfig, value: float | None, quality: str, snap: Snapshot) -> dict:
    """Deterministic comparison of one test value against a snapshot. Never invents a deviation."""
    row = {'metric_id': cfg.metric_id, 'label': cfg.label, 'unit': cfg.unit, 'value': value, 'quality': quality,
           'baseline_state': snap.state, 'baseline_version': snap.version, 'baseline_n': snap.n,
           'baseline': snap.reference_value, 'baseline_low': snap.reference_low, 'baseline_high': snap.reference_high,
           'delta': None, 'delta_pct': None, 'z': None, 'flag': 'not_established',
           'threshold_sd': cfg.threshold_sd, 'transform': cfg.transform}
    if snap.state != 'established':
        return row
    if value is None or not math.isfinite(value):
        row['flag'] = 'not_available'
        return row
    if quality != 'valid':
        row['flag'] = 'not_compared_quality'
        return row
    ref = snap.reference_value
    row['delta'] = value - ref
    if cfg.pct_meaningful and ref not in (None, 0) and abs(ref) > 1e-12:
        row['delta_pct'] = 100.0 * (value - ref) / ref
    if not snap.sd or snap.sd <= 0 or (cfg.transform == 'log' and value <= 0):
        row['flag'] = 'no_variance'
        return row
    z = (_forward(value, cfg.transform) - snap.mean) / snap.sd
    row['z'] = z
    if z >= cfg.threshold_sd:
        row['flag'] = 'above_personal_range'
    elif z <= -cfg.threshold_sd:
        row['flag'] = 'below_personal_range'
    elif z > 0:
        row['flag'] = 'within_range_higher'
    elif z < 0:
        row['flag'] = 'within_range_lower'
    else:
        row['flag'] = 'within_range'
    return row
