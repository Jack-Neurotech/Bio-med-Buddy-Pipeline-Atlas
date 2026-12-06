"""Shared intake for P04 Endurance and performance (strength, sprint, endurance).

Every P04 shelf holds one session typed into the Atlas entry form (owner decision 2026-12-05: no CSV logs or
templates in P04, only direct inputs). The form stores the inputs as a small JSON entry. Endurance and sprint
sessions also need one side-view video of the athlete running, analysed with the P03 gait engine (MediaPipe Pose,
2D). The pose landmark CSV a video produces is accepted in place of the video only for SYNTHETIC test athletes and
data imports; the app never asks a coach for a CSV.

Entry JSON: {"atlas_entry": "p04.<part>/1", "date": "YYYY-MM-DD", ...part fields..., "synthetic": false}
"""
from __future__ import annotations

import datetime as _dt
import json
import math
from pathlib import Path

from . import gait
from .adapter_base import AdapterInputError

ENTRY_SUFFIXES = ('.json',)


def is_pose_csv(text: str) -> bool:
    head = '\n'.join(text.splitlines()[:40]).lower()
    return 'left_hip_x' in head and 'time_s' in head


def num(v, label, lo=None, hi=None, required=False):
    """A finite number inside [lo, hi], or None when empty and optional."""
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            raise AdapterInputError(f'{label} is required.')
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise AdapterInputError(f'{label} must be a number; got {str(v)[:20]!r}.') from None
    if not math.isfinite(x):
        raise AdapterInputError(f'{label} must be a finite number.')
    if (lo is not None and x < lo) or (hi is not None and x > hi):
        raise AdapterInputError(f'{label} must be between {lo:g} and {hi:g}; got {x:g}.')
    return x


def date(v, label='date'):
    if v in (None, ''):
        return None
    try:
        return _dt.date.fromisoformat(str(v).strip()[:10]).isoformat()
    except ValueError:
        raise AdapterInputError(f'{label} must be a date like 2026-12-01; got {str(v)[:20]!r}.') from None


def truthy(v) -> bool:
    return str(v).strip().lower() in ('true', '1', 'yes')


def split_files(folder: Path, names: list[str]):
    """-> (entry file name or None, video/pose file name or None). One of each at most."""
    entries, videos = [], []
    for n in sorted(names):
        low = n.lower()
        if low.endswith(gait.VIDEO_SUFFIXES):
            videos.append(n)
        elif low.endswith(ENTRY_SUFFIXES):
            entries.append(n)
        elif low.endswith(('.csv', '.txt')):
            text = (folder / n).read_text(encoding='utf-8', errors='replace') if (folder / n).is_file() else ''
            if not is_pose_csv(text):
                raise AdapterInputError(f'{n}: P04 takes no CSV data files. Use "+ Enter baseline session" or '
                                        '"+ Enter testing session" and type the values in.')
            videos.append(n)
    if len(entries) > 1:
        raise AdapterInputError(f'One session per shelf (found {len(entries)}: {", ".join(entries)}).')
    if len(videos) > 1:
        raise AdapterInputError(f'One video per shelf (found {len(videos)}).')
    return (entries[0] if entries else None), (videos[0] if videos else None)


def read_entry(path: Path, part: str, family: str = 'p04') -> tuple[dict, dict]:
    """The entry-form JSON -> (entry, file meta)."""
    text = path.read_text(encoding='utf-8', errors='replace')
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        raise AdapterInputError(f'The entry file is not valid JSON ({exc.msg}, line {exc.lineno}).') from None
    if not isinstance(doc, dict):
        raise AdapterInputError('The entry JSON must be an object.')
    want = f'{family}.{part}/1'
    if doc.get('atlas_entry') != want:
        raise AdapterInputError(f'This is not a {part} entry: "atlas_entry" must be "{want}" '
                                f'(the file says {str(doc.get("atlas_entry"))[:30]!r}).')
    return doc, {'form': 'entry form', 'synthetic': truthy(doc.get('synthetic'))}


# ------------------------------------------------------------------ video (P03 gait engine)
VIDEO_SETTINGS = [f for f in gait.GaitAdapter.settings if f['id'] in ('pose_model', 'start_s', 'max_seconds')]
VIDEO_DEFAULTS = {'pose_model': 'full', 'start_s': 0, 'max_seconds': 20}


def video_analysis(folder: Path, name: str, params: dict) -> dict:
    """-> {'ok': bool, 'tracking_ok': bool, 'values', 'quality', 'notes', 'detail', 'video', 'fps', 'form', 'error'}.
    A video that cannot be analysed never blocks the entry: its error is reported and the video values stay empty.
    tracking_ok is False when the pose track is too short or implausible (then P04 reports no video values); a low
    frame rate alone only removes contact time, it does not stop the typed values from being compared."""
    path = folder / name
    try:
        if name.lower().endswith(gait.VIDEO_SUFFIXES):
            track = gait.ADAPTER._video_track(path, {**VIDEO_DEFAULTS, **params})
        else:
            track = gait.parse_pose_csv(path.read_text(encoding='utf-8', errors='replace'))
        res = gait.analyze_track(track)
    except (AdapterInputError, ValueError) as exc:
        return {'ok': False, 'error': str(exc), 'values': {}, 'quality': 'insufficient', 'notes': [], 'detail': {}, 'tracking_ok': False,
                'video': None, 'fps': None, 'form': None, 'meta': {}}
    reasons = res['detail'].get('quality_reasons') or []
    return {'ok': True, 'error': None, 'values': res['values'], 'quality': res['quality'], 'notes': res['notes'],
            'tracking_ok': not (set(reasons) - {'fps'}),
            'detail': res['detail'], 'video': track.get('video'), 'fps': float(track['fps']), 'form': track['form'],
            'meta': track.get('meta') or {}}


def probe(folder: Path, name: str) -> dict:
    """Cheap intake check of the video (pose tracking runs with the job)."""
    if name.lower().endswith(gait.VIDEO_SUFFIXES):
        return {'video': name, **gait.probe_video(folder / name)}
    tr = gait.parse_pose_csv((folder / name).read_text(encoding='utf-8', errors='replace'))
    return {'pose_csv': name, 'fps': tr['fps']}
