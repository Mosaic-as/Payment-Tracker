import os
import re
import json
import time
import smtplib
import imaplib
import email as email_lib
import email.utils
import io
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.application import MIMEApplication

import openpyxl
import database as db
import drive_service as drive


def _gmail():
    return os.environ.get('GMAIL_ADDRESS', ''), os.environ.get('GMAIL_APP_PASSWORD', '')

def _setting(k):
    return db.get_setting(k)


# ── Subject resolution ────────────────────────────────────────────────────────

def resolve_subject(vendor_name: str, month: str) -> str:
    vendors = db.sheet_to_objects('vendors')
    v = next((vv for vv in vendors if vv.get('name') == vendor_name), None)
    subj = (v.get('email_subject') if v and v.get('email_subject')
            else f'Bill Payment Approval For {vendor_name} | {month}')
    return re.sub(r'mmm-yy+', month, subj, flags=re.IGNORECASE)


# ── Email body ────────────────────────────────────────────────────────────────

def build_email_body(invoices: list, level: int, month: str, sent_by: str) -> str:
    company = _setting('COMPANY_NAME') or 'Company'
    if level == 1:   approver = _setting('APPROVER1_NAME')
    elif level == 2: approver = _setting('APPROVER2_NAME')
    else:            approver = _setting('FINANCE_NAME') or 'Finance Team'

    def flt(v):
        try: return float(v or 0)
        except: return 0.0
    def fmt(n): return f'{float(n):,.0f}'

    total_bills   = len(invoices)
    total_amt     = sum(flt(i.get('invoice_value_numeric') or i.get('invoice_value')) for i in invoices)
    amt_to_pay    = sum(flt(i.get('amount_to_pay') or i.get('invoice_value_numeric') or i.get('invoice_value')) for i in invoices)
    total_taxable = sum(flt(i.get('expense_amount')) for i in invoices)

    vendor_map = {}
    for inv in invoices:
        name = inv.get('vendor_name', '')
        if name not in vendor_map:
            vendor_map[name] = {'bills': 0, 'taxable': 0.0, 'total': 0.0}
        vendor_map[name]['bills']   += 1
        vendor_map[name]['taxable'] += flt(inv.get('expense_amount'))
        vendor_map[name]['total']   += flt(inv.get('invoice_value_numeric') or inv.get('invoice_value'))

    vendor_rows = '\n'.join(
        f"{name}\t{d['bills']}\t{fmt(d['taxable'])}\t{fmt(d['total'])}"
        for name, d in vendor_map.items()
    )
    action = ('Kindly reply with your approval.' if level < 3
              else 'Kindly process the payment and share the UTR number(s) in your reply.')

    return f"""Hi Sir,

Please approve the payment for the services utilized during the month of {month}.

Total number of bills:\t{total_bills}
Total bill amount:\t{fmt(total_amt)}
Advance paid, if any:\t0
Money to be paid now:\t{fmt(amt_to_pay)}
Credit note amount:\t0
Pending money for future payments after this payment, if any:\t0
Time period the bill pertains to:\t{month}

Vendor Name\tBills\tTaxable Amount\tInvoice Amount
{vendor_rows}
Total\t{total_bills}\t{fmt(total_taxable)}\t{fmt(total_amt)}

{action}

Regards,
{sent_by or company}
{company} — Accounts Team"""


# ── Bills Payable Template ────────────────────────────────────────────────────

def fill_bills_payable_template(invoices: list):
    template_id = _setting('TEMPLATE_FILE_ID')
    if not template_id:
        return None
    try:
        template_bytes = drive.download_file(template_id)
        wb = openpyxl.load_workbook(io.BytesIO(template_bytes))
        ws = wb.active

        headers = {str(cell.value).strip(): cell.column for cell in ws[1] if cell.value}
        C = {
            'sr_no':         headers.get('Sr.No', 1),
            'vendor':        headers.get('Name of Supplier/Vendor/Service Provider', 2),
            'invoice_type':  headers.get('Invoice Type(select from dropdown)', 3),
            'invoice_no':    headers.get('Invoice Number', 4),
            'invoice_date':  headers.get('Invoice Date', 5),
            'period_from':   headers.get('Period of Expense(from date)', 6),
            'period_to':     headers.get('Period of Expense(To date)', 7),
            'expense_amt':   headers.get('Expense Amount', 8),
            'gst':           headers.get('GST', 9),
            'invoice_value': headers.get('Invoice Value(Expense+GST)', 10),
            'amt_to_pay':    headers.get('Amount to be paid(Inclusive of GST)', 11),
            'due_date':      headers.get('Payment Due Date', 12),
            'expense_head':  headers.get('Expense Head', 13),
        }

        def fmt_date(d):
            if not d: return ''
            try: return datetime.fromisoformat(str(d)[:10]).strftime('%d/%m/%Y')
            except: return str(d)

        def flt(v):
            try: return float(v or 0)
            except: return 0.0

        for idx, inv in enumerate(invoices):
            row = 2 + idx
            ws.cell(row=row, column=C['sr_no'],         value=idx + 1)
            ws.cell(row=row, column=C['vendor'],        value=inv.get('vendor_name', ''))
            ws.cell(row=row, column=C['invoice_type'],  value=inv.get('invoice_type', 'Tax Invoice'))
            ws.cell(row=row, column=C['invoice_no'],    value=inv.get('invoice_no', ''))
            ws.cell(row=row, column=C['invoice_date'],  value=fmt_date(inv.get('invoice_date')))
            ws.cell(row=row, column=C['period_from'],   value=fmt_date(inv.get('period_from')))
            ws.cell(row=row, column=C['period_to'],     value=fmt_date(inv.get('period_to')))
            ws.cell(row=row, column=C['expense_amt'],   value=flt(inv.get('expense_amount')))
            ws.cell(row=row, column=C['gst'],           value=flt(inv.get('gst_amount')))
            ws.cell(row=row, column=C['invoice_value'], value=flt(inv.get('invoice_value_numeric') or inv.get('invoice_value')))
            ws.cell(row=row, column=C['amt_to_pay'],    value=flt(inv.get('amount_to_pay') or inv.get('invoice_value_numeric')))
            ws.cell(row=row, column=C['due_date'],      value=fmt_date(inv.get('due_date')))
            ws.cell(row=row, column=C['expense_head'],  value=inv.get('expense_head', ''))

        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        return buf.read()
    except Exception as e:
        print(f'Template fill error: {e}')
        return None


# ── SMTP send ─────────────────────────────────────────────────────────────────

def send_email(to: str, subject: str, body: str, cc: str = '', attachments=None):
    gmail_address, gmail_password = _gmail()
    msg = MIMEMultipart()
    msg['From']    = gmail_address
    msg['To']      = to
    msg['Subject'] = subject
    if cc:
        msg['Cc'] = cc
    msg.attach(MIMEText(body, 'plain'))

    for att in (attachments or []):
        part = MIMEApplication(att['data'], Name=att['name'])
        part['Content-Disposition'] = f'attachment; filename="{att["name"]}"'
        msg.attach(part)

    recipients = [r.strip() for r in ([to] + cc.split(',')) if r.strip()]
    with smtplib.SMTP_SSL('smtp.gmail.com', 465) as smtp:
        smtp.login(gmail_address, gmail_password)
        smtp.sendmail(gmail_address, recipients, msg.as_string())


def _invoice_attachments(invoices, include_template=True, month=''):
    attachments = []
    if include_template:
        blob = fill_bills_payable_template(invoices)
        if blob:
            attachments.append({'name': f'Bills_Payable_{month}.xlsx', 'data': blob})
    for inv in invoices:
        if inv.get('file_id'):
            try:
                attachments.append({
                    'name': inv.get('file_name') or inv['file_id'],
                    'data': drive.download_file(inv['file_id'])
                })
            except Exception:
                pass
    return attachments


# ── Send for payment ──────────────────────────────────────────────────────────

def send_for_payment(params: dict) -> dict:
    invoice_ids  = params.get('invoice_ids', [])
    sent_by      = params.get('sent_by', '')
    all_invoices = db.sheet_to_objects('invoices')

    invoices = [i for i in all_invoices if str(i.get('id')) in [str(x) for x in invoice_ids]]
    not_val  = [i for i in invoices if i.get('status') != 'validated']
    if not_val:
        return {'success': False, 'message': ', '.join(i.get('invoice_no', '') for i in not_val) + ' not validated yet'}

    month = _derive_month(invoices)

    # Group by subject line
    groups: dict[str, list] = {}
    for inv in invoices:
        subj = resolve_subject(inv.get('vendor_name', ''), month)
        groups.setdefault(subj, []).append(inv)

    l1_email  = _setting('APPROVER1_EMAIL')
    l1_name   = _setting('APPROVER1_NAME')
    l2_email  = _setting('APPROVER2_EMAIL')
    cc_emails = _setting('CC_EMAILS') or ''
    results   = []

    for subject, grp in groups.items():
        try:
            body        = build_email_body(grp, 1, month, sent_by)
            grp_ids     = [str(i.get('id')) for i in grp]
            attachments = _invoice_attachments(grp, include_template=True, month=month)
            cc_list     = ','.join(filter(None, [l2_email, cc_emails]))
            send_email(l1_email, subject, body, cc=cc_list, attachments=attachments)

            batch = db.create_batch(grp_ids, sent_by, subject)
            db.add_approval_event(batch['id'], 1, 'sent', l1_email, l1_name)
            for inv in grp:
                db.update_sheet_row('invoices', inv['id'], {
                    'status': 'payment', 'pay_status': 'approval1', 'batch_id': batch['id']
                })
            results.append({'subject': subject, 'count': len(grp), 'batchRef': batch['batchRef']})
        except Exception as e:
            print(f'Send error [{subject}]: {e}')
            results.append({'subject': subject, 'error': str(e)})

    failed = [r for r in results if 'error' in r]
    if len(failed) == len(results):
        return {'success': False, 'message': failed[0]['error']}
    return {
        'success': True,
        'message': f'{len(results) - len(failed)} email group(s) sent',
        'groups':  results
    }


# ── Reminder ──────────────────────────────────────────────────────────────────

def send_reminder(params: dict) -> dict:
    batch = db.get_batch_by_id(params.get('batchId'))
    if not batch:
        return {'success': False, 'message': 'Batch not found'}
    level    = int(batch.get('current_level') or 1)
    to_email = (_setting('APPROVER1_EMAIL') if level == 1 else
                _setting('APPROVER2_EMAIL') if level == 2 else
                _setting('FINANCE_EMAILS') or _setting('FINANCE_EMAIL'))
    ids      = json.loads(batch.get('invoice_ids', '[]'))
    all_inv  = db.sheet_to_objects('invoices')
    invoices = [i for i in all_inv if str(i.get('id')) in [str(x) for x in ids]]
    month    = _derive_month(invoices)
    body     = build_email_body(invoices, level, month, '')
    subject  = 'REMINDER: ' + (batch.get('subject_line') or batch.get('batch_ref', ''))
    send_email(to_email, subject, body, cc=_setting('CC_EMAILS') or '')
    return {'success': True, 'message': f'Reminder sent to L{level}'}


# ── Check email replies (called by /cron/check-emails every 10 min) ───────────

def check_email_replies():
    batches = [b for b in db.get_all_batches() if b.get('status') not in ('completed', 'rejected')]
    if not batches:
        return
    gmail_address, gmail_password = _gmail()
    try:
        mail = imaplib.IMAP4_SSL('imap.gmail.com')
        mail.login(gmail_address, gmail_password)
        mail.select('inbox')
    except Exception as e:
        print(f'IMAP login failed: {e}')
        return

    for batch in batches:
        try:
            _check_batch(mail, batch)
            _check_sla(batch)
        except Exception as e:
            print(f'Reply check error batch {batch.get("id")}: {e}')

    try:
        mail.logout()
    except Exception:
        pass


def _check_batch(mail, batch):
    subject      = (batch.get('subject_line') or batch.get('batch_ref', ''))[:60]
    events       = db.get_approval_events(batch['id'])
    current_level = int(batch.get('current_level') or 1)
    sent_event   = next((e for e in events if str(e.get('level')) == str(current_level) and e.get('status') == 'sent'), None)
    if not sent_event:
        return

    try:
        sent_ts = datetime.fromisoformat(sent_event['sent_at']).timestamp()
    except Exception:
        return

    _, data = mail.search(None, f'SUBJECT "{subject}"')
    for num in data[0].split():
        try:
            _, msg_data = mail.fetch(num, '(RFC822)')
            raw = msg_data[0][1]
            msg = email_lib.message_from_bytes(raw)
            msg_ts = email.utils.parsedate_to_datetime(msg.get('Date', '')).timestamp()
            if msg_ts <= sent_ts:
                continue
            from_addr = msg.get('From', '')
            body = _get_plain_body(msg)
            status = _detect_reply(body, from_addr)
            if status:
                _process_reply(batch, status, from_addr, body[:400], msg_ts)
                break
        except Exception:
            continue


def _get_plain_body(msg) -> str:
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == 'text/plain':
                return part.get_payload(decode=True).decode('utf-8', errors='ignore')
    return msg.get_payload(decode=True).decode('utf-8', errors='ignore') if isinstance(msg.get_payload(), bytes) else ''


def _detect_reply(body: str, from_addr: str):
    for pat in [r'\b(S\d{8})\b', r'\b(IN\d{14})\b',
                r'INF/NEFT/([A-Z0-9]+)', r'INF/INFT/([A-Z0-9]+)',
                r'RTGS[-/]([A-Z0-9]+)', r'UTR[:\s#]*([A-Z0-9]{8,})',
                r'Transaction\s*ID[:\s]*([A-Z0-9]{6,})']:
        m = re.search(pat, body, re.IGNORECASE)
        if m:
            return {'type': 'utr', 'utr': m.group(1)}
    if re.search(r'\b(approved|approve|ok\b|okay|looks good|go ahead|proceed|confirmed|done)\b', body, re.IGNORECASE):
        return {'type': 'approved'}
    if re.search(r'\b(query|hold|clarif|please\s+check|discrepan|concern)\b', body, re.IGNORECASE):
        return {'type': 'query'}
    if re.search(r'\b(reject|not approved|decline|denied|cancel)\b', body, re.IGNORECASE):
        return {'type': 'rejected'}
    return None


def _process_reply(batch, status, from_addr, snippet, reply_ts):
    responded_at  = datetime.fromtimestamp(reply_ts).isoformat()
    current_level = int(batch.get('current_level') or 1)
    invoice_ids   = json.loads(batch.get('invoice_ids', '[]'))
    approver_name = re.sub(r'<.*>', '', from_addr).strip()
    events        = db.get_approval_events(batch['id'])
    sent_event    = next((e for e in events if str(e.get('level')) == str(current_level) and e.get('status') == 'sent'), None)

    if status['type'] == 'approved':
        if sent_event:
            db.update_sheet_row('approval_events', sent_event['id'], {
                'status': 'approved', 'responded_at': responded_at,
                'approver_name': approver_name, 'reply_snippet': snippet
            })
        next_level  = current_level + 1
        batch_stat  = 'completed' if next_level > 3 else f'approval{next_level}'
        pay_stat    = {2: 'approval2', 3: 'finance'}.get(next_level, 'utr')
        db.update_sheet_row('payment_batches', batch['id'], {'current_level': next_level, 'status': batch_stat})
        for inv_id in invoice_ids:
            db.update_sheet_row('invoices', inv_id, {'pay_status': pay_stat})

        if next_level <= 3:
            if next_level == 2:
                to_email = _setting('APPROVER2_EMAIL')
                to_name  = _setting('APPROVER2_NAME')
            else:
                to_email = _setting('FINANCE_EMAILS') or _setting('FINANCE_EMAIL')
                to_name  = 'Finance Team'

            all_inv  = db.sheet_to_objects('invoices')
            invoices = [i for i in all_inv if str(i.get('id')) in [str(x) for x in invoice_ids]]
            month    = _derive_month(invoices)
            body     = build_email_body(invoices, next_level, month, '')
            subject  = batch.get('subject_line') or batch.get('batch_ref', '')
            atts     = _invoice_attachments(invoices, include_template=(next_level == 3), month=month)

            for addr in [e.strip() for e in to_email.split(',') if e.strip()]:
                send_email(addr, subject, body, cc=_setting('CC_EMAILS') or '', attachments=atts)
            db.add_approval_event(batch['id'], next_level, 'sent', to_email, to_name)

    elif status['type'] == 'utr':
        if sent_event:
            db.update_sheet_row('approval_events', sent_event['id'], {
                'status': 'utr_received', 'responded_at': responded_at,
                'approver_name': approver_name, 'reply_snippet': snippet
            })
        db.update_sheet_row('payment_batches', batch['id'], {'status': 'completed', 'completed_at': responded_at})
        for inv_id in invoice_ids:
            db.update_sheet_row('invoices', inv_id, {
                'status': 'utr', 'pay_status': 'utr',
                'utr':          status['utr'],
                'payment_date': responded_at[:10]
            })

    elif status['type'] == 'query':
        if sent_event:
            db.update_sheet_row('approval_events', sent_event['id'], {
                'status': 'queried', 'responded_at': responded_at, 'reply_snippet': snippet
            })
        for inv_id in invoice_ids:
            db.update_sheet_row('invoices', inv_id, {'pay_status': f'query{current_level}'})

    elif status['type'] == 'rejected':
        if sent_event:
            db.update_sheet_row('approval_events', sent_event['id'], {
                'status': 'rejected', 'responded_at': responded_at, 'reply_snippet': snippet
            })
        db.update_sheet_row('payment_batches', batch['id'], {'status': 'rejected'})
        for inv_id in invoice_ids:
            db.update_sheet_row('invoices', inv_id, {'status': 'validated', 'pay_status': 'rejected'})


def _check_sla(batch):
    level     = int(batch.get('current_level') or 1)
    sla_key   = {1: 'SLA_LEVEL1_HOURS', 2: 'SLA_LEVEL2_HOURS'}.get(level, 'SLA_FINANCE_HOURS')
    sla_hours = float(_setting(sla_key) or 24)
    events    = db.get_approval_events(batch['id'])
    sent      = next((e for e in events if str(e.get('level')) == str(level) and e.get('status') == 'sent'), None)
    if not sent or not sent.get('sent_at'):
        return
    try:
        elapsed = (time.time() - datetime.fromisoformat(sent['sent_at']).timestamp()) / 3600
    except Exception:
        return
    if elapsed > sla_hours:
        ids = json.loads(batch.get('invoice_ids', '[]'))
        for inv_id in ids:
            inv = db.get_invoice_by_id(inv_id)
            if inv and '_delayed' not in str(inv.get('pay_status', '')):
                db.update_sheet_row('invoices', inv_id, {'pay_status': str(inv.get('pay_status', '')) + '_delayed'})


def _derive_month(invoices: list) -> str:
    first_date = next(
        (i.get('period_from') or i.get('invoice_date') for i in invoices
         if i.get('period_from') or i.get('invoice_date')), None
    )
    if first_date:
        try:
            d = datetime.fromisoformat(str(first_date)[:10])
            return ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'][d.month - 1] + '-' + str(d.year)[-2:]
        except Exception:
            pass
    return 'Current Month'
