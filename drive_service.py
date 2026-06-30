import io
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload, MediaIoBaseDownload
from database import get_credentials


def _svc():
    return build('drive', 'v3', credentials=get_credentials())


def upload_file(file_bytes: bytes, file_name: str, mime_type: str, folder_id: str):
    metadata = {'name': file_name, 'parents': [folder_id]}
    media    = MediaIoBaseUpload(io.BytesIO(file_bytes), mimetype=mime_type, resumable=True)
    f = _svc().files().create(body=metadata, media_body=media, fields='id,webViewLink').execute()
    _svc().permissions().create(fileId=f['id'], body={'type': 'anyone', 'role': 'reader'}).execute()
    return f['id'], f.get('webViewLink', '')


def download_file(file_id: str) -> bytes:
    request = _svc().files().get_media(fileId=file_id)
    buf = io.BytesIO()
    dl  = MediaIoBaseDownload(buf, request)
    done = False
    while not done:
        _, done = dl.next_chunk()
    buf.seek(0)
    return buf.read()


def trash_file(file_id: str):
    _svc().files().update(fileId=file_id, body={'trashed': True}).execute()
