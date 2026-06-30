import re
import base64
from datetime import datetime

import httpx
import google.auth.transport.requests
from database import get_credentials


def _access_token() -> str:
    creds = get_credentials()
    creds.refresh(google.auth.transport.requests.Request())
    return creds.token


def extract_text(file_bytes: bytes, mime_type: str = 'application/pdf') -> str:
    b64 = base64.b64encode(file_bytes).decode()
    payload = {
        'requests': [{
            'image': {'content': b64},
            'features': [{'type': 'DOCUMENT_TEXT_DETECTION'}]
        }]
    }
    try:
        r = httpx.post(
            'https://vision.googleapis.com/v1/images:annotate',
            headers={'Authorization': f'Bearer {_access_token()}'},
            json=payload, timeout=60
        )
        return r.json().get('responses', [{}])[0].get('fullTextAnnotation', {}).get('text', '')
    except Exception as e:
        print(f'OCR error: {e}')
        return ''


# ── Date helpers ──────────────────────────────────────────────────────────────

MONTH_MAP = {'jan':1,'feb':2,'mar':3,'apr':4,'may':5,'jun':6,
             'jul':7,'aug':8,'sep':9,'oct':10,'nov':11,'dec':12}

def _parse_dmy(d, m, y):
    mon = MONTH_MAP.get(m.lower(), int(m)) if not m.isdigit() else int(m)
    yr  = int(y) + 2000 if len(y) == 2 else int(y)
    return f'{yr}-{mon:02d}-{int(d):02d}'

def normalize_date(raw: str) -> str:
    raw = (raw or '').strip().rstrip('.,')
    for pat, fn in [
        (r'(\d{1,2})[/\-](\d{1,2})[/\-](\d{4})',
         lambda m: f'{m.group(3)}-{m.group(2).zfill(2)}-{m.group(1).zfill(2)}'),
        (r'(\d{1,2})[\-\s]([A-Za-z]{3})[\-\s](\d{2,4})',
         lambda m: _parse_dmy(m.group(1), m.group(2), m.group(3))),
        (r'(\d{4})[/\-](\d{2})[/\-](\d{2})',
         lambda m: m.group(0).replace('/', '-')),
    ]:
        m = re.search(pat, raw)
        if m:
            try:
                val = fn(m)
                datetime.fromisoformat(val)
                return val
            except Exception:
                continue
    return ''


# ── Vendor name cleaning ──────────────────────────────────────────────────────

def clean_vendor(name: str) -> str:
    name = re.sub(r'\(.*?\)', '', name)
    name = re.sub(r'\[.*?\]', '', name)
    name = re.sub(r'https?://\S+', '', name)
    name = re.sub(r'www\.\S+', '', name, flags=re.IGNORECASE)
    name = re.sub(r'[.,\s]+$', '', name)
    return name.strip()


# ── Field extraction ──────────────────────────────────────────────────────────

def parse_invoice_fields(text: str, vendors_list=None, vendors_full=None) -> dict:
    lines = [l.strip() for l in text.split('\n') if l.strip()]
    result = {}

    # Invoice number
    for pat in [
        r'Invoice\s*(?:No|Number|#)[:\s.#]*([A-Z0-9][A-Z0-9/\-]{3,})',
        r'Bill\s*(?:No|Number)[:\s.]*([A-Z0-9][A-Z0-9/\-]{3,})',
        r'(?:Tax Invoice|Invoice)[:\s]+([A-Z0-9/\-]{5,})',
        r'\b([A-Z]{2,5}\d{6,})\b',
    ]:
        m = re.search(pat, text, re.IGNORECASE)
        if m and m.group(1).upper() not in ('PAN', 'GSTIN', 'INVOICE', 'BILL'):
            result['invoice_no'] = m.group(1)
            break

    # Invoice date
    for pat in [
        r'Invoice\s*Date[:\s]*([0-9A-Za-z,\s/\-]{5,20})',
        r'Bill\s*Date[:\s]*([0-9A-Za-z,\s/\-]{5,20})',
        r'Date[:\s]*(\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4})',
        r'Date[:\s]*(\d{1,2}[\-\s][A-Za-z]{3}[\-\s]\d{2,4})',
    ]:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            d = normalize_date(m.group(1))
            if d:
                result['invoice_date'] = d
                break

    # Due date
    m = re.search(r'Due\s*Date[:\s]*([0-9A-Za-z,\s/\-]{5,20})', text, re.IGNORECASE)
    if m:
        d = normalize_date(m.group(1))
        if d:
            result['due_date'] = d

    # Total amount (invoice value)
    for pat in [
        r'(?:Grand\s*Total|Invoice\s*(?:Amount|Value)|Amount\s*Due|Total\s*Amount)[:\s]*(?:Rs\.?|INR|₹)?\s*([\d,]+(?:\.\d{2})?)',
        r'(?:Rs\.?|INR|₹)\s*([\d,]+(?:\.\d{2})?)',
    ]:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            try:
                amount = float(m.group(1).replace(',', ''))
                if amount > 0:
                    result['amount_numeric'] = amount
                    break
            except Exception:
                pass

    # GST amount
    m = re.search(r'(?:Total\s*(?:GST|Tax)|IGST|CGST\s*\+\s*SGST)[:\s]*(?:Rs\.?|INR|₹)?\s*([\d,]+(?:\.\d{2})?)', text, re.IGNORECASE)
    if m:
        try:
            result['gst_amount'] = float(m.group(1).replace(',', ''))
        except Exception:
            pass

    # Expense amount (taxable value)
    m = re.search(r'(?:Taxable\s*(?:Amount|Value)|Sub\s*Total|Basic\s*Amount)[:\s]*(?:Rs\.?|INR|₹)?\s*([\d,]+(?:\.\d{2})?)', text, re.IGNORECASE)
    if m:
        try:
            result['expense_amount'] = float(m.group(1).replace(',', ''))
        except Exception:
            pass

    # Derive expense_amount from total - gst if not found directly
    if 'amount_numeric' in result and 'gst_amount' in result and 'expense_amount' not in result:
        result['expense_amount'] = round(result['amount_numeric'] - result['gst_amount'], 2)

    # Vendor name from first non-empty line
    if lines:
        candidate = clean_vendor(lines[0])
        if len(candidate) > 3 and not any(kw in candidate.lower() for kw in ('invoice', 'bill', 'receipt', 'tax', 'gst')):
            result['vendor_name'] = candidate

    # Match vendor to known vendor list
    if vendors_list and result.get('vendor_name'):
        vname = result['vendor_name'].lower()
        for v in vendors_list:
            if v.lower() in vname or vname in v.lower():
                result['vendor_name'] = v
                break

    # Auto-fill expense head from vendor master
    if vendors_full and result.get('vendor_name'):
        found = next((v for v in vendors_full if v.get('name') == result['vendor_name']), None)
        if found and found.get('default_expense_head'):
            result['expense_head'] = found['default_expense_head']

    return result
