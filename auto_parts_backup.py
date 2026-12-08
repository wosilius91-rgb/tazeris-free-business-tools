"""Administrator-only portable data backup; no credentials or sessions exported."""
import hashlib
import json
import shutil
import tempfile
from threading import BoundedSemaphore
from zipfile import ZipFile, ZIP_DEFLATED, ZIP_STORED
import auto_parts_storage as store

_BACKUP_SLOT = BoundedSemaphore(1)
_TABLES = ("auto_parts_inventory", "auto_parts_external_listings", "auto_parts_listing_jobs", "auto_parts_valuation_queue", "auto_parts_cashbook", "auto_parts_cashbook_audit", "auto_parts_cost_audit", "auto_parts_sale_audit", "auto_parts_business_settings", "auto_parts_inquiries",
           "auto_parts_radar_config", "auto_parts_radar_groups", "auto_parts_radar_items")
_MIME_EXT = {"image/jpeg":"jpg", "image/png":"png", "image/webp":"webp"}

def write_archive(conn, target):
    # A consistent snapshot even if a sale or image upload occurs during export.
    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    manifest = {"format":"tazeris-auto-parts-backup-v1", "tables":{}, "images":0}
    with ZipFile(target, "w", compression=ZIP_DEFLATED, allowZip64=True) as archive:
        for index, table in enumerate(_TABLES):
            exists = conn.execute("SELECT to_regclass(%s)", ("public."+table,)).fetchone()[0]
            if not exists:
                if index == 0:
                    raise RuntimeError("Inventory table missing")
                manifest["tables"][table] = None
                continue
            count = 0
            # The table identifiers come exclusively from the constant above.
            with conn.cursor(name="backup_rows_"+str(index)) as cursor:
                cursor.itersize = 32
                cursor.execute("SELECT row_to_json(t)::text FROM public."+table+" AS t")
                with archive.open(table+".jsonl", "w", force_zip64=True) as entry:
                    for (line,) in cursor:
                        entry.write(line.encode("utf-8")+b"\n")
                        count += 1
            manifest["tables"][table] = count
        with conn.cursor(name="backup_images") as cursor:
            cursor.itersize = 1
            cursor.execute("SELECT id,mime,data,created_at FROM public.auto_parts_images")
            # Image metadata is streamed to a separate file because a zip cannot
            # write two members simultaneously. Raw image bytes remain unchanged.
            with tempfile.TemporaryFile() as metadata:
                for key,mime,data,created_at in cursor:
                    raw = bytes(data)
                    if mime not in _MIME_EXT or hashlib.sha256(raw).hexdigest() != key:
                        raise ValueError("Invalid stored image; backup aborted")
                    filename = "images/"+key+"."+_MIME_EXT[mime]
                    archive.writestr(filename,raw,compress_type=ZIP_STORED)
                    metadata.write((json.dumps(dict(id=key,mime=mime,file=filename,
                        created_at=created_at.isoformat()),ensure_ascii=False)+"\n").encode("utf-8"))
                    manifest["images"] += 1
                metadata.seek(0)
                with archive.open("images.jsonl","w",force_zip64=True) as entry:
                    shutil.copyfileobj(metadata,entry)
        archive.writestr("manifest.json",json.dumps(manifest,ensure_ascii=False,indent=2))
    return manifest

def send_backup(h, reply):
    if not _BACKUP_SLOT.acquire(blocking=False):
        reply(h,429,{"error":"Kita atsarginė kopija jau ruošiama."})
        return
    try:
        # Temporary local storage is used only while generating the download.
        # Nothing is persisted to Render's ephemeral filesystem.
        with tempfile.TemporaryFile() as target:
            with store.connection() as conn:
                write_archive(conn,target)
            size = target.tell()
            target.seek(0)
            h.send_response(200)
            h.send_header("Content-Type","application/zip")
            h.send_header("Content-Disposition",'attachment; filename="autovalta-backup.zip"')
            h.send_header("Cache-Control","no-store, private")
            h.send_header("X-Content-Type-Options","nosniff")
            h.send_header("Content-Length",str(size))
            h.end_headers()
            try:
                shutil.copyfileobj(target,h.wfile, length=64*1024)
            except (BrokenPipeError,ConnectionResetError):
                pass
    finally:
        _BACKUP_SLOT.release()
