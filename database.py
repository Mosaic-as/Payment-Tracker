import os
import json
import time
from datetime import datetime
from google.oauth2 import service_account
from googleapiclient.discovery import build
import google.auth.transport.requests

SCOPES = [
    'https://www.googleapis.com/auth/spreadsheets',
    'https://www.googleapis.com/auth/drive',
    'https://www.googleapis.com/auth/cloud-platform',
]

_creds = None
_sheets_svc = None

def get_credentials():
    global _creds
    if _creds:
        req = google.auth.transport.requests.Request()
        try:
            _creds.refresh(req)
        except Exception:
            _creds = None
    if not _creds:
        sa_json = os.environ.get('GOOGLE_SERVICE_ACCOUNT_JSON', '{}')
        sa_info = json.loads(sa_json)
        _creds = service_account.Credentials.from_service_account_info(sa_info, scopes=SCOPES)
        req = google.auth.transport.requests.Request()
        _creds.refresh(req)
    return _creds

def get_sheets():
    global _sheets_svc
    if not _sheets_svc:
        _sheets_svc = build('sheets', 'v4', credentials=get_credentials())
    return _sheets_svc

def sid():
    return os.environ.get('SPREADSHEET_ID', '')

def get_script_property(key):
    return os.environ.get(key, '')

# ── Sheet helpers ─────────────────────────────────────────────────────────────

def sheet_to_objects(sheet_name):
    result = get_sheets().spreadsheets().values().get(
        spreadsheetId=sid(), range=sheet_name
    ).execute()
    values = result.get('values', [])
    if len(values) < 2:
        return []
    headers = values[0]
    objects = []
    for row in values[1:]:
        if not row or not str(row[0]).strip():
            continue
        obj = {h: (row[i] if i < len(row) else '') for i, h in enumerate(headers)}
        objects.append(obj)
    return objects

def get_headers(sheet_name):
    result = get_sheets().spreadsheets().values().get(
        spreadsheetId=sid(), range=f'{sheet_name}!1:1'
    ).execute()
    return result.get('values', [[]])[0]

def append_sheet_row(sheet_name, obj):
    headers = get_headers(sheet_name)
    row = [str(obj.get(h, '')) if obj.get(h, '') is not None else '' for h in headers]
    get_sheets().spreadsheets().values().append(
        spreadsheetId=sid(),
        range=f'{sheet_name}!A1',
        valueInputOption='RAW',
        body={'values': [row]}
    ).execute()

def update_sheet_row(sheet_name, id_value, updates):
    result = get_sheets().spreadsheets().values().get(
        spreadsheetId=sid(), range=sheet_name
    ).execute()
    values = result.get('values', [])
    if not values:
        return False
    headers = values[0]
    for i, row in enumerate(values[1:], start=2):
        if row and str(row[0]) == str(id_value):
            while len(row) < len(headers):
                row.append('')
            for key, val in updates.items():
                if key in headers:
                    row[headers.index(key)] = str(val) if val is not None else ''
            get_sheets().spreadsheets().values().update(
                spreadsheetId=sid(),
                range=f'{sheet_name}!A{i}',
                valueInputOption='RAW',
                body={'values': [row]}
            ).execute()
            return True
    return False

def delete_sheet_row(sheet_name, id_value):
    ss = get_sheets().spreadsheets().get(spreadsheetId=sid()).execute()
    sheet_id = next(
        (s['properties']['sheetId'] for s in ss['sheets'] if s['properties']['title'] == sheet_name),
        None
    )
    if sheet_id is None:
        return False
    result = get_sheets().spreadsheets().values().get(
        spreadsheetId=sid(), range=f'{sheet_name}!A:A'
    ).execute()
    values = result.get('values', [])
    row_idx = next((i + 2 for i, row in enumerate(values[1:]) if row and str(row[0]) == str(id_value)), -1)
    if row_idx == -1:
        return False
    get_sheets().spreadsheets().batchUpdate(
        spreadsheetId=sid(),
        body={'requests': [{'deleteDimension': {'range': {
            'sheetId': sheet_id, 'dimension': 'ROWS',
            'startIndex': row_idx - 1, 'endIndex': row_idx
        }}}]}
    ).execute()
    return True

def get_setting(key):
    for row in sheet_to_objects('settings'):
        if row.get('key') == key:
            return str(row.get('value', ''))
    return ''

def new_id():
    return str(int(time.time() * 1000))

# ── Invoices ──────────────────────────────────────────────────────────────────

def get_invoices(params):
    invoices = sheet_to_objects('invoices')
    if params.get('vendor'):
        invoices = [i for i in invoices if i.get('vendor_name') == params['vendor']]
    if params.get('month'):
        invoices = [i for i in invoices if str(i.get('month', '')) == params['month']]
    if params.get('status'):
        invoices = [i for i in invoices if i.get('status') == params['status']]
    if params.get('pay_status'):
        invoices = [i for i in invoices if params['pay_status'] in str(i.get('pay_status', ''))]
    if params.get('search'):
        s = params['search'].lower()
        invoices = [i for i in invoices if
                    s in str(i.get('invoice_no', '')).lower() or
                    s in str(i.get('vendor_name', '')).lower()]
    invoices.reverse()
    return {'success': True, 'invoices': invoices}

def get_metrics():
    invoices = sheet_to_objects('invoices')
    def flt(v):
        try: return float(v or 0)
        except: return 0.0
    total     = len(invoices)
    pending   = sum(1 for i in invoices if i.get('status') == 'pending')
    validated = sum(1 for i in invoices if i.get('status') == 'validated')
    payment   = sum(1 for i in invoices if i.get('status') == 'payment')
    utr       = sum(1 for i in invoices if i.get('status') == 'utr')
    delayed   = sum(1 for i in invoices if '_delayed' in str(i.get('pay_status', '')))
    total_amt = sum(flt(i.get('invoice_value_numeric') or i.get('invoice_value')) for i in invoices)
    vendors   = sorted(set(i.get('vendor_name', '') for i in invoices if i.get('vendor_name')))
    months    = sorted(set(i.get('month', '') for i in invoices if i.get('month')), reverse=True)
    return {
        'success': True,
        'metrics': {'total': total, 'pending': pending, 'validated': validated,
                    'payment': payment, 'utr': utr, 'delayed': delayed, 'totalAmt': total_amt},
        'vendors': vendors, 'months': months
    }

def save_invoice(params):
    invoices = sheet_to_objects('invoices')
    if any(i.get('invoice_no') == params.get('invoice_no') and i.get('vendor_name') == params.get('vendor_name') for i in invoices):
        return {'success': False, 'message': f"Invoice {params.get('invoice_no')} already exists for this vendor"}

    month = ''
    date_ref = params.get('period_from') or params.get('invoice_date')
    if date_ref:
        try:
            d = datetime.fromisoformat(str(date_ref)[:10])
            month = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'][d.month - 1] + '-' + str(d.year)[-2:]
        except Exception:
            pass

    vendors = sheet_to_objects('vendors')
    if not any(v.get('name') == params.get('vendor_name') for v in vendors):
        append_sheet_row('vendors', {
            'id': new_id(), 'name': params.get('vendor_name', ''),
            'email': '', 'default_expense_head': params.get('expense_head', ''), 'email_subject': ''
        })

    def flt(v):
        try: return float(v or 0)
        except: return 0.0

    expense_amt = flt(params.get('expense_amount'))
    gst_amt     = flt(params.get('gst_amount'))
    invoice_val = expense_amt + gst_amt
    amt_to_pay  = flt(params.get('amount_to_pay')) or invoice_val
    inv_id      = new_id()

    append_sheet_row('invoices', {
        'id': inv_id,
        'invoice_no':            params.get('invoice_no', ''),
        'vendor_name':           params.get('vendor_name', ''),
        'expense_head':          params.get('expense_head', ''),
        'invoice_type':          params.get('invoice_type', 'Tax Invoice'),
        'invoice_date':          params.get('invoice_date', ''),
        'period_from':           params.get('period_from', ''),
        'period_to':             params.get('period_to', ''),
        'expense_amount':        expense_amt,
        'gst_amount':            gst_amt,
        'invoice_value':         invoice_val,
        'invoice_value_numeric': invoice_val,
        'amount_to_pay':         amt_to_pay,
        'due_date':              params.get('due_date', ''),
        'month':                 month,
        'status':                params.get('status', 'pending'),
        'pay_status':            '',
        'utr':                   '',
        'payment_date':          '',
        'file_id':               params.get('file_id', ''),
        'file_name':             params.get('file_name', ''),
        'file_url':              params.get('file_url', ''),
        'submitted_at':          datetime.now().isoformat(),
        'validated_at':          '',
        'remarks':               params.get('remarks', ''),
        'batch_id':              ''
    })
    return {'success': True, 'id': inv_id, 'message': 'Invoice saved'}

def update_invoice_status(params):
    updates = {'status': params.get('status')}
    if params.get('status') == 'validated':
        updates['validated_at'] = datetime.now().isoformat()
    if params.get('remarks'):
        updates['remarks'] = params['remarks']
    update_sheet_row('invoices', params.get('id'), updates)
    return {'success': True, 'message': 'Status updated'}

def record_utr(params):
    for inv_id in params.get('invoice_ids', []):
        update_sheet_row('invoices', inv_id, {
            'status': 'utr', 'pay_status': 'utr',
            'utr':          params.get('utr', ''),
            'payment_date': params.get('payment_date', datetime.now().strftime('%Y-%m-%d')),
            'remarks':      params.get('remarks', '')
        })
    if params.get('batchId'):
        update_sheet_row('payment_batches', params['batchId'], {
            'status': 'completed', 'completed_at': datetime.now().isoformat()
        })
    return {'success': True, 'message': 'UTR recorded'}

def get_invoice_by_id(inv_id):
    return next((i for i in sheet_to_objects('invoices') if str(i.get('id')) == str(inv_id)), None)

# ── Vendors ───────────────────────────────────────────────────────────────────

def get_vendors():
    return {'success': True, 'vendors': sheet_to_objects('vendors')}

def get_vendors_list():
    return [v.get('name', '') for v in sheet_to_objects('vendors')]

def save_vendor(params):
    vendors = sheet_to_objects('vendors')
    existing = next((v for v in vendors if v.get('name') == params.get('name')), None)
    if existing:
        update_sheet_row('vendors', existing['id'], {
            'email': params.get('email', ''),
            'default_expense_head': params.get('default_expense_head', ''),
            'email_subject': params.get('email_subject', '')
        })
        return {'success': True, 'message': 'Vendor updated'}
    append_sheet_row('vendors', {
        'id': new_id(), 'name': params.get('name', ''),
        'email': params.get('email', ''),
        'default_expense_head': params.get('default_expense_head', ''),
        'email_subject': params.get('email_subject', '')
    })
    return {'success': True, 'message': 'Vendor added'}

def bulk_save_vendors(params):
    existing = sheet_to_objects('vendors')
    added = updated = 0
    for v in params.get('vendors', []):
        found = next((e for e in existing if e.get('name') == v.get('name')), None)
        if found:
            update_sheet_row('vendors', found['id'], {
                'default_expense_head': v.get('default_expense_head', ''),
                'email_subject': v.get('email_subject', '')
            })
            updated += 1
        else:
            append_sheet_row('vendors', {
                'id': new_id(), 'name': v.get('name', ''), 'email': '',
                'default_expense_head': v.get('default_expense_head', ''),
                'email_subject': v.get('email_subject', '')
            })
            added += 1
    return {'success': True, 'message': f'{added} added, {updated} updated'}

def delete_vendor(params):
    delete_sheet_row('vendors', params.get('id'))
    return {'success': True}

# ── Expense Heads ─────────────────────────────────────────────────────────────

def get_expense_heads():
    return {'success': True, 'expenseHeads': sheet_to_objects('expense_heads')}

def get_expense_heads_list():
    return [h.get('name', '') for h in sheet_to_objects('expense_heads')]

def add_expense_head(params):
    heads = sheet_to_objects('expense_heads')
    if any(h.get('name') == params.get('name') for h in heads):
        return {'success': False, 'message': 'Already exists'}
    append_sheet_row('expense_heads', {'id': new_id(), 'name': params.get('name', '')})
    return {'success': True}

def delete_expense_head(params):
    delete_sheet_row('expense_heads', params.get('id'))
    return {'success': True}

# ── Settings ──────────────────────────────────────────────────────────────────

def get_settings():
    s = {row.get('key'): str(row.get('value', '')) for row in sheet_to_objects('settings') if row.get('key')}
    vendors      = sheet_to_objects('vendors')
    expense_heads = sheet_to_objects('expense_heads')
    return {'success': True, 'settings': s, 'vendors': vendors,
            'expenseHeads': expense_heads, 'hasTemplate': bool(s.get('TEMPLATE_FILE_ID'))}

def save_settings(params):
    updates = params.get('settings', {})
    result  = get_sheets().spreadsheets().values().get(spreadsheetId=sid(), range='settings').execute()
    values  = result.get('values', [])
    for key, value in updates.items():
        found = False
        for i, row in enumerate(values[1:], start=2):
            if row and row[0] == key:
                get_sheets().spreadsheets().values().update(
                    spreadsheetId=sid(), range=f'settings!B{i}',
                    valueInputOption='RAW', body={'values': [[str(value)]]}
                ).execute()
                found = True
                break
        if not found:
            append_sheet_row('settings', {'key': key, 'value': str(value)})
    return {'success': True, 'message': 'Settings saved'}

# ── Payment Batches ───────────────────────────────────────────────────────────

def create_batch(invoice_ids, sent_by, subject_line):
    batch_id  = new_id()
    batch_ref = 'BATCH-' + batch_id
    append_sheet_row('payment_batches', {
        'id': batch_id, 'batch_ref': batch_ref,
        'invoice_ids':    json.dumps(invoice_ids),
        'sent_at':        datetime.now().isoformat(),
        'sent_by':        sent_by or '',
        'subject_line':   subject_line or '',
        'gmail_thread_id': '',
        'current_level':  1,
        'status':         'approval1',
        'completed_at':   ''
    })
    return {'id': batch_id, 'batchRef': batch_ref}

def get_all_batches():
    return sheet_to_objects('payment_batches')

def get_batch_by_id(batch_id):
    return next((b for b in get_all_batches() if str(b.get('id')) == str(batch_id)), None)

def get_approval_events(batch_id):
    return [e for e in sheet_to_objects('approval_events') if str(e.get('batch_id')) == str(batch_id)]

def add_approval_event(batch_id, level, status, approver_email, approver_name):
    append_sheet_row('approval_events', {
        'id': new_id(), 'batch_id': str(batch_id), 'level': level, 'status': status,
        'sent_at': datetime.now().isoformat(), 'responded_at': '',
        'approver_email': approver_email or '', 'approver_name': approver_name or '',
        'reply_snippet': ''
    })

def get_tracking():
    batches     = get_all_batches()
    all_invoices = sheet_to_objects('invoices')
    result = []
    for b in reversed(batches):
        ids      = json.loads(b.get('invoice_ids', '[]'))
        invoices = [i for i in all_invoices if str(i.get('id')) in [str(x) for x in ids]]
        events   = get_approval_events(b['id'])
        result.append({**b, 'invoices': invoices, 'events': events})
    return {'success': True, 'batches': result}

def get_tracking_detail(params):
    inv = get_invoice_by_id(params.get('id'))
    if not inv:
        return {'success': False, 'message': 'Invoice not found'}
    events = batch = None
    if inv.get('batch_id'):
        events = get_approval_events(inv['batch_id'])
        batch  = get_batch_by_id(inv['batch_id'])
    return {'success': True, 'invoice': inv, 'events': events or [], 'batch': batch}
