import os
import base64
import traceback
from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

import database as db
import drive_service as drive
import extractor
import email_service

app = FastAPI()
app.add_middleware(CORSMiddleware, allow_origins=['*'], allow_methods=['*'], allow_headers=['*'])


# ── Router ────────────────────────────────────────────────────────────────────

async def route(params: dict):
    action = params.get('action', '')
    try:
        if   action == 'getInvoices':        return db.get_invoices(params)
        elif action == 'getMetrics':         return db.get_metrics()
        elif action == 'uploadInvoice':      return await handle_upload(params)
        elif action == 'saveInvoice':        return db.save_invoice(params)
        elif action == 'updateStatus':       return db.update_invoice_status(params)
        elif action == 'getTrackingDetail':  return db.get_tracking_detail(params)
        elif action == 'sendForPayment':     return email_service.send_for_payment(params)
        elif action == 'getTracking':        return db.get_tracking()
        elif action == 'recordUTR':          return db.record_utr(params)
        elif action == 'sendReminder':       return email_service.send_reminder(params)
        elif action == 'getSettings':        return db.get_settings()
        elif action == 'saveSettings':       return db.save_settings(params)
        elif action == 'getVendors':         return db.get_vendors()
        elif action == 'saveVendor':         return db.save_vendor(params)
        elif action == 'bulkSaveVendors':    return db.bulk_save_vendors(params)
        elif action == 'deleteVendor':       return db.delete_vendor(params)
        elif action == 'getExpenseHeads':    return db.get_expense_heads()
        elif action == 'addExpenseHead':     return db.add_expense_head(params)
        elif action == 'deleteExpenseHead':  return db.delete_expense_head(params)
        elif action == 'uploadTemplate':     return await handle_template_upload(params)
        elif action == 'checkEmails':
            email_service.check_email_replies()
            return {'success': True, 'message': 'Email check complete'}
        elif action == 'ping':
            return {'success': True, 'message': 'Connected'}
        else:
            return {'success': False, 'message': f'Unknown action: {action}'}
    except Exception as e:
        print(f'Route error [{action}]: {e}\n{traceback.format_exc()}')
        return {'success': False, 'message': str(e)}


# ── Endpoints ─────────────────────────────────────────────────────────────────

@app.get('/')
async def handle_get(request: Request):
    params = dict(request.query_params)
    return JSONResponse(await route(params))

@app.post('/')
async def handle_post(request: Request):
    try:
        params = await request.json()
    except Exception:
        params = {}
    return JSONResponse(await route(params))

# Cloud Scheduler calls this endpoint every 10 minutes
@app.post('/cron/check-emails')
async def cron_check_emails():
    email_service.check_email_replies()
    return JSONResponse({'success': True})

@app.get('/health')
async def health():
    return {'status': 'ok'}


# ── Upload handlers ───────────────────────────────────────────────────────────

async def handle_upload(params: dict) -> dict:
    file_data  = params.get('data', '')
    file_name  = params.get('fileName', 'invoice.pdf')
    mime_type  = params.get('mimeType', 'application/pdf')
    file_bytes = base64.b64decode(file_data)

    folder_id = os.environ.get('DRIVE_FOLDER_ID', '')
    file_id, file_url = drive.upload_file(file_bytes, file_name, mime_type, folder_id)

    text = extractor.extract_text(file_bytes, mime_type)
    vendors_full = db.sheet_to_objects('vendors')
    vendors_list = [v.get('name', '') for v in vendors_full]
    extracted    = extractor.parse_invoice_fields(text, vendors_list=vendors_list, vendors_full=vendors_full)

    return {
        'success':  True,
        'fileId':   file_id,
        'fileUrl':  file_url,
        'fileName': file_name,
        'extracted': extracted
    }

async def handle_template_upload(params: dict) -> dict:
    file_bytes = base64.b64decode(params.get('data', ''))
    file_name  = params.get('fileName', 'template.xlsx')
    folder_id  = os.environ.get('DRIVE_FOLDER_ID', '')

    old_id = db.get_setting('TEMPLATE_FILE_ID')
    if old_id:
        try: drive.trash_file(old_id)
        except Exception: pass

    file_id, _ = drive.upload_file(
        file_bytes, file_name,
        'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        folder_id
    )
    db.save_settings({'settings': {'TEMPLATE_FILE_ID': file_id}})
    return {'success': True, 'fileId': file_id, 'message': 'Template uploaded'}
