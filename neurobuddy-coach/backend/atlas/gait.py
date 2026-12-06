"""P03 Biomechanical / Gait and running: running footage or lab motion capture -> gait metrics per session.

Three input forms, each with its own metric IDs (never pooled in one baseline):

1. Running video (MP4, MOV, AVI, M4V, WEBM), filmed from the side (sagittal view), one runner in frame, treadmill or
   overground. MediaPipe Pose Landmarker (BlazePose GHUM, 33 landmarks, Apache-2.0 model) tracks the body in each
   frame; the analysed part is capped (default 20 s). The 2D landmarks are processed exactly like form 2.
2. Pose landmark CSV (same 2D landmarks, for example exported by a phone app or by Atlas itself): ``# fps:`` line,
   columns time_s and <landmark>_x, <landmark>_y in pixels, optional <landmark>_v (visibility 0-1).
3. Lab 3D motion capture summary (Running Injury Clinic JSON, CC BY 4.0): the descriptive variables that the
   dataset's own published MATLAB pipeline computed from marker data (Ferber et al., Sci Data 2024).

2D markerless method (forms 1-2), per frame after a 2nd-order zero-lag Butterworth low-pass (8 Hz, or 0.4 x fps):
- Direction of travel from the nose relative to the ears (or the toes relative to the heels).
- Foot contact: the coordinate method of Zeni, Richards & Higginson (Gait Posture 2008;27:710-4) finds each
  most-forward heel position relative to the pelvis; in running this comes slightly before touchdown (the swing
  leg pulls back first), so touchdown is the first frame after it where the lowest foot point (heel or toe) is
  within 2 % of leg length of the ground level, and toe-off is the first frame where it rises above that band.
  Ground level = 98th percentile of the lowest foot point within +-0.6 s of the frame (about one stride), and
  leg length is taken locally the same way, so a runner passing a still camera also works. If no foot-height
  contact follows a Zeni frame (camera panning or tilting fast), Zeni's frame is kept as the contact for cadence
  and angles, and that stride has no contact time. Zeni's toe-off (most backward toe) is not used: in running the foot keeps
  moving backward after it leaves the ground, so it would be late.
- Cadence (steps/min) = 60 / mean step time; stride time per leg; ground contact time = toe-off - contact and duty
  factor = contact / stride, only when the video has at least 50 frames/s (at 30 frames/s one frame is 33 ms,
  about 15 % of a running contact).
- Knee flexion = 180 deg - hip-knee-ankle angle: at contact and its peak during contact.
- Hip extension = largest angle of the thigh behind the trunk line (2D, relative to the trunk).
- Trunk forward lean = shoulder-midpoint to hip-midpoint line versus vertical (positive = forward).
- Foot angle at contact = heel-to-toe line versus horizontal (positive = toes up). Strike pattern by the
  thresholds of Altman & Davis (Gait Posture 2012;35:298-300): rearfoot > 8 deg, midfoot -1.6 to 8 deg,
  forefoot < -1.6 deg (approximate in 2D video: no standing reference, shoe shape included).
- Vertical oscillation of the pelvis per step, in % of leg length (the video is not calibrated, so no centimetres).
- Signed symmetry index (Robinson et al. 1987): SI = 100 x (left - right) / mean(left, right), for step time and
  peak knee flexion in contact; only when both legs are tracked with good visibility.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import re
from pathlib import Path

import numpy as np

from . import render
from .adapter_base import Adapter, AdapterInputError, KIND_BY_METRIC, check_meta_date
from .baseline import MetricConfig
from .render import esc, num

ENGINE_VERSION = 'atlas-gait/1.0.0'
VIDEO_SUFFIXES = ('.mp4', '.mov', '.avi', '.m4v', '.webm')
LANDMARKS = {'nose': 0, 'left_ear': 7, 'right_ear': 8, 'left_shoulder': 11, 'right_shoulder': 12, 'left_elbow': 13,
             'right_elbow': 14, 'left_wrist': 15, 'right_wrist': 16, 'left_hip': 23,
             'right_hip': 24, 'left_knee': 25, 'right_knee': 26, 'left_ankle': 27, 'right_ankle': 28, 'left_heel': 29,
             'right_heel': 30, 'left_foot_index': 31, 'right_foot_index': 32}
CORE = ('left_shoulder', 'right_shoulder', 'left_hip', 'right_hip', 'left_knee', 'right_knee', 'left_ankle',
        'right_ankle', 'left_heel', 'right_heel', 'left_foot_index', 'right_foot_index')
MODELS = {   # MediaPipe Pose Landmarker task files (Apache-2.0), pinned by SHA-256
    'full': ('https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_full/float16/1/pose_landmarker_full.task',
             '5134a3aad27a58b93da0088d431f366da362b44e3ccfbe3462b3827a839011b1'),
    'lite': ('https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task',
             '59929e1d1ee95287735ddd833b19cf4ac46d29bc7afddbbf6753c459690d574a'),
}
MODEL_DIR: Path | None = None      # set by api.install(); ATLAS_POSE_MODEL_DIR overrides
MIN_FPS_CONTACT = 50.0
VIS_OK = 0.5                       # a landmark is used in a frame only above this visibility
VIS_LEG = 0.6                      # both legs need this mean visibility for left/right symmetry
STRIKE = (8.0, -1.6)               # Altman & Davis 2012 foot strike angle thresholds (deg)


def _m(key, label, unit, method, pct=True):
    return MetricConfig(f'gait.{key}.{method}', label + (' (video 2D)' if method == 'pose2d' else ' (lab 3D)'), unit,
                        pct_meaningful=pct)


POSE_METRICS = [
    _m('cadence_spm', 'Cadence', 'steps/min', 'pose2d'),
    _m('stride_time_s', 'Stride time', 's', 'pose2d'),
    _m('contact_time_ms', 'Ground contact time', 'ms', 'pose2d'),
    _m('duty_factor_pct', 'Duty factor', '%', 'pose2d'),
    _m('knee_flex_contact_deg', 'Knee flexion at contact', 'deg', 'pose2d'),
    _m('knee_flex_peak_deg', 'Peak knee flexion in contact', 'deg', 'pose2d'),
    _m('hip_ext_peak_deg', 'Peak hip extension (relative to trunk)', 'deg', 'pose2d', pct=False),
    _m('trunk_lean_deg', 'Trunk forward lean', 'deg', 'pose2d', pct=False),
    _m('foot_angle_contact_deg', 'Foot angle at contact', 'deg', 'pose2d', pct=False),
    _m('vertical_osc_pct_leg', 'Vertical oscillation of the pelvis', '% leg length', 'pose2d'),
    _m('step_time_si_pct', 'Step time symmetry index (L-R)', '%', 'pose2d', pct=False),
    _m('knee_flex_si_pct', 'Knee flexion symmetry index (L-R)', '%', 'pose2d', pct=False),
]
LAB_METRICS = [
    _m('cadence_spm', 'Cadence', 'steps/min', 'mocap3d'),
    _m('stride_length_m', 'Stride length', 'm', 'mocap3d'),
    _m('contact_time_ms', 'Ground contact time', 'ms', 'mocap3d'),
    _m('duty_factor_pct', 'Duty factor', '%', 'mocap3d'),
    _m('knee_flex_peak_deg', 'Peak knee flexion in stance', 'deg', 'mocap3d'),
    _m('hip_ext_peak_deg', 'Peak hip extension', 'deg', 'mocap3d', pct=False),
    _m('foot_angle_contact_deg', 'Foot angle at touchdown', 'deg', 'mocap3d', pct=False),
    _m('vertical_osc_mm', 'Vertical oscillation of the pelvis', 'mm', 'mocap3d'),
    _m('hip_add_peak_deg', 'Peak hip adduction', 'deg', 'mocap3d', pct=False),
    _m('contact_si_pct', 'Contact time symmetry index (L-R)', '%', 'mocap3d', pct=False),
    _m('knee_flex_si_pct', 'Knee flexion symmetry index (L-R)', '%', 'mocap3d', pct=False),
]
METRICS = POSE_METRICS + LAB_METRICS
KIND_BY_METRIC.update({m.metric_id: 'measured-derived' for m in METRICS})


def strike_pattern(angle):
    if angle is None:
        return None
    return 'rearfoot' if angle > STRIKE[0] else 'forefoot' if angle < STRIKE[1] else 'midfoot'


def si(left, right):
    if left is None or right is None or (left + right) == 0:
        return None
    return 100.0 * (left - right) / (0.5 * (left + right))


def _f(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _mean(xs):
    xs = [x for x in xs if x is not None and math.isfinite(x)]
    return float(np.mean(xs)) if xs else None


# ------------------------------------------------------------------ inputs -> 2D landmark tracks
def read_meta(text: str):
    meta, body = {}, []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith('#'):
            m = re.match(r'^#\s*([A-Za-z_]\w{0,40})\s*:\s*(.{0,300})$', s)
            if m:
                meta[m.group(1).lower()] = m.group(2).strip()
            continue
        body.append(s)
    return meta, body


def parse_pose_csv(text: str) -> dict:
    meta, body = read_meta(text)
    check_meta_date(meta)
    fps = _f(meta.get('fps'))
    if not fps or not 10 <= fps <= 1000:
        raise AdapterInputError('The pose CSV needs a "# fps: 60" line (frames per second, 10-1000).')
    rows = list(csv.reader(io.StringIO('\n'.join(body))))
    if len(rows) < 2:
        raise AdapterInputError('The pose CSV has no frames.')
    header = [h.strip().lower() for h in rows[0]]
    missing = [n for n in CORE if f'{n}_x' not in header or f'{n}_y' not in header]
    if missing:
        raise AdapterInputError('Pose CSV is missing landmark columns: ' + ', '.join(f'{n}_x/{n}_y' for n in missing[:4])
                                + ('...' if len(missing) > 4 else '') + '. Use the template.')
    norm = str(meta.get('coords', 'px')).lower().startswith('norm')
    w, h = _f(meta.get('frame_width')), _f(meta.get('frame_height'))
    if norm and not (w and h):
        raise AdapterInputError('Normalised coordinates need "# frame_width:" and "# frame_height:" lines (pixels).')
    n = len(rows) - 1
    xy = {k: np.full((n, 2), np.nan) for k in LANDMARKS}
    vis = {k: np.zeros(n) for k in LANDMARKS}
    ti = header.index('time_s') if 'time_s' in header else None
    t = np.arange(n) / fps
    for i, r in enumerate(rows[1:]):
        if ti is not None:
            tv = _f(r[ti]) if ti < len(r) else None
            if tv is not None:
                t[i] = tv
        for k in LANDMARKS:
            if f'{k}_x' not in header:
                continue
            x = _f(r[header.index(f'{k}_x')]) if header.index(f'{k}_x') < len(r) else None
            y = _f(r[header.index(f'{k}_y')]) if header.index(f'{k}_y') < len(r) else None
            if x is None or y is None:
                continue
            if norm:
                x, y = x * w, y * h
            xy[k][i] = (x, y)
            vi = header.index(f'{k}_v') if f'{k}_v' in header else None
            vis[k][i] = _f(r[vi]) if vi is not None and vi < len(r) and _f(r[vi]) is not None else 1.0
    if np.any(np.diff(t) <= 0):
        raise AdapterInputError('time_s must increase from frame to frame.')
    return {'fps': fps, 't': t, 'xy': xy, 'vis': vis, 'meta': meta, 'form': 'pose landmark CSV'}


def _model_path(name: str) -> Path:
    url, sha = MODELS[name]
    folder = Path(os.environ.get('ATLAS_POSE_MODEL_DIR') or (MODEL_DIR or Path.home() / '.atlas-models'))
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / Path(url).name.replace('.task', f'_{name}.task')
    if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == sha:
        return path
    import httpx
    try:
        data = httpx.get(url, timeout=120, follow_redirects=False).raise_for_status().content
    except Exception as exc:
        raise AdapterInputError(f'Could not download the pose model ({type(exc).__name__}). Upload a pose CSV instead.') from exc
    if hashlib.sha256(data).hexdigest() != sha:
        raise AdapterInputError('The downloaded pose model failed its SHA-256 check; nothing was analysed.')
    tmp = path.with_suffix('.part')
    tmp.write_bytes(data)
    tmp.replace(path)
    return path


def probe_video(path: Path) -> dict:
    try:
        import cv2
    except ImportError as exc:
        raise AdapterInputError('Video analysis needs OpenCV and MediaPipe on the server. Upload a pose CSV instead.') from exc
    cap = cv2.VideoCapture(str(path))
    try:
        if not cap.isOpened():
            raise AdapterInputError(f'{path.name} could not be opened as a video (codec not supported?). Try MP4 (H.264).')
        fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
        frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        ok, _ = cap.read()
    finally:
        cap.release()
    if not ok:
        raise AdapterInputError(f'{path.name} has no readable frames.')
    if not 10 <= fps <= 1000:
        raise AdapterInputError(f'{path.name} reports {fps:g} frames/s; expected 10-1000.')
    dur = frames / fps if frames else None
    if dur is not None and dur < 3:
        raise AdapterInputError(f'{path.name} is {dur:.1f} s long; at least 3 s of running (about 4 strides) are needed.')
    return {'fps': fps, 'frames': frames, 'width': w, 'height': h, 'duration_s': dur}


def video_landmarks(path: Path, *, model: str = 'full', max_seconds: float = 20.0, max_width: int = 960,
                    start_s: float = 0.0) -> dict:
    """MediaPipe Pose Landmarker (VIDEO mode) on up to ``max_seconds`` of the clip from ``start_s``. Pixel coordinates of the
    resized frame; time from the decoder's frame timestamps."""
    try:
        import cv2
        import mediapipe as mp
        from mediapipe.tasks import python as mp_python
        from mediapipe.tasks.python import vision
    except (ImportError, OSError) as exc:
        raise AdapterInputError('Video pose tracking is not available on this server (MediaPipe or a system library such '
                                f'as libEGL is missing: {type(exc).__name__}). Upload a pose landmark CSV instead.') from exc
    info = probe_video(path)
    try:
        opts = vision.PoseLandmarkerOptions(base_options=mp_python.BaseOptions(model_asset_path=str(_model_path(model))),
                                            running_mode=vision.RunningMode.VIDEO, num_poses=1,
                                            min_pose_detection_confidence=0.5, min_tracking_confidence=0.5)
    except OSError as exc:
        raise AdapterInputError('Video pose tracking could not start on this server (a system library such as libEGL '
                                'is missing). Upload a pose landmark CSV instead.') from exc
    cap = cv2.VideoCapture(str(path))
    if start_s > 0:
        if info.get('duration_s') and start_s >= info['duration_s'] - 3:
            cap.release()
            raise AdapterInputError(f'The clip is {info["duration_s"]:.1f} s long; start the analysis earlier than {start_s:g} s.')
        cap.set(cv2.CAP_PROP_POS_MSEC, start_s * 1000.0)
    xs, ts, vs = [], [], []
    scale = min(1.0, max_width / max(1, info['width']))
    detected = 0
    try:
        try:
            landmarker = vision.PoseLandmarker.create_from_options(opts)
        except (OSError, RuntimeError) as exc:
            raise AdapterInputError('Video pose tracking could not start on this server (a system library such as '
                                    'libEGL may be missing). Upload a pose landmark CSV instead.') from exc
        with landmarker as lm:
            i, last_ms = 0, -1
            while True:
                ok, frame = cap.read()
                if not ok:
                    break
                t_ms = cap.get(cv2.CAP_PROP_POS_MSEC)
                t_ms = int(round(t_ms)) if t_ms and t_ms > last_ms else int(round(start_s * 1000.0 + i * 1000.0 / info['fps']))
                if t_ms <= last_ms:
                    t_ms = last_ms + 1
                last_ms = t_ms
                if t_ms / 1000.0 < start_s:
                    continue
                if t_ms / 1000.0 > start_s + max_seconds:
                    break
                if scale < 1.0:
                    frame = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
                hh, ww = frame.shape[:2]
                img = mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
                res = lm.detect_for_video(img, t_ms)
                row = np.full((33, 3), np.nan)
                if res.pose_landmarks:
                    detected += 1
                    for j, p in enumerate(res.pose_landmarks[0][:33]):
                        row[j] = (p.x * ww, p.y * hh, p.visibility if p.visibility is not None else 1.0)
                xs.append(row)
                ts.append(t_ms / 1000.0)
                i += 1
    finally:
        cap.release()
    if not xs:
        raise AdapterInputError(f'No frames could be decoded from {path.name}.')
    arr = np.asarray(xs)
    xy = {k: arr[:, j, :2].copy() for k, j in LANDMARKS.items()}
    vis = {k: np.nan_to_num(arr[:, j, 2], nan=0.0) for k, j in LANDMARKS.items()}
    t = np.asarray(ts, float)
    return {'fps': info['fps'], 't': t, 'xy': xy, 'vis': vis, 'meta': {}, 'form': 'video (MediaPipe Pose)',
            'video': {**info, 'analysed_s': round(float(t[-1] - t[0]), 2) if len(t) > 1 else 0, 'analysed_frames': len(t),
                      'frames_with_pose': detected, 'model': f'pose_landmarker_{model} (MediaPipe Tasks)',
                      'model_sha256': MODELS[model][1], 'resized_width': int(round(info['width'] * scale))}}


def pose_to_csv(track: dict, extra_meta: dict | None = None) -> str:
    """The landmark tracks as a pose CSV (the same format the pose CSV input reads)."""
    lines = [f'# fps: {track["fps"]:g}', '# coords: px'] + [f'# {k}: {v}' for k, v in (extra_meta or {}).items()]
    cols = ['time_s'] + [f'{k}_{c}' for k in LANDMARKS for c in ('x', 'y', 'v')]
    lines.append(','.join(cols))
    for i, t in enumerate(track['t']):
        vals = [f'{t:.4f}']
        for k in LANDMARKS:
            x, y = track['xy'][k][i]
            vals += ['' if not np.isfinite(x) else f'{x:.1f}', '' if not np.isfinite(y) else f'{y:.1f}',
                     f'{track["vis"][k][i]:.2f}']
        lines.append(','.join(vals))
    return '\n'.join(lines) + '\n'


# ------------------------------------------------------------------ 2D gait analysis
def _clean(track: dict):
    """Visibility mask, short-gap interpolation (<= 0.15 s), resampling to a uniform clock, zero-lag low-pass."""
    from scipy.signal import butter, filtfilt
    t = track['t']
    fps = track['fps']
    n = len(t)
    tu = t[0] + np.arange(int(round((t[-1] - t[0]) * fps)) + 1) / fps if n > 1 else t
    out, valid = {}, np.ones(len(tu), bool)
    gap_max = max(1, int(round(0.15 * fps)))
    for k in LANDMARKS:
        xy = track['xy'][k].copy()
        bad = ~np.isfinite(xy).all(axis=1) | (track['vis'][k] < VIS_OK)
        xy[bad] = np.nan
        res = np.full((len(tu), 2), np.nan)
        ok = ~bad
        if ok.sum() >= 2:
            for c in range(2):
                res[:, c] = np.interp(tu, t[ok], xy[ok, c], left=np.nan, right=np.nan)
            # do not bridge long gaps
            src_ok = np.interp(tu, t, ok.astype(float)) > 0.999
            run, start = 0, None
            for i, g in enumerate(~src_ok):
                if g:
                    start = i if run == 0 else start
                    run += 1
                if (not g or i == len(tu) - 1) and run:
                    if run > gap_max:
                        res[start:start + run] = np.nan
                    run = 0
        out[k] = res
        if k in CORE:
            valid &= np.isfinite(res).all(axis=1)
    # longest valid stretch of the core landmarks
    best, cur, bs = (0, 0), 0, 0
    for i, v in enumerate(valid):
        if v:
            if cur == 0:
                bs = i
            cur += 1
            if cur > best[1] - best[0]:
                best = (bs, i + 1)
        else:
            cur = 0
    a, b = best
    if (b - a) / fps < 3.0:
        raise AdapterInputError(f'The runner is tracked for only {(b - a) / fps:.1f} s without interruption; at least 3 s '
                                '(side view, whole body in frame, one runner) are needed.')
    cutoff = min(8.0, 0.4 * fps)
    bb, aa = butter(2, cutoff / (fps / 2.0))
    seg = {}
    for k, v in out.items():
        s = v[a:b].copy()
        if np.isfinite(s).all() and len(s) > 12:
            s = np.column_stack([filtfilt(bb, aa, s[:, c]) for c in range(2)])
        seg[k] = s
    vis = {k: float(np.mean(track['vis'][k])) for k in LANDMARKS}
    return tu[a:b], seg, cutoff, vis


def _rolling(x, fps, q, half_s=0.6):
    """Percentile q of x in a window of +-half_s seconds around each frame (ignores NaN)."""
    h = max(1, int(round(half_s * fps)))
    xp = np.pad(np.asarray(x, float), h, mode='edge')
    win = np.lib.stride_tricks.sliding_window_view(xp, 2 * h + 1)
    return np.nanpercentile(win, q, axis=1)


def _local_ground(low_y, fps):
    """Ground level per frame: 98th percentile of the lowest foot point within +-0.6 s (about one stride), so a
    runner passing a still camera (ground line changes with depth) or a slowly tilting camera still works; on a
    treadmill with a still camera it equals the clip-wide level."""
    return _rolling(low_y, fps, 98)


def _ang(v, d):
    """Angle of 2D vectors from straight down, positive towards the direction of travel (degrees)."""
    return np.degrees(np.arctan2(d * v[:, 0], v[:, 1]))


def joint_series(seg: dict, d: int) -> dict:
    out = {}
    for s in ('left', 'right'):
        hip, knee, ank = seg[f'{s}_hip'], seg[f'{s}_knee'], seg[f'{s}_ankle']
        a, b = hip - knee, ank - knee
        cosang = np.sum(a * b, axis=1) / (np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1))
        out[f'knee_{s}'] = 180.0 - np.degrees(np.arccos(np.clip(cosang, -1, 1)))
        sh = (seg['left_shoulder'] + seg['right_shoulder']) / 2
        out[f'hip_{s}'] = _ang(knee - hip, d) - _ang(hip - sh, d)       # + flexion (knee ahead of trunk line)
        heel, toe = seg[f'{s}_heel'], seg[f'{s}_foot_index']
        out[f'foot_{s}'] = np.degrees(np.arctan2(-(toe[:, 1] - heel[:, 1]), d * (toe[:, 0] - heel[:, 0])))
    pel = (seg['left_hip'] + seg['right_hip']) / 2
    sh = (seg['left_shoulder'] + seg['right_shoulder']) / 2
    out['trunk'] = np.degrees(np.arctan2(d * (sh[:, 0] - pel[:, 0]), pel[:, 1] - sh[:, 1]))
    return out


def analyze_track(track: dict) -> dict:
    from scipy.signal import find_peaks
    fps = float(track['fps'])
    t, seg, cutoff, vis = _clean(track)
    face = seg['nose'][:, 0] - (seg['left_ear'][:, 0] + seg['right_ear'][:, 0]) / 2
    face = face[np.isfinite(face)]
    if len(face) > 10 and abs(np.median(face)) > 1:
        d = 1 if np.median(face) > 0 else -1
    else:
        foot = np.concatenate([seg[f'{s}_foot_index'][:, 0] - seg[f'{s}_heel'][:, 0] for s in ('left', 'right')])
        d = 1 if np.nanmedian(foot) > 0 else -1
    pel = (seg['left_hip'] + seg['right_hip']) / 2
    leg = np.nanmedian([np.linalg.norm(seg[f'{s}_hip'] - seg[f'{s}_knee'], axis=1)
                        + np.linalg.norm(seg[f'{s}_knee'] - seg[f'{s}_ankle'], axis=1) for s in ('left', 'right')])
    if not np.isfinite(leg) or leg < 20:
        raise AdapterInputError('The runner is too small in the frame (leg shorter than 20 px). Film closer, whole body in view.')
    leg_t = _rolling(np.nanmean([np.linalg.norm(seg[f'{s}_hip'] - seg[f'{s}_knee'], axis=1)
                                 + np.linalg.norm(seg[f'{s}_knee'] - seg[f'{s}_ankle'], axis=1) for s in ('left', 'right')], axis=0),
                     fps, 50)
    J = joint_series(seg, d)
    events, legs = {}, {}
    dist = max(2, int(0.4 * fps))
    for s in ('left', 'right'):
        heel = d * (seg[f'{s}_heel'][:, 0] - pel[:, 0]) / leg
        toe = d * (seg[f'{s}_foot_index'][:, 0] - pel[:, 0]) / leg
        cand, _ = find_peaks(heel, distance=dist, prominence=0.15)
        # Zeni et al. 2008 finds the most forward heel, which in running comes slightly BEFORE touchdown (the
        # swing leg retracts). Touchdown and toe-off are therefore set from foot height: the lowest foot point
        # (heel or toe) is on the ground when it is within 2 % of leg length of the ground level (the 98th
        # percentile of that point over the clip; static camera, level ground or treadmill).
        low_y = np.fmax(seg[f'{s}_heel'][:, 1], seg[f'{s}_foot_index'][:, 1])
        ground = _local_ground(low_y, fps)
        on = (ground - low_y) <= 0.02 * leg_t
        hs, to, zeni = [], [], 0
        for c in cand:
            end = min(len(on), c + max(2, int(0.35 * fps)))
            hit = np.where(on[c:end])[0]
            if not len(hit):
                # no foot-height contact (camera moving, runner changing depth): keep Zeni's frame as the
                # contact so cadence and angles stay available; contact time is not measured for this stride
                hs.append(int(c))
                zeni += 1
                continue
            h = c + int(hit[0])
            off = np.where(~on[h:])[0]
            hs.append(h)
            if len(off):
                to.append(h + int(off[0]))
        hs = np.asarray(sorted(set(hs)), int)
        to = np.asarray(to, int)
        strides = []
        for h0, h1 in zip(hs, hs[1:]):
            st = (h1 - h0) / fps
            if not 0.4 <= st <= 1.6:
                continue
            tos = [x for x in to if h0 < x < h1]
            toff = tos[0] if tos else None
            contact = (toff - h0) / fps if toff is not None else None
            if contact is not None and not 0.08 <= contact <= 0.75 * st:
                toff, contact = None, None
            stance = slice(h0, toff + 1) if toff is not None else slice(h0, h0 + max(2, int(0.3 * st * fps)))
            strides.append({'start': float(t[h0]), 'stride_s': st, 'contact_s': contact,
                            'knee_contact': float(J[f'knee_{s}'][h0]), 'knee_peak': float(np.max(J[f'knee_{s}'][stance])),
                            'hip_ext': float(-np.min(J[f'hip_{s}'][h0:h1 + 1])), 'foot': float(J[f'foot_{s}'][h0]),
                            'curve_knee': np.interp(np.linspace(h0, h1, 101), np.arange(len(t)), J[f'knee_{s}']).tolist(),
                            'curve_hip': np.interp(np.linspace(h0, h1, 101), np.arange(len(t)), J[f'hip_{s}']).tolist()})
        events[s] = [int(x) for x in hs]
        lv = float(np.mean([vis[f'{s}_{p}'] for p in ('hip', 'knee', 'ankle', 'heel', 'foot_index')]))
        legs[s] = {'strides': strides, 'visibility': lv, 'contacts': len(hs), 'toe_offs': len(to), 'zeni_contacts': zeni}
    usable = [s for s in ('left', 'right') if len(legs[s]['strides']) >= 3]
    if not usable:
        raise AdapterInputError('Fewer than 3 complete strides were found for either leg. Film at least 6-8 s of steady '
                                'running from the side, whole body in frame.')
    good = [s for s in usable if legs[s]['visibility'] >= VIS_LEG] or usable
    both = all(s in usable and legs[s]['visibility'] >= VIS_LEG for s in ('left', 'right'))
    allstr = [x for s in good for x in legs[s]['strides']]
    # steps: contacts of both legs in time order
    hs_all = sorted([(i, s) for s in ('left', 'right') for i in events[s]])
    steps = [((b - a) / fps, sb) for (a, sa), (b, sb) in zip(hs_all, hs_all[1:]) if sa != sb and 0.2 <= (b - a) / fps <= 0.8]
    step_t = _mean([x for x, _ in steps])
    cadence = 60.0 / step_t if step_t and both else 120.0 / _mean([x['stride_s'] for x in allstr])
    vo = []
    hs_idx = [i for i, _ in hs_all]
    for a, b in zip(hs_idx, hs_idx[1:]):
        if b - a >= 3:
            vo.append((np.max(pel[a:b, 1]) - np.min(pel[a:b, 1])) / leg * 100.0)
    contact_ok = fps >= MIN_FPS_CONTACT
    ct = _mean([x['contact_s'] for x in allstr]) if contact_ok else None
    stride_t = _mean([x['stride_s'] for x in allstr])
    knee_l = _mean([x['knee_peak'] for x in legs['left']['strides']])
    knee_r = _mean([x['knee_peak'] for x in legs['right']['strides']])
    st_l = _mean([x for x, s in steps if s == 'left'])
    st_r = _mean([x for x, s in steps if s == 'right'])
    foot = _mean([x['foot'] for x in allstr])
    v = {
        'gait.cadence_spm.pose2d': cadence, 'gait.stride_time_s.pose2d': stride_t,
        'gait.contact_time_ms.pose2d': ct * 1000.0 if ct else None,
        'gait.duty_factor_pct.pose2d': 100.0 * ct / stride_t if ct and stride_t else None,
        'gait.knee_flex_contact_deg.pose2d': _mean([x['knee_contact'] for x in allstr]),
        'gait.knee_flex_peak_deg.pose2d': _mean([x['knee_peak'] for x in allstr]),
        'gait.hip_ext_peak_deg.pose2d': _mean([x['hip_ext'] for x in allstr]),
        'gait.trunk_lean_deg.pose2d': float(np.mean(J['trunk'])),
        'gait.foot_angle_contact_deg.pose2d': foot,
        'gait.vertical_osc_pct_leg.pose2d': _mean(vo),
        'gait.step_time_si_pct.pose2d': si(st_l, st_r) if both else None,
        'gait.knee_flex_si_pct.pose2d': si(knee_l, knee_r) if both else None,
    }
    notes = []
    n_str = min(len(legs[s]['strides']) for s in good)
    quality = 'valid'
    reasons = []   # why quality is limited: 'fps' (contact time missing only), 'few_strides', 'implausible'
    if not contact_ok:
        quality = 'limited'
        reasons.append('fps')
        notes.append(f'Video at {fps:g} frames/s: ground contact time and duty factor need at least {MIN_FPS_CONTACT:g} '
                     'frames/s and are not reported. Film in 60 or 120 fps (slow-motion) mode for contact time.')
    if not both:
        far = [s for s in ('left', 'right') if s not in good or legs[s]['visibility'] < VIS_LEG]
        notes.append(f'The {", ".join(far)} leg is not tracked well enough (side view hides the far leg): '
                     'left/right symmetry is not computed; values come from the visible leg.')
    if n_str < 5:
        quality = 'limited'
        reasons.append('few_strides')
        notes.append(f'Only {n_str} complete strides per leg: values are less stable. Film 10-20 s of steady running.')
    implausible = []
    if v['gait.vertical_osc_pct_leg.pose2d'] is not None and v['gait.vertical_osc_pct_leg.pose2d'] > 25:
        implausible.append(f'pelvis moves {v["gait.vertical_osc_pct_leg.pose2d"]:.0f} % of leg length up and down per step')
    if v['gait.step_time_si_pct.pose2d'] is not None and abs(v['gait.step_time_si_pct.pose2d']) > 25:
        implausible.append(f'left and right step times differ by {abs(v["gait.step_time_si_pct.pose2d"]):.0f} %')
    if implausible:
        quality = 'limited'
        reasons.append('implausible')
        notes.append('Implausible values (' + '; '.join(implausible) + '): tracking may have jumped between people, or '
                     'the camera moved. Use footage with one runner, filmed from the side with a still camera.')
    zc = sum(legs[s]['zeni_contacts'] for s in good)
    if zc:
        notes.append(f'{zc} foot contact(s) could not be confirmed from foot height (moving camera or the runner changing '
                     'distance); they use the most-forward heel frame, a frame or two before touchdown, and have no '
                     'contact time.')
    curves = {}
    for s in ('left', 'right'):
        if legs[s]['strides']:
            curves[f'knee_{s}'] = np.mean([x['curve_knee'] for x in legs[s]['strides']], axis=0).round(2).tolist()
            curves[f'hip_{s}'] = np.mean([x['curve_hip'] for x in legs[s]['strides']], axis=0).round(2).tolist()
    detail = {'direction': 'right' if d > 0 else 'left', 'leg_length_px': round(float(leg), 1), 'fps': fps,
              'analysed_s': round(float(t[-1] - t[0]), 2), 'filter_hz': cutoff,
              'legs': {s: {'strides': len(legs[s]['strides']), 'contacts': legs[s]['contacts'],
                           'visibility': round(legs[s]['visibility'], 2),
                           'stride_rows': [{k: (round(val, 4) if isinstance(val, float) else val) for k, val in x.items()
                                            if not k.startswith('curve')} for x in legs[s]['strides'][:12]]}
                       for s in ('left', 'right')},
              'legs_used': good, 'symmetry': both, 'strike': strike_pattern(foot), 'curves': curves,
              'steps': len(steps), 'pelvis_y': [round(float(y), 1) for y in pel[:, 1][:: max(1, int(fps / 30))]],
              'knee_trace': [round(float(y), 1) for y in J[f'knee_{good[0]}'][:: max(1, int(fps / 30))]],
              'quality_reasons': reasons}
    return {'values': v, 'quality': quality, 'notes': notes, 'detail': detail}


# ------------------------------------------------------------------ lab 3D (Running Injury Clinic)
def parse_lab_json(text: str) -> dict:
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        raise AdapterInputError('The lab gait file is not valid JSON.') from exc
    dv = doc.get('dv_r') or (doc.get('descriptive_variables') or {}).get('running')
    if not isinstance(dv, dict) or not isinstance(dv.get('left'), dict) or not isinstance(dv.get('right'), dict):
        raise AdapterInputError('The lab gait JSON has no running descriptive variables (dv_r with left and right).')
    L, R = dv['left'], dv['right']

    def both(key, fn=lambda x: x):
        a, b = _f(L.get(key)), _f(R.get(key))
        return (fn(a) if a is not None else None), (fn(b) if b is not None else None)

    sr_l, sr_r = both('STRIDE_RATE')                     # strides per minute
    sl_l, sl_r = both('STRIDE_LENGTH')
    ct_l, ct_r = both('STANCE_TIME', lambda x: x * 1000.0)
    sw_l, sw_r = both('SWING_TIME', lambda x: x * 1000.0)
    kf_l, kf_r = both('KNEE_FLEX_PEAK_ANGLE', lambda x: -x)     # the RIC code stores -max(stance knee flexion)
    he_l, he_r = both('HIP_EXT_PEAK_ANGLE', lambda x: -x)
    fa_l, fa_r = both('FOOT_ANG_at_HS')
    vo_l, vo_r = both('VERTICAL_OSCILLATION')
    pd_l, pd_r = both('PELVIS_PEAK_DROP_ANGLE')
    ha_l, ha_r = both('HIP_ADD_PEAK_ANGLE')
    ct = _mean([ct_l, ct_r])
    sw = _mean([sw_l, sw_r])
    v = {
        'gait.cadence_spm.mocap3d': 2 * _mean([sr_l, sr_r]) if _mean([sr_l, sr_r]) else None,
        'gait.stride_length_m.mocap3d': _mean([sl_l, sl_r]),
        'gait.contact_time_ms.mocap3d': ct,
        'gait.duty_factor_pct.mocap3d': 100.0 * ct / (ct + sw) if ct and sw else None,
        'gait.knee_flex_peak_deg.mocap3d': _mean([kf_l, kf_r]),
        'gait.hip_ext_peak_deg.mocap3d': _mean([he_l, he_r]),
        'gait.foot_angle_contact_deg.mocap3d': _mean([fa_l, fa_r]),
        'gait.vertical_osc_mm.mocap3d': _mean([vo_l, vo_r]),
        'gait.hip_add_peak_deg.mocap3d': _mean([ha_l, ha_r]),
        'gait.contact_si_pct.mocap3d': si(ct_l, ct_r),
        'gait.knee_flex_si_pct.mocap3d': si(kf_l, kf_r),
    }
    lr = {'Stride rate (strides/min)': (sr_l, sr_r), 'Stride length (m)': (sl_l, sl_r), 'Contact time (ms)': (ct_l, ct_r),
          'Swing time (ms)': (sw_l, sw_r), 'Peak knee flexion in stance (deg)': (kf_l, kf_r),
          'Peak hip extension (deg)': (he_l, he_r), 'Foot angle at touchdown (deg)': (fa_l, fa_r),
          'Vertical oscillation (mm)': (vo_l, vo_r), 'Peak pelvic drop (deg, as published; not compared)': (pd_l, pd_r),
          'Peak hip adduction (deg)': (ha_l, ha_r)}
    meta = doc.get('atlas_meta') or {}
    return {'values': v, 'left_right': lr, 'meta': meta, 'hz': _f(doc.get('hz_r')),
            'speed_m_s': _f(meta.get('speed_m_s')), 'strike': strike_pattern(v['gait.foot_angle_contact_deg.mocap3d'])}


# ------------------------------------------------------------------ adapter
# Running-form reference from the literature. There is no single ideal running technique (Moore 2016): these are
# typical values of trained runners and the direction of the published associations, never a target or a diagnosis.
REF_SOURCES = {
    'folland': ('Folland JP, Allen SJ, Black MI, Handsaker JC, Forrester SE. Running technique is an important component '
                'of running economy and performance. Med Sci Sports Exerc 2017;49(7):1412-1423.',
                'https://pmc.ncbi.nlm.nih.gov/articles/PMC5473370/'),
    'moore': ('Moore IS. Is there an economical running technique? A review of modifiable biomechanical factors '
              'affecting running economy. Sports Med 2016;46(6):793-807.', 'https://pmc.ncbi.nlm.nih.gov/articles/PMC4887549/'),
    'heiderscheit': ('Heiderscheit BC, Chumanov ES, Michalski MP, Wille CM, Ryan MB. Effects of step rate manipulation on '
                     'joint mechanics during running. Med Sci Sports Exerc 2011;43(2):296-302.',
                     'https://pmc.ncbi.nlm.nih.gov/articles/PMC3022995/'),
    'souza': ('Souza RB. An evidence-based videotaped running biomechanics analysis. Phys Med Rehabil Clin N Am '
              '2016;27(1):217-236.', 'https://pubmed.ncbi.nlm.nih.gov/26616185/'),
}
FOLLAND_COHORT = '97 trained runners (distance runners, 10-12 km/h treadmill, 3D motion capture)'
LITERATURE = {   # metric key -> (mean, SD or None, cohort, what the research says, sources)
    'cadence_spm': (166.8, 10.7, FOLLAND_COHORT + '; 83.4 +- 5.4 strides/min x 2',
                    'Higher step rate went with lower energy cost (r = -0.32). Raising step rate 5-10 % above a runner\'s '
                    'own preferred rate lowered knee and hip loading (preferred 172.6 +- 8.8 steps/min, 45 recreational '
                    'runners). Trained runners already run within about 3 % of their most economical rate.',
                    ('folland', 'heiderscheit', 'moore')),
    'contact_time_ms': (246.0, 22.0, FOLLAND_COHORT,
                        'Shorter contact went with faster season-best times (r = -0.35) but not with energy cost; across '
                        'studies the link with economy is equivocal.', ('folland', 'moore')),
    'duty_factor_pct': (34.0, 3.0, FOLLAND_COHORT, 'A lower duty factor went with faster times (r = -0.28).', ('folland',)),
    'knee_flex_peak_deg': (40.1, 5.8, FOLLAND_COHORT,
                           'A more extended knee in contact went with lower energy cost (r = -0.53). Clinical video '
                           'guidance says peak knee flexion normally approaches about 45 deg and much less may mean less '
                           'shock absorption. The two pull in opposite directions: there is no single best value.',
                           ('folland', 'souza')),
    'trunk_lean_deg': (10.3, 3.7, FOLLAND_COHORT + ' (trunk segment vs vertical)',
                       'A more upright trunk went with faster times (r = 0.24); other studies disagree, so the evidence '
                       'is conflicting.', ('folland', 'moore')),
    'foot_angle_contact_deg': (8.9, 9.4, FOLLAND_COHORT,
                               'Not related to energy cost; foot strike pattern has a negligible effect on economy, and '
                               'habitual rearfoot strikers may lose economy by switching.', ('folland', 'moore')),
    'vertical_osc_pct_leg': (None, None, FOLLAND_COHORT + ': 4.6 +- 0.7 % of body height during contact (a different '
                             'measure, so no number is compared here)',
                             'Less vertical oscillation was the strongest technique predictor of lower energy cost '
                             '(r = 0.53); a review agrees that reducing it should be encouraged.', ('folland', 'moore')),
    'hip_ext_peak_deg': (None, None, 'no normal range published',
                         'The optimal amount of hip extension "remains elusive" and may vary by runner.', ('souza',)),
}
REF_Z = 2.0   # reference-footage flag: more than 2 SD from the reference clips' mean
# Smallest SD used for the reference footage: about the repeat precision of 2D video measures (one frame at 60 fps,
# a few degrees of marker-less joint angle), so near-identical reference clips do not flag tiny differences.
REF_MIN_SD = {'cadence_spm': 2.0, 'stride_time_s': 0.01, 'contact_time_ms': 15.0, 'duty_factor_pct': 2.0,
              'knee_flex_contact_deg': 3.0, 'knee_flex_peak_deg': 3.0, 'hip_ext_peak_deg': 3.0, 'trunk_lean_deg': 2.0,
              'foot_angle_contact_deg': 3.0, 'vertical_osc_pct_leg': 1.0, 'step_time_si_pct': 4.0, 'knee_flex_si_pct': 4.0}


def lit_position(value, mean, sd):
    if value is None or mean is None or not sd:
        return 'not compared'
    z = (value - mean) / sd
    if abs(z) <= 1:
        return 'within 1 SD of the cohort'
    side = 'above' if z > 0 else 'below'
    return f'{"1-2" if abs(z) <= 2 else "more than 2"} SD {side} the cohort'


class GaitAdapter(Adapter):
    pipeline_id, module_id, name = 'P03', 'gait', 'Gait / running'
    engine_version = ENGINE_VERSION
    reference_footage = True     # shelves with role 'reference' build a footage reference profile
    metrics = METRICS
    suffixes = VIDEO_SUFFIXES + ('.csv', '.txt', '.json')
    max_upload_mb = 200
    intake_note = ('Side-view running video (MP4/MOV/AVI/M4V/WEBM, one runner, whole body in frame, 6-20 s of steady running), '
                   'or a pose landmark CSV (template), or a lab gait JSON (Running Injury Clinic format).')
    settings = [
        {'id': 'protocol', 'label': 'Running condition', 'type': 'text', 'default': 'treadmill_easy_run',
         'help': 'Only sessions with the same condition are compared (surface, speed band, shoes). Example: treadmill_12kmh.'},
        {'id': 'pose_model', 'label': 'Pose model (video)', 'type': 'select', 'default': 'full',
         'options': [{'value': 'full', 'label': 'MediaPipe Pose full (more accurate)'},
                     {'value': 'lite', 'label': 'MediaPipe Pose lite (faster)'}],
         'help': 'Only used for video. Changing it makes a new report revision.'},
        {'id': 'start_s', 'label': 'Start of the analysed part (s)', 'type': 'number', 'default': 0, 'min': 0, 'max': 3600,
         'step': 1, 'help': 'Skip a lead-in (getting on the treadmill, speeding up). Use the same rule for every session.'},
        {'id': 'max_seconds', 'label': 'Video seconds analysed', 'type': 'number', 'default': 20, 'min': 4, 'max': 60, 'step': 1,
         'help': 'From the start above. Longer parts take longer: about 0.5-1 s of compute per video second on the '
                 'preview server (full model, frames scaled to 960 px).'},
    ]
    default_params = {'protocol': 'treadmill_easy_run', 'pose_model': 'full', 'max_seconds': 20, 'start_s': 0}
    limitations = [
        'Video values are 2D projections from one side camera: joint angles change with camera height and angle, and '
        'the far leg is partly hidden. Film every session the same way (camera at hip height, perpendicular to the '
        'running direction, 3-5 m away, same speed and shoes) so sessions stay comparable.',
        'Foot contact and toe-off come from body landmarks (heel position and toe height), not a force plate; '
        'they can be off by a frame or two, so contact time is an estimate. Keep the camera still (a runner passing a still camera is fine).',
        'The video is not calibrated, so distances are given relative to leg length (no centimetres). Lab 3D values '
        '(motion capture) are calibrated; they have their own metric IDs and are never pooled with video values.',
        'Running speed changes cadence, contact time and joint angles. Compare sessions run at a similar speed.',
        'Gait metrics describe movement; they do not diagnose an injury or predict one.',
    ]
    method_html = ('<p class="note">2D markerless method (video and pose CSV)'
                   + esc(__doc__.split('2D markerless method (forms 1-2)')[1].rstrip()).replace('\n', '<br>') + '</p>'
                   '<p class="note">Lab 3D values (Running Injury Clinic format) are the descriptive variables computed by '
                   'the dataset\'s own published MATLAB code from marker data; Atlas only converts signs and units.</p>')

    # ---- intake
    def inspect(self, folder: Path, names: list[str]) -> dict:
        name = self._pick(names)
        if name.lower().endswith(VIDEO_SUFFIXES):
            return {'form': 'video', 'file': name, **probe_video(folder / name)}   # cheap check; pose runs with the job
        return self.analyze(folder, names, self.clean_params({}))['source']

    def _pick(self, names):
        ok = sorted(n for n in names if n.lower().endswith(self.suffixes))
        vids = [n for n in ok if n.lower().endswith(VIDEO_SUFFIXES)]
        if not ok:
            raise AdapterInputError(self.intake_note)
        return (vids or ok)[0]

    def metrics_for(self, analyses):
        forms = {a['source'].get('method') for a in analyses}
        return [m for m in METRICS if m.metric_id.rsplit('.', 1)[1] in forms] or POSE_METRICS

    def trend_metrics(self, metrics):
        want = ('cadence_spm', 'contact_time_ms', 'knee_flex_peak_deg', 'vertical_osc')
        return [m.metric_id for w in want for m in metrics if f'.{w}' in m.metric_id][:4]

    def analyze(self, folder: Path, names: list[str], params: dict) -> dict:
        name = self._pick(names)
        path = folder / name
        low = name.lower()
        if low.endswith('.json'):
            lab = parse_lab_json(path.read_text(encoding='utf-8', errors='replace'))
            meta = lab['meta']
            sess = {'session_id': meta.get('session_id') or name, 'date': meta.get('date'), 'quality': 'valid',
                    'values': lab['values'], 'detail': {'speed_m_s': lab['speed_m_s'], 'strike': lab['strike']}}
            return {'engine_version': ENGINE_VERSION, 'params': params, 'sessions': [sess],
                    'source': {'form': 'lab 3D motion capture (descriptive variables)', 'method': 'mocap3d', 'file': name,
                               'meta': meta, 'synthetic': False},
                    'detail': {'lab': lab}, 'notes': []}
        if low.endswith(VIDEO_SUFFIXES):
            track = self._video_track(path, params)
        else:
            track = parse_pose_csv(path.read_text(encoding='utf-8', errors='replace'))
        res = analyze_track(track)
        meta = track.get('meta') or {}
        speed = _f(meta.get('speed_kmh'))
        res['detail']['speed_kmh'] = speed
        sess = {'session_id': meta.get('session_id') or name, 'date': meta.get('test_date'), 'quality': res['quality'],
                'values': res['values'], 'detail': {'speed_kmh': speed, 'strike': res['detail']['strike'],
                                                    'curves': res['detail']['curves']}}
        synthetic = str(meta.get('synthetic', '')).lower() == 'true'
        return {'engine_version': ENGINE_VERSION, 'params': params, 'sessions': [sess],
                'source': {'form': track['form'], 'method': 'pose2d', 'file': name, 'meta': meta, 'synthetic': synthetic,
                           'video': track.get('video')},
                'detail': res['detail'], 'notes': res['notes']}

    def _video_track(self, path: Path, params: dict) -> dict:
        """Pose tracking is the slow step: cache the landmarks next to the video, keyed by file hash + settings."""
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        key = hashlib.sha256(f'{digest}|{params["pose_model"]}|{float(params["max_seconds"]):g}|{float(params.get("start_s") or 0):g}|'
                             f'{ENGINE_VERSION}'.encode()).hexdigest()[:16]
        cache = path.with_name(f'.pose-{key}.json')
        if cache.is_file():
            c = json.loads(cache.read_text())
            return {'fps': c['fps'], 't': np.asarray(c['t']), 'xy': {k: np.asarray(v, float) for k, v in c['xy'].items()},
                    'vis': {k: np.asarray(v, float) for k, v in c['vis'].items()}, 'meta': {}, 'form': c['form'], 'video': c['video']}
        tr = video_landmarks(path, model=params['pose_model'], max_seconds=float(params['max_seconds']),
                             start_s=float(params.get('start_s') or 0))
        enc = {'fps': tr['fps'], 't': tr['t'].tolist(), 'xy': {k: np.where(np.isfinite(v), v, None).tolist() for k, v in tr['xy'].items()},
               'vis': {k: v.tolist() for k, v in tr['vis'].items()}, 'form': tr['form'], 'video': tr['video']}
        tmp = cache.with_suffix('.part')
        tmp.write_text(json.dumps(enc))
        tmp.replace(cache)
        return tr

    # ---- report
    def protocol_label(self, params):
        return str(params.get('protocol', ''))

    def report_settings(self, a):
        if (a.get('source') or {}).get('video'):
            return self.settings
        return [f for f in self.settings if f['id'] not in ('pose_model', 'start_s', 'max_seconds')]

    def qc_rows(self, a):
        s, d = a['source'], a['detail']
        meta = s.get('meta') or {}
        if s.get('method') == 'mocap3d':
            lab = d['lab']
            return [('File', s['file']), ('Input form', s['form']), ('Capture rate', f'{num(lab["hz"])} Hz' if lab['hz'] else '-'),
                    ('Treadmill speed', f'{num(lab["speed_m_s"])} m/s ({num((lab["speed_m_s"] or 0) * 3.6)} km/h)' if lab['speed_m_s'] else 'not given'),
                    ('Collection date', meta.get('date') or '-'), ('Strike pattern (foot angle)', lab['strike'] or '-')]
        rows = [('File', s['file']), ('Input form', s['form']), ('Synthetic', 'yes' if s.get('synthetic') else 'no')]
        v = s.get('video')
        if v:
            rows += [('Video', f'{v["width"]} x {v["height"]} px, {num(v["fps"])} frames/s, {num(v["duration_s"])} s'),
                     ('Analysed', f'{v["analysed_frames"]} frames ({num(v["analysed_s"])} s), pose found in {v["frames_with_pose"]}'),
                     ('Pose model', f'{v["model"]}, SHA-256 {v["model_sha256"][:12]}...')]
        rows += [('Frame rate', f'{num(d["fps"])} frames/s'), ('Tracked without interruption', f'{num(d["analysed_s"])} s'),
                 ('Running direction', d['direction']), ('Leg length in image', f'{num(d["leg_length_px"])} px'),
                 ('Low-pass filter', f'{num(d["filter_hz"])} Hz, 2nd order, zero lag'),
                 ('Strides found (left / right)', f'{d["legs"]["left"]["strides"]} / {d["legs"]["right"]["strides"]}'),
                 ('Landmark visibility (left / right leg)', f'{d["legs"]["left"]["visibility"]:.2f} / {d["legs"]["right"]["visibility"]:.2f}'),
                 ('Values from', ' and '.join(d['legs_used']) + ' leg'), ('Left/right symmetry', 'computed' if d['symmetry'] else 'not computed'),
                 ('Declared speed', f'{num(d.get("speed_kmh"))} km/h' if d.get('speed_kmh') else 'not declared'),
                 ('Strike pattern (approximate)', d['strike'] or '-')]
        return rows

    def values_html(self, a):
        s, d = a['source'], a['detail']
        sess = a['sessions'][0]
        rows = [[esc(m.label), f'{num(sess["values"].get(m.metric_id))} {esc(m.unit)}' if sess['values'].get(m.metric_id) is not None
                 else 'not available'] for m in METRICS if m.metric_id in sess['values']]
        out = render.table(['Metric', 'Value'], rows)
        if s.get('method') == 'mocap3d':
            lr = d['lab']['left_right']
            out += render.table(['Variable (dataset pipeline)', 'Left', 'Right'],
                                [[esc(k), num(l), num(r)] for k, (l, r) in lr.items()])
            out += ('<p class="note">Values computed by the dataset\'s published MATLAB code (Running Injury Clinic, MIT '
                    'licence) from 3D marker data at the lab; Atlas reads them, converts strides/min to steps/min and '
                    'flips the published sign of peak knee flexion and hip extension so flexion and extension are positive.</p>')
            return out
        curves = d.get('curves') or {}
        for joint, title in (('knee', 'Knee flexion over the gait cycle'), ('hip', 'Hip flexion (+) / extension (-) over the gait cycle')):
            series = [{'points': list(enumerate(curves[f'{joint}_{s}'])), 'label': f'{s} leg', 'color': c}
                      for s, c in (('left', '#7fb2ff'), ('right', '#ffb36b')) if f'{joint}_{s}' in curves]
            if series:
                out += render.multi_line_svg(series, title=title, x_label='Gait cycle (% from foot contact)', y_label='deg')
        out += ('<p class="note">Mean curve per leg, each stride time-normalised from foot contact (0 %) to the next contact '
                'of the same foot (100 %). Blue = left, orange = right.</p>')
        tr = d.get('knee_trace') or []
        if tr:
            out += render.line_svg([(i / 30.0, y) for i, y in enumerate(tr)], title='Knee flexion over time (tracked leg)',
                                   x_label='Time (s)', y_label='Knee flexion (deg)')
        rows = []
        for side in ('left', 'right'):
            for x in d['legs'][side]['stride_rows']:
                rows.append([side, num(x['start']), num(x['stride_s']), num(x['contact_s'] * 1000) if x.get('contact_s') else '-',
                             num(x['knee_contact']), num(x['knee_peak']), num(x['hip_ext']), num(x['foot'])])
        out += render.table(['Leg', 'Contact at (s)', 'Stride (s)', 'Contact (ms)', 'Knee at contact', 'Knee peak', 'Hip ext.', 'Foot angle'], rows)
        return out

    # ---- reference: literature ranges and the coach's reference footage
    def reference_html(self, ctx):
        test = ctx['analysis']['sessions'][0]
        method = ctx['analysis']['source'].get('method')
        vals = test['values']
        out = ['<h3>Comparison with the running-form reference</h3>',
               '<p class="note">There is no single ideal running technique: published studies link some technique '
               'variables to running economy or performance, mostly as weak to moderate correlations, and some '
               'findings conflict (Moore 2016). This section shows where the session sits next to (a) published values '
               'of trained runners and (b) the reference footage in this workspace. It is a reference for coaching '
               'conversations, not a target and not a diagnosis.</p>',
               '<h4>(a) Published reference</h4>']
        rows, used = [], set()
        for m in METRICS:
            if not m.metric_id.endswith('.' + str(method)):
                continue
            key = m.metric_id.split('.')[1]
            if key not in LITERATURE:
                continue
            mean, sd, cohort, says, src = LITERATURE[key]
            v = vals.get(m.metric_id)
            used.update(src)
            ref = f'{num(mean)} +- {num(sd)} {esc(m.unit)}' if mean is not None else '-'
            rows.append([esc(m.label), f'{num(v)} {esc(m.unit)}' if v is not None else 'not available', ref,
                         esc(lit_position(v, mean, sd)) if v is not None else '-', esc(cohort), esc(says),
                         ', '.join(esc(x.title()) for x in src)])
        out.append(render.table(['Metric', 'This session', 'Published mean +- SD', 'Position', 'Reference group',
                                 'What the research says', 'Source'], rows))
        if method == 'pose2d':
            out.append('<p class="note">The published values were measured in 3D in a lab at 10-12 km/h; values from one '
                       'side camera are 2D and change with speed, camera angle and definition, so treat the comparison '
                       'as orientation only.</p>')
        out.append('<ul>' + ''.join(f'<li>{esc(REF_SOURCES[k][0])} <a href="{esc(REF_SOURCES[k][1])}">{esc(REF_SOURCES[k][1])}</a></li>'
                                     for k in ('folland', 'moore', 'heiderscheit', 'souza') if k in used) + '</ul>')
        refs = [r for r in ctx.get('reference_sessions') or [] if not r.get('error')]
        same = [r for r in refs if r.get('method') == method]
        failed = [r for r in ctx.get('reference_sessions') or [] if r.get('error')]
        out.append('<h4>(b) Reference footage in this workspace</h4>')
        if not same:
            out.append('<p class="note">No usable reference footage for this input type yet. Add a Reference shelf under '
                       'any athlete and upload a side-view clip of a runner whose form you consider a model (same camera '
                       'set-up and a similar speed as your athletes\' videos).</p>')
        else:
            protos = sorted({r['protocol'] for r in same})
            synth = [r for r in same if r.get('synthetic')]
            out.append(f'<p class="note">{len(same)} reference clip(s): ' + ', '.join(esc(r['label']) for r in same)
                       + f'. Conditions: {esc(", ".join(protos))}.'
                       + (f' {len(synth)} of them are SYNTHETIC (generated, not a real runner).' if synth else '')
                       + (' The test condition differs from the reference: speed and surface alone change these values.'
                          if (ctx.get('shelf') or {}).get('protocol') not in (None, *protos) else '') + '</p>')
            rows = []
            for m in METRICS:
                if not m.metric_id.endswith('.' + str(method)):
                    continue
                xs = [r['values'].get(m.metric_id) for r in same if r['values'].get(m.metric_id) is not None]
                v = vals.get(m.metric_id)
                if not xs and v is None:
                    continue
                mu = float(np.mean(xs)) if xs else None
                sd = float(np.std(xs, ddof=1)) if len(xs) >= 2 else None
                sd_used = max(sd, REF_MIN_SD.get(m.metric_id.split('.')[1], 0.0)) if sd is not None else None
                z = (v - mu) / sd_used if v is not None and mu is not None and sd_used else None
                flag = ('outside the reference range' if z is not None and abs(z) > REF_Z else
                        'within the reference range' if z is not None else
                        'needs 2 or more reference clips' if v is not None and len(xs) < 2 else 'not available')
                rows.append([esc(m.label), f'{num(v)} {esc(m.unit)}' if v is not None else 'not available',
                             f'{num(mu)}' + (f' +- {num(sd)}' if sd else '') + f' {esc(m.unit)}' if mu is not None else '-',
                             str(len(xs)), num(z) if z is not None else '-', esc(flag)])
            out.append(render.table(['Metric', 'This session', 'Reference clips mean +- SD', 'Clips', 'z', 'Position'], rows))
            out.append(f'<p class="note">z = (session - reference mean) / SD between reference clips; "outside" means '
                       f'more than {REF_Z:g} SD away. The SD is never taken smaller than the repeat precision of video '
                       'measures (cadence 2 steps/min, contact 15 ms, angles 2-3 deg, symmetry 4 %), so near-identical '
                       'reference clips do not flag tiny differences. With few reference clips the SD is uncertain.</p>')
            curves = (test.get('detail') or {}).get('curves') or ctx['analysis']['detail'].get('curves') or {}
            for joint, title in (('knee', 'Knee flexion'), ('hip', 'Hip flexion / extension')):
                tc = [curves[f'{joint}_{s}'] for s in ('left', 'right') if f'{joint}_{s}' in curves]
                rc = []
                for r in same:
                    c = (r.get('detail') or {}).get('curves') or {}
                    legs = [c[f'{joint}_{s}'] for s in ('left', 'right') if f'{joint}_{s}' in c]
                    if legs:
                        rc.append(np.mean(np.asarray(legs, float), axis=0))
                if not tc or not rc:
                    continue
                t_mean = np.mean(np.asarray(tc, float), axis=0).round(2)
                arr = np.asarray(rc, float)
                mu = arr.mean(axis=0).round(2)
                band = None
                if len(rc) >= 2:
                    sd = arr.std(axis=0, ddof=1)
                    band = (list(enumerate((mu - sd).round(2))), list(enumerate((mu + sd).round(2))))
                out.append(render.multi_line_svg(
                    [{'points': list(enumerate(mu)), 'label': f'reference mean ({len(rc)} clip(s))', 'color': '#8fe3b0'},
                     {'points': list(enumerate(t_mean)), 'label': 'this session', 'color': '#ff8a9a'}],
                    title=f'{title}: this session vs reference footage (mean of both legs)',
                    x_label='Gait cycle (% from foot contact)', y_label='deg', band=band))
        if failed:
            out.append('<p class="note">Reference clips not used: ' + '; '.join(f'{esc(r["label"])} ({esc(r["error"])})'
                                                                              for r in failed) + '</p>')
        return ''.join(out)

    def render(self, ctx):
        from .adapter_base import render_generic
        html = render_generic(self, ctx)
        if ctx['analysis']['source'].get('method') in ('pose2d', 'mocap3d'):
            html = html.replace('<h2>5. ', self.reference_html(ctx) + '<h2>5. ', 1)
        if ctx['mode'] != 'comparison':
            return html
        test = ctx['analysis']['sessions'][0].get('detail', {}).get('curves') or {}
        hist = [s.get('detail', {}).get('curves') or {} for s in ctx.get('history_sessions') or []]
        extra = []
        for joint, title in (('knee', 'Knee flexion'), ('hip', 'Hip flexion / extension')):
            for side in ('left', 'right'):
                k = f'{joint}_{side}'
                base = [h[k] for h in hist if k in h]
                if len(base) < 2 or k not in test:
                    continue
                arr = np.asarray(base, float)
                mu, sd = arr.mean(axis=0), arr.std(axis=0, ddof=1)
                extra.append(render.multi_line_svg(
                    [{'points': list(enumerate(mu.round(2))), 'label': f'baseline mean ({len(base)} sessions)', 'color': '#7fb2ff'},
                     {'points': list(enumerate(test[k])), 'label': 'test', 'color': '#ff8a9a'}],
                    title=f'{title}, {side} leg: test vs baseline', x_label='Gait cycle (% from foot contact)', y_label='deg',
                    band=(list(enumerate((mu - sd).round(2))), list(enumerate((mu + sd).round(2))))))
        speeds = [(s.get('detail') or {}).get('speed_kmh') for s in ctx.get('history_sessions') or []]
        tspeed = (ctx['analysis']['sessions'][0].get('detail') or {}).get('speed_kmh')
        note = ''
        if tspeed and any(speeds):
            bs = [x for x in speeds if x]
            note = (f'<p class="note">Declared speed: test {num(tspeed)} km/h, baseline {num(min(bs))}-{num(max(bs))} km/h.'
                    + (' The test speed is more than 1 km/h from the baseline mean: speed alone changes these values.'
                       if abs(tspeed - float(np.mean(bs))) > 1.0 else '') + '</p>')
        lab_speeds = [((s.get('detail') or {}).get('speed_m_s')) for s in ctx.get('history_sessions') or []]
        t_ms = (ctx['analysis']['sessions'][0].get('detail') or {}).get('speed_m_s')
        if t_ms and any(lab_speeds):
            bs = [x for x in lab_speeds if x]
            note += (f'<p class="note">Treadmill speed: test {num(t_ms)} m/s, baseline {num(min(bs))}-{num(max(bs))} m/s.'
                     + (' The test differs from the baseline mean by more than 0.3 m/s: speed alone changes these values.'
                        if abs(t_ms - float(np.mean(bs))) > 0.3 else '') + '</p>')
        if not extra and not note:
            return html
        block = ('<h3>Gait cycle: test against the personal baseline</h3>' + note + ''.join(extra)
                 + ('<p class="note">Blue line = mean of the baseline sessions\' mean curves; shaded = ±1 SD between sessions; '
                    'red = test session.</p>' if extra else ''))
        return html.replace('<h3>Statistical method</h3>', block + '<h3>Statistical method</h3>', 1)


ADAPTER = GaitAdapter()
