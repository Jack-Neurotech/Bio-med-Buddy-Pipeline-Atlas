"""Checks for the V2 mathematical-calculations spec (4 Dec 2026).

1. Spectral entropy uses log2, so it is labelled in bits, not nats.
2. 50 Hz and 60 Hz mains are selectable in every module, large recordings included.
3. The report and the Coach UI explain the filter range, chart axis, hum check
   and sleep-staging minimums.
4. Streaming skewness and kurtosis use centered (Welford / Pébay) moments and
   match scipy.stats even with a large DC offset.
"""
from pathlib import Path
from tempfile import TemporaryDirectory

import mne
import numpy as np
import pytest
from scipy.stats import kurtosis, skew

from neurobuddy_v2.comparative import metric_unit
from neurobuddy_v2.large_recordings import Accumulator
from neurobuddy_v2.pipeline import process
from neurobuddy_v2.reporting import _frequency_settings_markup

ROOT = Path(__file__).resolve().parents[2]


# 1. Spectral entropy units -------------------------------------------------

def test_spectral_entropy_is_labelled_bits():
    assert metric_unit('channel_statistics.Cz.spectral_entropy') == 'bits'
    assert metric_unit('spectral_entropy') == 'bits'


def test_spectral_entropy_value_is_base_two():
    """A flat 8-bin spectrum has exactly log2(8) = 3 bits of entropy."""
    from neurobuddy_v2 import legacy_combined
    src = Path(legacy_combined.__file__).read_text()
    assert 'np.log2(p_nonzero)' in src
    p = np.full(8, 1 / 8)
    assert -np.sum(p * np.log2(p)) == pytest.approx(3.0)


# 4. Centered streaming moments ---------------------------------------------

def _chunked(x_volts, chunk):
    acc = Accumulator(['a'] * x_volts.shape[0], 250.0, n_fft=8)
    for i in range(0, x_volts.shape[1], chunk):
        local = Accumulator(['a'] * x_volts.shape[0], 250.0, n_fft=8)
        local.add(x_volts[:, i:i + chunk], start=i, stride=10**9, accumulate_psd=False)
        acc.merge_chunk(local)
    return acc


@pytest.mark.parametrize('offset_uv', [0.0, 100.0, 1e4, 1e6])
def test_streaming_moments_match_scipy_with_dc_offset(offset_uv):
    """Spec example: baseline near 100 with tiny (0.01) wiggles, and larger offsets."""
    rng = np.random.default_rng(11)
    wiggle = 0.01 * rng.gamma(2.0, 1.0, size=(2, 60_000))  # skewed, heavy-ish tail
    wiggle[1] = 0.01 * rng.standard_t(6, size=60_000)
    x_uv = offset_uv + wiggle
    for chunk in (7_000, 60_000):
        mean, sd, var, sk, ku = _chunked(x_uv * 1e-6, chunk).result()
        for ch in range(2):
            v = x_uv[ch]
            assert mean[ch] == pytest.approx(np.mean(v), rel=1e-12, abs=1e-12)
            assert var[ch] == pytest.approx(np.var(v), rel=1e-6)
            assert sd[ch] == pytest.approx(np.std(v), rel=1e-6)
            assert sk[ch] == pytest.approx(skew(v), rel=1e-5, abs=1e-6)
            assert ku[ch] == pytest.approx(kurtosis(v), rel=1e-5, abs=1e-6)


def test_raw_power_sums_drift_but_centered_moments_do_not():
    """Documents why the change was made: the old raw-sum formula drifts at offset 1e4."""
    rng = np.random.default_rng(3)
    v = 1e4 + 0.01 * rng.gamma(2.0, 1.0, size=50_000)
    n = len(v); m = np.sum(v) / n
    s2, s3, s4 = (np.sum(v ** k) for k in (2, 3, 4))
    old_var = max(s2 / n - m * m, 0)
    old_kurt = (s4 / n - 4 * m * s3 / n + 6 * m * m * s2 / n - 3 * m ** 4) / old_var ** 2 - 3 if old_var else np.nan
    assert not np.isclose(old_kurt, kurtosis(v), rtol=1e-2)
    _, _, _, sk, ku = _chunked(v[None, :] * 1e-6, 4_096).result()
    assert ku[0] == pytest.approx(kurtosis(v), rel=1e-5)
    assert sk[0] == pytest.approx(skew(v), rel=1e-5)


def test_streaming_moments_match_standard_mode_end_to_end():
    """Large-file streaming and standard mode agree on skewness/kurtosis of one recording."""
    with TemporaryDirectory() as tmp:
        p = Path(tmp); sf = 100
        rng = np.random.default_rng(5)
        t = np.arange(0, 60, 1 / sf)
        sig = np.vstack([5e-3 + 4e-6 * np.sin(2 * np.pi * 10 * t) + 1e-6 * rng.gamma(2, 1, t.size),
                         -2e-3 + 3e-6 * np.sin(2 * np.pi * 6 * t) + 1e-6 * rng.standard_normal(t.size)])
        raw = mne.io.RawArray(sig, mne.create_info(['C3', 'C4'], sf, ['eeg'] * 2), verbose='ERROR')
        eeg = p / 'rec_eeg.fif'; raw.save(eeg, verbose='ERROR')
        std = process(eeg, p / 'std', player_frames=4, large_threshold_mb=10**6)[0][0]
        big = process(eeg, p / 'big', player_frames=4, large_threshold_mb=0, chunk_seconds=13)[0][0]
        assert big['shared_metrics']['preprocessing']['memory_strategy'] == 'bounded_chunk_streaming'
        for ch in ('C3', 'C4'):
            a = std['shared_metrics']['channel_statistics'][ch]
            b = big['shared_metrics']['channel_statistics'][ch]
            assert b['skewness'] == pytest.approx(a['skewness'], rel=1e-6, abs=1e-9)
            assert b['kurtosis'] == pytest.approx(a['kurtosis'], rel=1e-6, abs=1e-9)
            assert b['mean'] == pytest.approx(a['mean'], rel=1e-9)


# 2. Mains frequency selectable in large recordings -------------------------

@pytest.mark.parametrize('mains', [50.0, 60.0])
def test_large_recordings_honour_selected_mains(mains):
    with TemporaryDirectory() as tmp:
        p = Path(tmp); sf = 250
        t = np.arange(0, 40, 1 / sf)
        rng = np.random.default_rng(1)
        hum = 20e-6 * np.sin(2 * np.pi * 50 * t)  # a 50 Hz-region recording
        sig = np.vstack([3e-6 * rng.standard_normal(t.size) + hum] * 2)
        raw = mne.io.RawArray(sig, mne.create_info(['C3', 'C4'], sf, ['eeg'] * 2), verbose='ERROR')
        eeg = p / 'hum_eeg.fif'; raw.save(eeg, verbose='ERROR')
        report = process(eeg, p / 'out', player_frames=4, large_threshold_mb=0, chunk_seconds=15,
                         mains_frequency_hz=mains)[0][0]
        assert report['provenance']['mains_frequency_hz'] == mains
        line = report['quality']['ionm_artifacts']['C3']['line_noise']
        assert line.get('mains_frequency_hz') == mains
        # 50 Hz hum is found only when the 50 Hz setting is chosen.
        assert line.get('detected') is (mains == 50.0)


# 3. Frequency-setting explanations ---------------------------------------------

def test_report_explains_frequency_settings():
    clean = {'recording': {'sample_rate_hz': 250.0},
             'provenance': {'mains_frequency_hz': 50},
             'shared_metrics': {'preprocessing': {'filtered_quality': '1.0-45.0 Hz'}}}
    html = _frequency_settings_markup(clean)
    assert 'Band-pass filter: 1.0-45.0 Hz' in html and '0.9 × Nyquist' in html
    assert 'Spectrum chart axis: 0 to 50 Hz' in html
    assert '49 to 51 Hz' in html and '45 to 55 Hz' in html
    assert '80 Hz' in html and '300 seconds' in html and '30-second' in html
    assert 'bits' in html
    low = _frequency_settings_markup({'recording': {'sample_rate_hz': 80.0}, 'provenance': {'mains_frequency_hz': 60}})
    assert 'Spectrum chart axis: 0 to 40 Hz' in low and '59 to 61 Hz' in low


def test_coach_ui_offers_50_and_60_hz_and_sends_choice():
    page = (ROOT / 'Index.html').read_text(encoding='utf-8')
    script = (ROOT / 'v2' / 'app.js').read_text(encoding='utf-8')
    assert 'id="mains-frequency"' in page
    assert '<option value="50">' in page and '<option value="60" selected>' in page
    assert 'Frequency settings explained' in page and '80 Hz' in page and '300 seconds' in page
    assert "mains_frequency_hz:Number($('mains-frequency')?.value)===50?50:60" in script
    assert 'mains_frequency_hz:60}' not in script


# Spectral entropy does not depend on recording length --------------------------

def _entropy_signal(secs, sf=250, seed=0):
    rng = np.random.default_rng(seed)
    t = np.arange(int(secs * sf)) / sf
    return 5e-6 * np.sin(2 * np.pi * 10 * t) + 2e-6 * rng.standard_normal(t.size)


def test_standard_entropy_is_independent_of_recording_length():
    from neurobuddy_v2.legacy_combined import eeg_statistics
    from scipy import signal
    short = eeg_statistics(_entropy_signal(60), 250.0)['spectral_entropy']
    long = eeg_statistics(_entropy_signal(240), 250.0)['spectral_entropy']
    assert abs(short - long) < 0.05
    # Old full-record periodogram method grows with length (the bug fixed here).
    def periodogram_entropy(x):
        _, p = signal.periodogram(x, fs=250.0, detrend='constant', scaling='density')
        p = p / p.sum(); p = p[p > 0]
        return -np.sum(p * np.log2(p))
    assert periodogram_entropy(_entropy_signal(240)) - periodogram_entropy(_entropy_signal(60)) > 0.3
    # Exact value: the 4 s Welch spectrum of the signal.
    x = _entropy_signal(60)
    _, p = signal.welch(x, fs=250.0, nperseg=1000, noverlap=500, scaling='density')
    p = p / p.sum(); p = p[p > 0]
    assert short == pytest.approx(-np.sum(p * np.log2(p)), rel=1e-12)


def test_standard_and_streaming_entropy_agree():
    with TemporaryDirectory() as tmp:
        p = Path(tmp)
        x = _entropy_signal(120)
        raw = mne.io.RawArray(np.vstack([x, x]), mne.create_info(['C3', 'C4'], 250, ['eeg'] * 2), verbose='ERROR')
        eeg = p / 'ent_eeg.fif'; raw.save(eeg, verbose='ERROR')
        std = process(eeg, p / 'std', player_frames=4, large_threshold_mb=10**6)[0][0]
        big = process(eeg, p / 'big', player_frames=4, large_threshold_mb=0, chunk_seconds=30)[0][0]
        a = std['shared_metrics']['channel_statistics']['C3']['spectral_entropy']
        b = big['shared_metrics']['channel_statistics']['C3']['spectral_entropy']
        assert abs(a - b) < 0.02
