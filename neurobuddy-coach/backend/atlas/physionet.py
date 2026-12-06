"""PhysioNet public-dataset connector (first implemented Atlas connector).

Only allowlisted datasets and versions are reachable; record names are validated and file
names come from the dataset's own RECORDS / ANNOTATORS / SHA256SUMS.txt manifest, never guessed.
Every downloaded file is size-limited and checked against the published SHA-256.
"""
from __future__ import annotations

import hashlib
import re

from . import registry, wfdb_io

BASE = 'https://physionet.org/files'
S3_BASE = 'https://physionet-open.s3.amazonaws.com'
MAX_FILE_BYTES = 64 * 1024 * 1024
TIMEOUT_S = 60.0

DATASETS = {
    'nsr2db': {'provider': 'physionet_nsr2db', 'version': '1.0.0', 'pipeline_id': 'P01', 'module_id': 'hrv',
               'title': 'Normal Sinus Rhythm RR Interval Database'},
}


class ConnectorError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def _fetch(url: str) -> bytes:
    """Network fetch. Replaced in tests with captured manifests and fixture bytes.
    PhysioNet answers most open-access files with a 302 to its S3 mirror; only that mirror is followed."""
    import httpx
    if not url.startswith(BASE + '/'):
        raise ConnectorError('Refusing to fetch a URL outside the PhysioNet allowlist.', 400)
    try:
        with httpx.Client(timeout=httpx.Timeout(TIMEOUT_S, connect=15.0), follow_redirects=False,
                          headers={'User-Agent': 'Atlas-PhysioNet-Connector'}) as client:
            for _ in range(3):
                with client.stream('GET', url) as response:
                    if response.status_code in (301, 302, 303, 307, 308) and response.headers.get('location'):
                        nxt = response.headers['location']
                        if not (nxt.startswith(BASE + '/') or nxt.startswith(S3_BASE + '/')):
                            raise ConnectorError('PhysioNet redirected outside its own hosts; refused.', 502)
                        url = nxt
                        continue
                    if response.status_code == 404:
                        raise ConnectorError('PhysioNet has no such file in this dataset version.', 404)
                    if response.status_code >= 400:
                        raise ConnectorError(f'PhysioNet returned HTTP {response.status_code}.', 502)
                    if response.status_code != 200:
                        raise ConnectorError(f'Unexpected HTTP {response.status_code} from PhysioNet.', 502)
                    buf = bytearray()
                    for chunk in response.iter_bytes():
                        buf += chunk
                        if len(buf) > MAX_FILE_BYTES:
                            raise ConnectorError('File is larger than the connector limit.', 413)
                    return bytes(buf)
            raise ConnectorError('Too many redirects from PhysioNet.', 502)
    except ConnectorError:
        raise
    except Exception as exc:  # httpx.HTTPError and proxies
        raise ConnectorError(f'Could not reach PhysioNet ({type(exc).__name__}).', 502) from exc


fetch = _fetch


def _dataset(dataset: str) -> dict:
    ds = DATASETS.get(dataset)
    if not ds:
        raise ConnectorError('This dataset is not on the Atlas allowlist.', 404)
    return ds


def _url(dataset: str, name: str) -> str:
    ds = _dataset(dataset)
    if not re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', name) or name.startswith('.'):
        raise ConnectorError('Unsafe file name.', 400)
    return f'{BASE}/{dataset}/{ds["version"]}/{name}'


def _text(dataset: str, name: str) -> str:
    return fetch(_url(dataset, name)).decode('utf-8', errors='replace')


def checksums(dataset: str) -> dict[str, str]:
    out = {}
    for line in _text(dataset, 'SHA256SUMS.txt').splitlines():
        parts = line.split()
        if len(parts) == 2 and re.fullmatch(r'[0-9a-f]{64}', parts[0]):
            out[parts[1].lstrip('*').lstrip('./')] = parts[0]
    return out


def annotators(dataset: str) -> list[dict]:
    out = []
    for line in _text(dataset, 'ANNOTATORS').splitlines():
        parts = line.split(None, 1)
        if parts and re.fullmatch(r'[A-Za-z0-9_]{1,16}', parts[0]):
            out.append({'extension': parts[0], 'description': parts[1].strip() if len(parts) > 1 else ''})
    return out


def records(dataset: str) -> dict:
    ds = _dataset(dataset)
    names = [ln.strip() for ln in _text(dataset, 'RECORDS').splitlines() if ln.strip()]
    names = [n for n in names if wfdb_io.RECORD_NAME.fullmatch(n)]
    provider = registry.PROVIDERS[ds['provider']]
    return {'dataset': dataset, 'version': ds['version'], 'title': ds['title'], 'records': names,
            'annotators': annotators(dataset), 'license': provider['license'], 'license_url': provider['license_url'],
            'dataset_url': provider['dataset_url'], 'note': provider['note']}


def preview(dataset: str, record: str) -> dict:
    if not wfdb_io.RECORD_NAME.fullmatch(record or ''):
        raise ConnectorError('Invalid record name.', 400)
    header = wfdb_io.parse_header(_text(dataset, f'{record}.hea'))
    duration_h = (header['n_samples'] / header['fs'] / 3600.0) if header['n_samples'] else None
    return {'record': record, 'header': header, 'duration_hours': duration_h,
            'files': [f'{record}.hea'] + [f'{record}.{a["extension"]}' for a in annotators(dataset)]}


def download_record(dataset: str, record: str) -> dict:
    """Header + annotation files for one record, each verified against SHA256SUMS.txt."""
    if not wfdb_io.RECORD_NAME.fullmatch(record or ''):
        raise ConnectorError('Invalid record name.', 400)
    listed = records(dataset)
    if record not in listed['records']:
        raise ConnectorError('Record is not listed in this dataset\'s RECORDS manifest.', 404)
    sums = checksums(dataset)
    ann = listed['annotators']
    if not ann:
        raise ConnectorError('Dataset lists no annotators; cannot choose a beat annotation file.', 422)
    names = [f'{record}.hea', f'{record}.{ann[0]["extension"]}']
    files = []
    for name in names:
        data = fetch(_url(dataset, name))
        digest = hashlib.sha256(data).hexdigest()
        expected = sums.get(name)
        if expected is None:
            raise ConnectorError(f'{name} is not listed in SHA256SUMS.txt.', 422)
        if digest != expected:
            raise ConnectorError(f'{name} failed its SHA-256 check.', 422)
        files.append({'name': name, 'data': data, 'sha256': digest})
    header = wfdb_io.parse_header(files[0]['data'].decode('utf-8', errors='replace'))
    wfdb_io.read_annotations(files[1]['data'])  # validates before anything is marked ready
    return {'files': files, 'header': header, 'annotator': ann[0],
            'provenance': {'provider': DATASETS[dataset]['provider'], 'provider_name': registry.PROVIDERS[DATASETS[dataset]['provider']]['name'],
                           'dataset': dataset, 'version': listed['version'], 'record': record,
                           'dataset_url': listed['dataset_url'], 'license': listed['license'],
                           'license_url': listed['license_url'],
                           'files': [{'name': f['name'], 'sha256': f['sha256'], 'url': _url(dataset, f['name'])} for f in files]}}
