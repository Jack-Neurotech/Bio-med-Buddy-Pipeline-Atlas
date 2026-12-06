"""Outgoing email for the P06 check-in.

Atlas sends through any SMTP server (every mainstream transactional provider offers SMTP: Resend, Postmark,
SendGrid, Amazon SES, Mailgun, Google Workspace). Set these environment variables on the Atlas service:

  ATLAS_SMTP_HOST       e.g. smtp.resend.com
  ATLAS_SMTP_PORT       587 (STARTTLS, default) or 465 (TLS)
  ATLAS_SMTP_USER       the provider's SMTP user name (Resend: "resend"; SendGrid: "apikey")
  ATLAS_SMTP_PASSWORD   the provider's SMTP password or API key
  ATLAS_MAIL_FROM       a sender on a domain verified with the provider, e.g. "Coach <checkin@yourclub.com>"
  ATLAS_PUBLIC_BASE_URL the public address of Atlas, e.g. https://atlas.yourclub.com (used in the link)

Without ATLAS_SMTP_HOST the mailer runs in DEV MODE: nothing leaves the server, the message is kept in the
request ("dev outbox") and the coach sees the link to pass on by hand.
"""
from __future__ import annotations

import os
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import parseaddr


def config() -> dict:
    host = os.environ.get('ATLAS_SMTP_HOST', '').strip()
    return {'mode': 'smtp' if host else 'dev', 'host': host, 'port': int(os.environ.get('ATLAS_SMTP_PORT', '587') or 587),
            'user': os.environ.get('ATLAS_SMTP_USER', ''), 'password': os.environ.get('ATLAS_SMTP_PASSWORD', ''),
            'sender': os.environ.get('ATLAS_MAIL_FROM', '').strip(), 'base_url': os.environ.get('ATLAS_PUBLIC_BASE_URL', '').strip().rstrip('/')}


def status() -> dict:
    c = config()
    missing = [] if c['mode'] == 'dev' else [k for k, v in (('ATLAS_MAIL_FROM', c['sender']), ('ATLAS_SMTP_PASSWORD', c['password'])) if not v]
    return {'mode': c['mode'], 'ready': c['mode'] == 'smtp' and not missing, 'missing': missing,
            'base_url_set': bool(c['base_url']),
            'note': ('Email is sent through ' + c['host']) if c['mode'] == 'smtp' else
                    'Dev mode: no email provider is configured, so nothing is emailed. Copy the link and send it to the athlete yourself.'}


def compose(to: str, link: str, role: str, expires: str, athlete_name: str) -> EmailMessage:
    msg = EmailMessage()
    msg['Subject'] = 'Your athlete check-in (about 8 minutes)'
    msg['To'] = to
    first = athlete_name.split()[0] if athlete_name.strip() else ''
    text = (f'Hi{" " + first if first else ""},\n\n'
            'Your coach has asked you to fill in a short check-in about your mood, motivation, stress and how you are managing '
            'your training load. It takes about 8 minutes. There are no right or wrong answers.\n\n'
            f'Open your check-in: {link}\n\n'
            f'The link is personal and works once, until {expires} (UTC). Your answers go to your coach only. '
            'This is not a medical assessment; if you are struggling, please talk to your coach, a doctor or someone you trust.\n')
    msg.set_content(text)
    msg.add_alternative(
        '<p>' + text.replace('&', '&amp;').replace('<', '&lt;').replace('\n\n', '</p><p>').replace(
            f'Open your check-in: {link}', f'<a href="{link}" style="font-weight:600">Open your check-in</a>') + '</p>', subtype='html')
    return msg


def send(msg: EmailMessage) -> dict:
    """-> {'mode': 'smtp'|'dev', 'sent': bool, 'error': str|None}. Never raises on a delivery error."""
    c = config()
    if c['mode'] == 'dev':
        return {'mode': 'dev', 'sent': False, 'error': None}
    if not c['sender'] or not parseaddr(c['sender'])[1]:
        return {'mode': 'smtp', 'sent': False, 'error': 'ATLAS_MAIL_FROM is not set to a valid sender address.'}
    msg['From'] = c['sender']
    try:
        ctx = ssl.create_default_context()
        if c['port'] == 465:
            with smtplib.SMTP_SSL(c['host'], c['port'], context=ctx, timeout=20) as s:
                if c['user']:
                    s.login(c['user'], c['password'])
                s.send_message(msg)
        else:
            with smtplib.SMTP(c['host'], c['port'], timeout=20) as s:
                s.starttls(context=ctx)
                if c['user']:
                    s.login(c['user'], c['password'])
                s.send_message(msg)
        return {'mode': 'smtp', 'sent': True, 'error': None}
    except (OSError, smtplib.SMTPException) as exc:
        return {'mode': 'smtp', 'sent': False, 'error': f'{type(exc).__name__}: {str(exc)[:200]}'}
