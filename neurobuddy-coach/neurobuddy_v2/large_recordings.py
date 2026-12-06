"""Bounded-memory (out-of-core) analysis for long EEGLAB / overnight PSG files.

A large .fdt is read through MNE's lazy reader in short windows. We never call
raw.load_data(), never make a full-length filtered copy, and never compute a
record-length periodogram. Estimates that differ from the legacy full-record
periodogram/median are explicitly identified in the provenance.
"""
from __future__ import annotations

from pathlib import Path
import os
import threading
from concurrent.futures import ThreadPoolExecutor
import numpy as np
from scipy import signal
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

from .legacy_combined import Settings, BANDS, band_power
from .figure_tables import spec

DEFAULT_THRESHOLD_MIB = 256
DEFAULT_CHUNK_SECONDS = 60


def requires_streaming(raw, bundle, threshold_mib=DEFAULT_THRESHOLD_MIB):
    if threshold_mib <= 0:
        return True
    n_eeg = sum(t == 'eeg' for t in raw.get_channel_types())
    expected_float_bytes = raw.n_times * n_eeg * 8
    disk_bytes = max([p.stat().st_size for p in (bundle.signal, bundle.companion) if p is not None], default=0)
    return max(expected_float_bytes, disk_bytes) >= threshold_mib * 1024 * 1024


class WindowFiltered:
    """A lazy, chunk-only filtered EEG view, not an MNE Raw object.

    Use for sleep/motor windowed features. Reject unbounded requests instead
    of quietly materializing many hours of data. SOS forward/backward filtering
    with an 8-second pad is only an approximation of whole-run filtering.
    """
    def __init__(self, raw, channels, cfg, max_window_s=120):
        self.raw = raw
        self.ch_names = list(channels)
        self.info = raw.info
        self.n_times = raw.n_times
        self.first_samp = raw.first_samp
        self.max_window_s = max_window_s
        nyq = float(raw.info['sfreq']) / 2
        self.high = min(cfg.low_pass_hz, nyq * .90)
        self.low = cfg.high_pass_hz
        if self.low >= self.high:
            raise ValueError('Sampling rate too low for the default filtering branch')
        self.sos = signal.butter(4, [self.low, self.high], fs=float(raw.info['sfreq']),
                                 btype='bandpass', output='sos')

    def get_data(self, picks=None, start=None, stop=None):
        sf = float(self.info['sfreq'])
        if start is None or stop is None:
            raise ValueError('Out-of-core filtered data requires explicit start and stop sample indexes')
        start, stop = int(start), int(stop)
        if start < 0 or stop <= start or stop > self.n_times:
            raise ValueError('Invalid filtered sample range')
        if stop - start > int(self.max_window_s * sf) + 1:
            raise MemoryError('Requested filtered window exceeds bounded-memory limit')
        context = int(8 * sf)
        a, b = max(0, start-context), min(self.n_times, stop+context)
        names = self.ch_names if picks is None else ([picks] if isinstance(picks,str) else list(picks))
        data = self.raw.get_data(picks=names, start=a, stop=b)
        if data.shape[1] < 25:
            return data[:,start-a:stop-a]
        filtered = signal.sosfiltfilt(self.sos, data, axis=1)
        return filtered[:,start-a:stop-a]


class Accumulator:
    """Streaming raw/signal moments plus a fixed-grid averaged Welch PSD."""
    def __init__(self, channels, fs, *, n_fft):
        self.channels = list(channels)
        self.fs = fs
        self.n = 0
        zeros = np.zeros(len(channels),dtype=float)
        # Centered running moments in microvolts (Welford / Pébay). ``mean`` is
        # the running mean and m2, m3, m4 are sums of (x - mean)^k. Updating
        # around the running mean keeps skewness and kurtosis accurate when a
        # channel has a large DC offset, unlike raw power sums of x^3 and x^4.
        self.mean = zeros.copy()
        self.m2 = zeros.copy(); self.m3 = zeros.copy(); self.m4 = zeros.copy()
        # Uncentered sum of squares, used only for RMS and the SNR proxy.
        self.s2 = zeros.copy()
        self.low = np.full(len(channels),np.inf)
        self.high = np.full(len(channels),-np.inf)
        self.abspeak = zeros.copy()
        self.zc = np.zeros(len(channels),dtype=np.int64)
        self.diff_sq = zeros.copy()
        self.diff_n = 0
        self.diff2_sq = zeros.copy()
        self.diff2_n = 0
        self.prev = None
        self.prev2 = None
        self.nonfinite = np.zeros(len(channels),dtype=np.int64)
        self.n_fft = n_fft
        self.psd_sum = np.zeros((len(channels),n_fft//2+1),dtype=float)
        self.psd_windows = 0
        self.reservoir = [[] for _ in channels]
        self.first = None

    def add(self, data, *, start, stride, accumulate_psd=True, psd=None):
        if data.size == 0: return
        uv = np.asarray(data,dtype=float)*1e6
        finite = np.isfinite(uv)
        self.nonfinite += np.sum(~finite,axis=1)
        # Preserve non-finite status for reporting. Replace NaNs only for
        # bounded moment arithmetic, not with scientifically claimed samples.
        valid = np.where(finite,uv,0.0)
        nb = valid.shape[1]
        mean_b = np.mean(valid,axis=1)
        centered = valid - mean_b[:,None]
        sq = centered*centered
        self._combine_moments(nb, mean_b, np.sum(sq,axis=1),
                              np.sum(sq*centered,axis=1), np.sum(sq*sq,axis=1))
        self.s2 += np.sum(valid*valid,axis=1)
        self.low = np.minimum(self.low,np.min(valid,axis=1))
        self.high = np.maximum(self.high,np.max(valid,axis=1))
        self.abspeak = np.maximum(self.abspeak,np.max(np.abs(valid),axis=1))
        if self.prev is not None:
            self.zc += np.not_equal(np.signbit(self.prev),np.signbit(valid[:,0])).astype(int)
            self.diff_sq += np.square(valid[:,0]-self.prev)
            self.diff_n += 1
            if self.prev2 is not None:
                self.diff2_sq += np.square(valid[:,0]-2*self.prev+self.prev2)
                self.diff2_n += 1
        self.zc += np.sum(np.signbit(valid[:,1:]) != np.signbit(valid[:,:-1]),axis=1)
        delta=np.diff(valid,axis=1)
        self.diff_sq += np.sum(delta*delta,axis=1)
        self.diff_n += valid.shape[1]-1
        if delta.shape[1]>1:
            self.diff2_sq += np.sum(np.square(np.diff(valid, n=2, axis=1)),axis=1)
            self.diff2_n += delta.shape[1]-1
        self.prev2 = valid[:,-2].copy() if valid.shape[1]>=2 else self.prev
        self.prev = valid[:,-1].copy()
        self.first = valid[:,0].copy()
        # Deterministic, bounded subsample only for approximate quantiles.
        selected = np.arange(valid.shape[1],dtype=int)
        selected = selected[(selected + start) % stride == 0]
        if len(selected):
            sample=valid[:,selected]
            for i in range(len(self.channels)):
                self.reservoir[i].extend(sample[i].tolist())
        if accumulate_psd and valid.shape[1]>=self.n_fft:
            if psd is None:
                p, n_segments = _welch_density(data, self.fs, self.n_fft)
            else:
                p, n_segments = psd
            # scipy.welch outputs mean per chunk; weighting by segment count
            self.psd_sum += p*n_segments
            self.psd_windows += n_segments

    def merge_chunk(self, local):
        """Fold one chunk accumulator into this one, including the boundary sample.

        ``local`` must be the result of ``add`` on a fresh accumulator, so its
        sums match one chunk and do not already include a previous-chunk boundary.
        """
        if local.n == 0:
            return
        if self.prev is not None and local.first is not None:
            self.zc += np.not_equal(np.signbit(self.prev), np.signbit(local.first)).astype(int)
            self.diff_sq += np.square(local.first - self.prev)
            self.diff_n += 1
            if self.prev2 is not None:
                self.diff2_sq += np.square(local.first - 2 * self.prev + self.prev2)
                self.diff2_n += 1
        self._combine_moments(local.n, local.mean, local.m2, local.m3, local.m4)
        self.nonfinite += local.nonfinite
        self.s2 += local.s2
        self.low = np.minimum(self.low, local.low)
        self.high = np.maximum(self.high, local.high)
        self.abspeak = np.maximum(self.abspeak, local.abspeak)
        self.zc += local.zc
        self.diff_sq += local.diff_sq
        self.diff_n += local.diff_n
        self.diff2_sq += local.diff2_sq
        self.diff2_n += local.diff2_n
        if local.n >= 2:
            self.prev2 = None if local.prev2 is None else local.prev2.copy()
            self.prev = None if local.prev is None else local.prev.copy()
        else:
            self.prev2 = None if self.prev is None else self.prev.copy()
            self.prev = None if local.prev is None else local.prev.copy()
        for i in range(len(self.channels)):
            self.reservoir[i].extend(local.reservoir[i])
        self.psd_sum += local.psd_sum
        self.psd_windows += local.psd_windows

    def _combine_moments(self, nb, mean_b, m2_b, m3_b, m4_b):
        """Fold a block's centered moments into the running ones (Pébay 2008).

        Pairwise update of count, mean and central moment sums M2..M4 for
        two disjoint sample sets A (running) and B (new block), with
        delta = mean_B - mean_A and n = n_A + n_B:

          M2 = M2a + M2b + delta^2 nA nB / n
          M3 = M3a + M3b + delta^3 nA nB (nA - nB) / n^2
               + 3 delta (nA M2b - nB M2a) / n
          M4 = M4a + M4b + delta^4 nA nB (nA^2 - nA nB + nB^2) / n^3
               + 6 delta^2 (nA^2 M2b + nB^2 M2a) / n^2
               + 4 delta (nA M3b - nB M3a) / n
        """
        if nb == 0:
            return
        na = self.n
        if na == 0:
            self.n = nb
            self.mean = np.array(mean_b,dtype=float,copy=True)
            self.m2 = np.array(m2_b,dtype=float,copy=True)
            self.m3 = np.array(m3_b,dtype=float,copy=True)
            self.m4 = np.array(m4_b,dtype=float,copy=True)
            return
        n = na + nb
        na_f, nb_f, n_f = float(na), float(nb), float(n)
        delta = mean_b - self.mean
        d2 = delta*delta
        m2_a, m3_a, m4_a = self.m2, self.m3, self.m4
        m4 = (m4_a + m4_b + d2*d2*na_f*nb_f*(na_f*na_f - na_f*nb_f + nb_f*nb_f)/n_f**3
              + 6.0*d2*(na_f*na_f*m2_b + nb_f*nb_f*m2_a)/n_f**2
              + 4.0*delta*(na_f*m3_b - nb_f*m3_a)/n_f)
        m3 = (m3_a + m3_b + d2*delta*na_f*nb_f*(na_f - nb_f)/n_f**2
              + 3.0*delta*(na_f*m2_b - nb_f*m2_a)/n_f)
        m2 = m2_a + m2_b + d2*na_f*nb_f/n_f
        self.mean = self.mean + delta*nb_f/n_f
        self.m2, self.m3, self.m4 = m2, m3, m4
        self.n = n

    def result(self):
        n=max(1,self.n)
        mean=self.mean.copy()
        variance=np.maximum(self.m2/n,0)
        std=np.sqrt(variance)
        third=self.m3/n
        fourth=self.m4/n
        skew=np.divide(third,std**3,out=np.full(len(mean),np.nan),where=std>0)
        kurt=np.divide(fourth,variance**2,out=np.full(len(mean),np.nan),where=variance>0)-3
        return mean,std,variance,skew,kurt

    def psd(self):
        return self.psd_sum / max(1,self.psd_windows)


def _num(v):
    x=float(v)
    return x if np.isfinite(x) else None


def _welch_density(data, fs, n_fft):
    """Same segment-mean Welch spectrum analyze_large stores per chunk."""
    _, psd = signal.welch(np.asarray(data, dtype=float), fs=fs, nperseg=n_fft,
                          noverlap=n_fft // 2, axis=1, scaling='density')
    step = n_fft - n_fft // 2
    n_segments = 1 + (data.shape[1] - n_fft) // step
    return psd, n_segments


def _read_chunk_pair(raw, chans, sos, start, stop, context, read_lock):
    """One padded read, then the same raw slice and SOS filtfilt window as before.

    Filtering and the spectra run outside the read lock so chunks can overlap
    in time without changing either array.
    """
    a = max(0, start - context)
    b = min(raw.n_times, stop + context)
    with read_lock:
        block = np.array(raw.get_data(picks=chans, start=a, stop=b), copy=True)
    offset = start - a
    width = stop - start
    raw_chunk = block[:, offset:offset + width]
    if block.shape[1] < 25:
        return raw_chunk, raw_chunk
    filtered = signal.sosfiltfilt(sos, block, axis=1)
    return raw_chunk, filtered[:, offset:offset + width]


def _ordered_parallel(fn, items, workers):
    """Run fn over items, yielding results in input order with bounded memory."""
    items = list(items)
    workers = max(1, min(int(workers), len(items) or 1))
    if workers == 1 or len(items) <= 1:
        for item in items:
            yield fn(item)
        return
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = []
        incoming = iter(items)
        for _ in range(workers):
            try:
                pending.append(pool.submit(fn, next(incoming)))
            except StopIteration:
                break
        while pending:
            yield pending.pop(0).result()
            try:
                pending.append(pool.submit(fn, next(incoming)))
            except StopIteration:
                pass


def analyze_large(raw, out: Path, *, chunk_seconds=DEFAULT_CHUNK_SECONDS, mains_frequency_hz: float = 60.0):
    """Calculate bounded-memory shared statistics and five companion figures."""
    from .legacy_combined import Settings
    cfg=Settings(mains_frequency_hz=mains_frequency_hz)
    fs=float(raw.info['sfreq'])
    chans=[c for c,t in zip(raw.ch_names,raw.get_channel_types()) if t=='eeg']
    filtered=WindowFiltered(raw,chans,cfg,max_window_s=max(120,chunk_seconds))
    # Keep a single float64 EEG chunk below ~32 MiB even if the operator
    # chooses a very long time window or the recording has 128+ channels.
    max_samples_by_memory=max(128,int((32*1024*1024)//(8*len(chans))))
    samples_per_chunk=min(max(int(12*fs),int(chunk_seconds*fs)),max_samples_by_memory)
    if samples_per_chunk < int(12*fs):
        raise MemoryError('Channel count / sampling rate exceeds the 32 MiB per-chunk safety budget')
    # Avoid high FFT memory even on high-sample-rate recordings.
    nfft=max(8,min(int(4*fs),samples_per_chunk))
    stride=max(1,raw.n_times//20000)
    a=Accumulator(chans,fs,n_fft=nfft)
    af=Accumulator(chans,fs,n_fft=nfft)
    num_chunks=(raw.n_times+samples_per_chunk-1)//samples_per_chunk
    context=int(8*fs)
    read_lock=threading.Lock()
    workers=min(4, os.cpu_count() or 1)
    starts=[start for start in range(0, raw.n_times, samples_per_chunk)]

    def _prepare(start):
        stop=min(raw.n_times, start+samples_per_chunk)
        raw_chunk, filt_chunk=_read_chunk_pair(raw, chans, filtered.sos, start, stop, context, read_lock)
        spectra=None
        if raw_chunk.shape[1] >= nfft:
            spectra=(_welch_density(raw_chunk, fs, nfft), _welch_density(filt_chunk, fs, nfft))
        raw_psd, filt_psd = spectra if spectra is not None else (None, None)
        # Moments run beside the read/filter/Welch work. A fresh accumulator has
        # no previous sample, so merge_chunk applies the one boundary sample later.
        raw_acc=Accumulator(chans, fs, n_fft=nfft)
        filt_acc=Accumulator(chans, fs, n_fft=nfft)
        raw_acc.add(raw_chunk, start=start, stride=stride, psd=raw_psd)
        filt_acc.add(filt_chunk, start=start, stride=stride, psd=filt_psd)
        return start, raw_chunk, filt_chunk, raw_acc, filt_acc

    # Reuse the filtered chunks for the quality pass when they fit in memory.
    # This night is about 5.3 GiB of raw plus filtered samples. Larger
    # recordings fall back to reading and filtering a second time.
    retain_bytes=raw.n_times * len(chans) * 8 * 2
    retain=retain_bytes <= 8 * 1024 ** 3
    held=[] if retain else None
    for ix, (start, chunk, filt, raw_acc, filt_acc) in enumerate(
            _ordered_parallel(_prepare, starts, workers)):
        a.merge_chunk(raw_acc)
        af.merge_chunk(filt_acc)
        if held is not None:
            held.append((start, chunk, filt))
        if (ix+1)%max(1,num_chunks//10)==0 or ix+1==num_chunks:
            print(f'[V2 large EEG] Processed {ix+1}/{num_chunks} chunks',flush=True)
    mean,sd,var,skew,kurt=a.result()
    fmean,fsd,fvar,_,_=af.result()
    frequencies=np.fft.rfftfreq(nfft,d=1/fs)
    spectra=a.psd()
    filtered_spectra=af.psd()
    # The >5 SD and near-rail counts need the global mean. Reuse the chunk
    # arrays already read and filtered above, then drop them.
    high_count=np.zeros(len(chans),dtype=np.int64)
    rail_count=np.zeros(len(chans),dtype=np.int64)
    transient=np.zeros(len(chans),dtype=np.int64)
    stimulation=np.zeros(len(chans),dtype=np.int64)
    transient_first=[[] for _ in chans]
    def _qc(item):
        start, raw_chunk, filt_chunk = item
        chunk=raw_chunk*1e6
        fil=filt_chunk*1e6
        high=np.sum(np.abs(chunk-mean[:,None])>5*sd[:,None],axis=1)
        rail=np.sum((chunk==a.low[:,None])|(chunk==a.high[:,None]),axis=1)
        z=np.divide(np.abs(fil-fmean[:,None]),fsd[:,None],out=np.zeros_like(fil),where=fsd[:,None]>0)
        tr=z>=cfg.transient_z
        times=[]
        for i in range(len(chans)):
            found=np.flatnonzero(tr[i])[:50]
            times.append(((found+start)/fs).tolist())
        return high, rail, np.sum(tr,axis=1), np.sum(z>=cfg.stimulation_z,axis=1), times
    def _reread_qc(start):
        stop=min(raw.n_times, start+samples_per_chunk)
        raw_chunk, filt_chunk=_read_chunk_pair(raw, chans, filtered.sos, start, stop, context, read_lock)
        return _qc((start, raw_chunk, filt_chunk))
    qc_source = held if held is not None else starts
    qc_fn = _qc if held is not None else _reread_qc
    for ix, (high, rail, trans, stim, times) in enumerate(
            _ordered_parallel(qc_fn, qc_source, workers)):
        high_count += high
        rail_count += rail
        transient += trans
        stimulation += stim
        for i in range(len(chans)):
            remaining=50-len(transient_first[i])
            if remaining>0:transient_first[i].extend(times[i][:remaining])
        if (ix+1)%max(1,num_chunks//10)==0 or ix+1==num_chunks:
            print(f'[V2 large EEG] QC pass {ix+1}/{num_chunks} chunks',flush=True)
    del held
    q,arts,stats,outliers={},{},{},{}
    grade_codes={'bad':0,'poor':1,'fair':2,'good':3}
    band_names=tuple(BANDS)
    for i,ch in enumerate(chans):
        p=spectra[i];total=float(np.sum(p)*fs/nfft)
        powers={k:band_power(frequencies,p,*ab) for k,ab in BANDS.items()}
        btot=sum(x for x in powers.values() if np.isfinite(x))
        ratios={}
        for name,numer,denom in (('theta_delta_ratio','theta','delta'),('alpha_theta_ratio','alpha','theta'),
                                 ('beta_alpha_ratio','beta','alpha'),('beta_theta_ratio','beta','theta')):
            ratios[name]=_num(powers[numer]/powers[denom]) if powers[denom]>0 else None
        pnorm=p/np.sum(p) if np.sum(p)>0 else np.zeros_like(p)
        positive=pnorm[pnorm>0]
        edge=float(frequencies[min(len(frequencies)-1,np.searchsorted(np.cumsum(p),.95*np.sum(p)))]) if np.sum(p)>0 else None
        alphamask=(frequencies>=8)&(frequencies<13)
        peakalpha=float(frequencies[alphamask][np.argmax(p[alphamask])]) if np.any(alphamask) else None
        sample=np.asarray(a.reservoir[i],dtype=float)
        median=float(np.median(sample)) if len(sample) else float('nan')
        mad=float(np.median(np.abs(sample-median))) if len(sample) else float('nan')
        stats[ch]={'metrics_available':not bool(a.nonfinite[i]),'finite_fraction':1-a.nonfinite[i]/a.n,
          'mean':mean[i]*1e-6,'standard_deviation':sd[i]*1e-6,'variance':var[i]*1e-12,
          'rms':np.sqrt(a.s2[i]/a.n)*1e-6,'peak_to_peak':(a.high[i]-a.low[i])*1e-6,
          'min':a.low[i]*1e-6,'max':a.high[i]*1e-6,'median':_num(median*1e-6),
          'mad':_num(mad*1e-6),'skewness':_num(skew[i]),'kurtosis':_num(kurt[i]),
          'zero_crossings':int(a.zc[i]),'zero_crossing_rate':a.zc[i]/a.n,
          'crest_factor':_num(a.abspeak[i]/np.sqrt(a.s2[i]/a.n)) if a.s2[i]>0 else None,
          'high_amplitude_fraction':high_count[i]/a.n,'total_spectral_power':total,
          'dominant_frequency':float(frequencies[np.argmax(p)]),'peak_alpha_frequency':peakalpha,
          'spectral_entropy':float(-np.sum(positive*np.log2(positive))), 'spectral_edge':edge,
          'total_band_power':btot,'estimation_method':'streamed_chunk_welch',
          'median_mad_method':'systematic_bounded_subsample',
          **{name+'_power':_num(power) for name,power in powers.items()},
          **{name+'_relative':_num(power/btot) if btot else None for name,power in powers.items()},**ratios}
        r=float(np.sqrt(af.s2[i]/af.n))*1e-6
        clip=float(rail_count[i]/a.n)
        proxy=float(10*np.log10(af.s2[i]/af.diff_sq[i])) if af.diff_sq[i]>0 and af.s2[i]>0 else None
        flat=(af.high[i]-af.low[i])*1e-6 <= cfg.flatline_ptp_volts
        clipping=clip>=cfg.clipping_edge_fraction
        gr='bad' if flat or clipping or (proxy is not None and proxy<0) else 'poor' if proxy is not None and proxy<5 else 'fair' if proxy is not None and proxy<10 else 'good'
        if a.nonfinite[i] or af.nonfinite[i]:
            gr='bad'
        q[ch]={'quality':gr,'finite_fraction':1-af.nonfinite[i]/af.n,'mean':fmean[i]*1e-6,'rms':r,
            'standard_deviation':fsd[i]*1e-6,'variance':fvar[i]*1e-12,
            'peak_to_peak':(af.high[i]-af.low[i])*1e-6,
            'minimum':af.low[i]*1e-6,'maximum':af.high[i]*1e-6,
            'snr_difference_proxy_db':proxy,'flatline':bool(flat),
            'possible_clipping':bool(clipping),'clipping_edge_fraction':clip,
            'flags':(['flatline'] if flat else [])+(['possible_clipping'] if clipping else [])}
        mains=cfg.mains_frequency_hz
        target=(frequencies>=mains-1)&(frequencies<=mains+1)
        near=(frequencies>=mains-5)&(frequencies<=mains+5)&(~target)
        if fs/2 < mains+5 or not target.any() or not near.any():
            line={'assessable':False,'reason':'Mains frequency outside reliable spectral range'}
        else:
            background=float(np.median(p[near])); prominence=float(np.max(p[target])/background) if background>0 else None
            line={'assessable':True,'prominence_ratio':prominence,
                  'detected':bool(prominence is not None and prominence>=cfg.line_noise_prominence),
                  'mains_frequency_hz':mains}
        flags=(['line_noise'] if line.get('detected') else [])+(['transient'] if transient[i] else [])
        if stimulation[i]:flags.append('stimulation_pattern_not_cause')
        if flat:flags.append('electrode_problem')
        arts[ch]={'artifact_flags':flags,'artifact_present':bool(flags),
          'transient_count':int(transient[i]),'stimulation_threshold_count':int(stimulation[i]),
          'transient_first_times_s':transient_first[i], 'line_noise':line,
          'electrode_problem':'flatline' if flat else None}
    for name in chans:
        outliers[name]={'outlier':False,'note':'Full-record pairwise outlier audit not run in streaming mode'}
    # Create figures from bounded 10-second windows and accumulated PSD tables.
    ch=chans[0];n=min(raw.n_times,int(cfg.display_seconds*fs))
    t=np.arange(n)/fs
    wave=raw.get_data(picks=[ch],start=0,stop=n)[0]*1e6
    filt_wave=filtered.get_data(picks=[ch],start=0,stop=n)[0]*1e6
    figs={};tables={}
    fig,axes=plt.subplots(2,1,figsize=(12,6),sharex=True)
    axes[0].plot(t,wave,lw=.8);axes[0].set(title=f'Original EEG: {ch}',ylabel='Amplitude (µV)')
    axes[1].plot(t,filt_wave,lw=.8);axes[1].set(title=f'Window-filtered EEG: {ch}',ylabel='Amplitude (µV)',xlabel='Time (seconds)')
    fig.tight_layout();fig.savefig(out/'waveform_raw_vs_filtered.png',dpi=125);plt.close(fig)
    figs['Raw vs. filtered EEG waveform']='waveform_raw_vs_filtered.png'
    tables['Raw vs. filtered EEG waveform']=spec(
        [{'time_s':float(tt),'channel':ch,'raw_uv':float(r),'filtered_uv':float(f)} for tt,r,f in zip(t,wave,filt_wave)],
        'Complete 10-second waveform window; filtered version uses chunk-local SOS filtering.',
        summary={'sample_rate_hz':fs,'window_duration_s':n/fs})
    plotmask=frequencies<=min(50,fs/2)
    fig,ax=plt.subplots(figsize=(12,4))
    ax.plot(frequencies[plotmask],spectra[0][plotmask],label='Original')
    ax.plot(frequencies[plotmask],filtered_spectra[0][plotmask],label='Filtered')
    ax.set(xlabel='Frequency (Hz)',ylabel='PSD (V²/Hz)',title=f'Chunk-Welch power spectrum: {ch}')
    ax.legend();fig.tight_layout();fig.savefig(out/'power_spectrum.png',dpi=125);plt.close(fig)
    figs['EEG power spectrum']='power_spectrum.png'
    tables['EEG power spectrum']=spec(
        [{'frequency_hz':float(f),'channel':ch,'raw_psd_v2_per_hz':float(p),
          'filtered_psd_v2_per_hz':float(qp)}
          for f,p,qp in zip(frequencies[plotmask],spectra[0][plotmask],filtered_spectra[0][plotmask])],
        'Every displayed Welch spectral bin; unlike the legacy full-length periodogram, this is an estimate across chunks.',
        summary={'frequency_resolution_hz':fs/nfft,'method':'segment-weighted Welch across bounded chunks'})
    names=np.arange(len(chans));width=.20
    fig,ax=plt.subplots(figsize=(max(11,min(20,len(chans)*.38)),5))
    rows=[]
    for i,band in enumerate(band_names):
        ax.bar(names+(i-1.5)*width,[100*(stats[c][band+'_relative'] or 0) for c in chans],width,label=band.title())
    ax.set_xticks(names,labels=chans,rotation=90)
    ax.set(ylabel='Relative power (%)',title='Relative EEG band power by channel');ax.legend()
    fig.tight_layout();fig.savefig(out/'relative_band_power.png',dpi=125);plt.close(fig)
    figs['Relative EEG band power']='relative_band_power.png'
    for c in chans:
        rows.append({'channel':c,**{band+'_relative_pct':100*(stats[c][band+'_relative'] or 0) for band in band_names},
                     **{band+'_absolute_v2':stats[c][band+'_power'] for band in band_names}})
    tables['Relative EEG band power']=spec(rows,'Displayed relative band-power values, including absolute power in V².')
    fig,ax=plt.subplots(figsize=(max(10,min(20,len(chans)*.38)),4))
    ax.bar(chans,[q[c]['rms']*1e6 for c in chans]);ax.tick_params(axis='x',rotation=90)
    ax.set(title='Filtered channel RMS',ylabel='RMS (µV)')
    fig.tight_layout();fig.savefig(out/'channel_rms.png',dpi=125);plt.close(fig)
    figs['Channel RMS']='channel_rms.png'
    tables['Channel RMS']=spec([{'channel':c,'rms_filtered_uv':q[c]['rms']*1e6,'quality_grade':q[c]['quality']} for c in chans],
                               'Filtered channel RMS and screening grades.')
    fig,ax=plt.subplots(figsize=(max(10,min(20,len(chans)*.38)),4))
    ax.bar(chans,[grade_codes[q[c]['quality']] for c in chans]);ax.set_yticks([0,1,2,3],labels=['Bad','Poor','Fair','Good']);ax.tick_params(axis='x',rotation=90)
    ax.set(title='IONM-style channel quality (heuristic)')
    fig.tight_layout();fig.savefig(out/'channel_quality.png',dpi=125);plt.close(fig)
    figs['Channel quality']='channel_quality.png'
    tables['Channel quality']=spec([{'channel':c,'quality_score_0_bad_3_good':grade_codes[q[c]['quality']],
                                   'quality_grade':q[c]['quality'],'rms_filtered_uv':q[c]['rms']*1e6} for c in chans],
                                 'Heuristic screening grades and exact bar heights.')
    # Use the streamed *filtered* moments for the general Hjorth metrics.
    hjorth={}
    for i,ch in enumerate(chans):
        mobility=np.sqrt((af.diff_sq[i]/max(1,af.diff_n))/fvar[i]) if fvar[i]>0 else None
        complexity=(np.sqrt((af.diff2_sq[i]/max(1,af.diff2_n))/(af.diff_sq[i]/max(1,af.diff_n)))/mobility
                    if mobility and af.diff_sq[i]>0 and af.diff2_sq[i]>0 else None)
        hjorth[ch]={'hjorth_activity_v2':fvar[i]*1e-12,
                    'hjorth_mobility':_num(mobility) if mobility is not None else None,
                    'hjorth_complexity':_num(complexity) if complexity is not None else None}
    filtered.hjorth=hjorth
    warnings=[
      *(['Non-finite EEG values detected: channel statistics and PSD estimates may be unreliable.']
        if np.any(a.nonfinite) or np.any(af.nonfinite) else []),
      'Large-data out-of-core mode: legacy full-record periodogram replaced with chunk-wise Welch PSD.',
      'Large-data median/MAD are approximate estimates from a bounded deterministic subsample.',
      'Filtering uses an 8-second context and Butterworth SOS per chunk, not the legacy full-record FIR.',
      'Global IONM event-locked statistics and cross-channel outlier screening are not run in out-of-core mode.',
      'Screening grades and SNR proxy are heuristic; no clinical diagnostic interpretation.',
      'Artifact flags indicate possible issues and do not mean artifacts were removed.',
    ]
    return {'channel_statistics':stats,'ionm_quality':q,'ionm_artifacts':arts,
      'ionm_outliers':outliers,
      'ionm_event_audit':{'source':'streaming_mode','counts':{},'marker_pairs':{},'trial_statistics':{},'tests':[],
                         'screening':{'status':'unavailable','reason':'Global IONM event epoching disabled for memory safety'}},
      'preprocessing':{'raw_stats':'lazy_chunked_EEG',
          'filtered_quality':f'{cfg.high_pass_hz}-{filtered.high:.2f} Hz chunked Butterworth SOS',
          'artifact_removal_performed':False,'line_noise_assessed_on':'unfiltered_chunk_welch_PSD',
          'memory_strategy':'bounded_chunk_streaming', 'chunk_seconds':samples_per_chunk/fs,
          'maximum_raw_chunk_bytes':int(samples_per_chunk*len(chans)*8),
          'psd_method':'segment_weighted_welch', 'median_mad':'bounded_subsample',
          'legacy_ionm_event_comparisons':'not_run_in_streaming_mode'},
      'warnings':warnings,'figures':figs,'figure_tables':tables,
      '_filtered':filtered,'_eeg_channels':chans}
