"""The athlete-facing check-in page (/checkin/<token>): plain HTML, no script, no tracking, no scores shown.

The athlete never sees any computed score (DASS authors' condition, UNSW DASS FAQ 9), only the questions and a
thank-you page.
"""
from __future__ import annotations

from html import escape

from . import checkin

STYLE = """
*{box-sizing:border-box}body{margin:0;font:16px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#f4f6f8;color:#1c2430}
main{max-width:760px;margin:0 auto;padding:20px 16px 60px}h1{font-size:1.5rem;margin:.2em 0}h2{font-size:1.15rem;margin:0 0 .3em}
.card{background:#fff;border:1px solid #dde3ea;border-radius:12px;padding:18px;margin:16px 0}
.intro{color:#4a5563;font-size:.95rem}.q{border:0;border-bottom:1px solid #eef1f4;margin:0;padding:12px 0}.q:last-of-type{border-bottom:0}
.q legend{font-weight:600;padding:0;margin-bottom:6px}.opts{display:flex;flex-wrap:wrap;gap:6px}
.opts label{display:inline-flex;align-items:center;gap:6px;border:1px solid #cfd7e0;border-radius:999px;padding:6px 12px;cursor:pointer;font-size:.92rem;background:#fafbfc}
.opts input{accent-color:#1f6feb}.opts label:has(input:checked){background:#e7f0ff;border-color:#1f6feb}
.ten label{min-width:42px;justify-content:center;padding:6px 8px}.anchors{display:flex;justify-content:space-between;font-size:.8rem;color:#6b7684;margin-top:4px}
textarea{width:100%;min-height:96px;font:inherit;border:1px solid #cfd7e0;border-radius:8px;padding:10px}
button{font:inherit;font-weight:600;background:#1f6feb;color:#fff;border:0;border-radius:10px;padding:12px 22px;cursor:pointer}
.err{background:#fdecea;border:1px solid #f5c2bd;color:#8a1c12;border-radius:10px;padding:12px}.small{font-size:.85rem;color:#6b7684}
.src{font-size:.78rem;color:#8a94a1;margin-top:8px}
"""


def _shell(title: str, body: str) -> str:
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<meta name="robots" content="noindex,nofollow"><title>{escape(title)}</title><style>{STYLE}</style></head>'
            f'<body><main>{body}</main></body></html>')


def _radios(item: str, scale: list[str], kept, ten=False) -> str:
    cur = str(kept.get(item)) if kept.get(item) not in (None, '') else None
    opts = ''.join(f'<label><input type="radio" name="{item}" value="{i}" required{" checked" if cur == str(i) else ""}>'
                   f'{escape(lab)}</label>' for i, lab in enumerate(scale))
    return f'<div class="opts{" ten" if ten else ""}">{opts}</div>'


def form(athlete_name: str, expires_at: str, error: str | None = None, kept: dict | None = None) -> str:
    kept = kept or {}
    first = (athlete_name or '').split()[0] if (athlete_name or '').strip() else ''
    parts = [f'<h1>Athlete check-in</h1><p class="intro">{"Hi " + escape(first) + ". " if first else ""}Your coach has asked how '
             'you are doing. It takes about 8 minutes. There are no right or wrong answers, and your answers go to your coach only. '
             f'This link works once, until {escape(expires_at[:16].replace("T", " "))} UTC.</p>']
    if error:
        parts.append(f'<p class="err" role="alert">{escape(error)} Your answers so far are kept below.</p>')
    parts.append('<form method="post" autocomplete="off">')
    for sec in checkin.SECTIONS:
        qs = ''.join(f'<fieldset class="q"><legend>{escape(label[0].upper() + label[1:])}</legend>{_radios(item, sec["scale"], kept)}</fieldset>'
                     for item, label in sec['items'])
        parts.append(f'<section class="card"><h2>{escape(sec["title"])}</h2><p class="intro">{escape(sec["intro"])}</p>{qs}'
                     f'<p class="src">{escape(sec["source"])}</p></section>')
    groups = {}
    for i, g, q, lo, hi in checkin.ATLAS_ITEMS:
        groups.setdefault(g, []).append(
            f'<fieldset class="q"><legend>{escape(q)}</legend>{_radios(i, [str(n) for n in range(11)], kept, ten=True)}'
            f'<div class="anchors"><span>0 = {escape(lo)}</span><span>10 = {escape(hi)}</span></div></fieldset>')
    parts.append('<section class="card"><h2>Motivation, mindset and workload: the past week</h2>'
                 '<p class="intro">Choose a number from 0 to 10 for each question, thinking about THE PAST WEEK.</p>'
                 + ''.join(''.join(v) for v in groups.values()) + '</section>')
    opens = ''.join(f'<fieldset class="q"><legend>{escape(q)}{"" if req else " <span class=small>(optional)</span>"}</legend>'
                    f'<textarea name="{qid}" maxlength="{checkin.OPEN_MAX}"{" required" if req else ""}>{escape(str(kept.get(qid) or ""))}</textarea></fieldset>'
                    for qid, q, req in checkin.OPEN_QUESTIONS)
    parts.append(f'<section class="card"><h2>In your own words</h2><p class="intro">Write as much or as little as you like. '
                 f'Your coach reads these as you wrote them.</p>{opens}</section>')
    parts.append('<p class="small">This check-in is for training conversations with your coach. It is not a medical or '
                 'mental-health assessment. If you are struggling, please talk to your coach, a doctor or someone you trust; '
                 'if you are in danger, contact your local emergency number.</p>'
                 '<button type="submit">Send my answers</button></form>')
    return _shell('Athlete check-in', ''.join(parts))


def thanks() -> str:
    return _shell('Thank you', '<section class="card"><h1>Thank you</h1><p>Your answers have been sent to your coach. '
                               'You can close this page.</p><p class="small">If anything you wrote needs attention now, please '
                               'talk to your coach or someone you trust directly.</p></section>')


CLOSED = {
    'answered': 'This check-in has already been answered. Thank you.',
    'filing': 'Your answers are being saved. Thank you.',
    'expired': 'This check-in link has expired. Ask your coach to send a new one.',
    'cancelled': 'Your coach has cancelled this check-in. Nothing more is needed.',
    'unknown': 'This check-in link is not valid. Check that the whole link was copied, or ask your coach for a new one.',
    'error': 'Sorry, your answers could not be saved. Please try again in a few minutes; the link still works.',
}


def closed(state: str) -> str:
    return _shell('Athlete check-in', f'<section class="card"><h1>Athlete check-in</h1><p>{escape(CLOSED.get(state, CLOSED["unknown"]))}</p></section>')
