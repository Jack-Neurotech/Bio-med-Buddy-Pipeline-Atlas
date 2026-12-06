"""Frequency-domain HRV: known sinusoidal modulation gives the expected band powers (A^2 / 2), and long,
short or poor windows are refused rather than computed."""
import math

import pytest

from backend.atlas import hrv


def series(dur, hf_amp=30.0, lf_amp=40.0):
    t, out = 0.0, []
    while t < dur:
        rr = 1000 + hf_amp * math.sin(2 * math.pi * 0.25 * t) + lf_amp * math.sin(2 * math.pi * 0.1 * t)
        t += rr / 1000
        out.append((t, rr, True))
    return out


def test_band_powers_match_sinusoid_variance():
    p = hrv.clean_params({'window_s': 300})
    f = hrv.features(hrv.window(series(320), p), p)
    assert f['quality'] == 'valid'
    assert f['values']['hrv.lf_ms2'] == pytest.approx(40 ** 2 / 2, rel=0.1)
    assert f['values']['hrv.hf_ms2'] == pytest.approx(30 ** 2 / 2, rel=0.1)
    assert f['values']['hrv.lf_hf_ratio'] == pytest.approx(f['values']['hrv.lf_ms2'] / f['values']['hrv.hf_ms2'])


def test_hf_only_modulation_puts_little_power_in_lf():
    p = hrv.clean_params({'window_s': 300})
    f = hrv.features(hrv.window(series(320, lf_amp=0.0), p), p)
    assert f['values']['hrv.hf_ms2'] == pytest.approx(450, rel=0.1)
    assert f['values']['hrv.lf_ms2'] < 0.05 * f['values']['hrv.hf_ms2']


@pytest.mark.parametrize('window_s,reason', [(0, 'whole-record'), (60, 'outside 120-600 s'), (1200, 'outside 120-600 s')])
def test_frequency_domain_refused_outside_short_term_windows(window_s, reason):
    p = hrv.clean_params({'window_s': window_s})
    f = hrv.features(hrv.window(series(1300), p), p)
    assert f['values']['hrv.lf_ms2'] is None and reason in f['frequency']['reason']
