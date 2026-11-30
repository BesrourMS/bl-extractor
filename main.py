import json
import os
import re
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

import requests
from fastapi import Body, FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

import extractor

MAX_UPLOAD_MB = 15
BASE_DIR = Path(__file__).parent

app = FastAPI(title="BL Extractor API")

# Only needed if the UI is hosted on another domain: CORS_ORIGINS="https://app.exemple.tn,https://autre.tn"
_origins = [o.strip() for o in os.environ.get("CORS_ORIGINS", "").split(",") if o.strip()]
if _origins:
    app.add_middleware(CORSMiddleware, allow_origins=_origins, allow_methods=["*"], allow_headers=["*"])


@app.get("/api/health")
def health():
    return {"status": "ok"}


# Plain `def` so FastAPI runs it in a thread pool: the OCR call is blocking.
@app.post("/api/extract")
def extract(file: UploadFile = File(...)):
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in extractor.ALLOWED_SUFFIXES:
        raise HTTPException(
            415, "Format non supporté. Utilisez un PDF, PNG, JPG, WEBP ou TIFF."
        )

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        src = tmp_dir / f"upload{suffix}"

        size = 0
        with open(src, "wb") as out:
            while chunk := file.file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_UPLOAD_MB * 1024 * 1024:
                    raise HTTPException(413, f"Fichier trop volumineux (max {MAX_UPLOAD_MB} Mo).")
                out.write(chunk)

        try:
            return extractor.extract_document(src, tmp_dir / "work")
        except requests.HTTPError as exc:
            # Keep the upstream diagnostic visible during setup/debugging.
            # Never log or return request headers (they contain the API key).
            upstream = exc.response
            status = upstream.status_code if upstream is not None else "inconnu"
            try:
                detail = upstream.text[:1200] if upstream is not None else str(exc)
            except Exception:
                detail = str(exc)
            raise HTTPException(
                502,
                f"OVH AI Endpoints a renvoyé HTTP {status}. Détail : {detail or 'aucun détail fourni'}"
            )
        except requests.RequestException:
            raise HTTPException(504, "Le service d'extraction ne répond pas. Réessayez.")
        except ValueError as exc:
            raise HTTPException(422, f"Lecture impossible : {exc}")
        except RuntimeError as exc:
            raise HTTPException(500, str(exc))


VALIDATED_DIR = Path(os.environ.get("VALIDATED_DIR", BASE_DIR / "validated"))


@app.post("/api/validate")
def validate(payload: dict = Body(...)):
    """Stores final data together with the original extraction and review audit."""
    # New UI sends an audit envelope; accept the old flat payload too.
    is_envelope = isinstance(payload.get("data"), dict)
    data = payload["data"] if is_envelope else payload
    if not isinstance(data.get("items"), list):
        raise HTTPException(422, "Document invalide : liste d'articles manquante.")

    number = (data.get("document") or {}).get("number") or "sans-numero"
    safe_number = re.sub(r"[^A-Za-z0-9_-]+", "_", str(number))[:50]
    now = datetime.now(timezone.utc)
    doc_id = f"{now:%Y%m%dT%H%M%S}_{safe_number}_{uuid.uuid4().hex[:6]}"

    VALIDATED_DIR.mkdir(parents=True, exist_ok=True)
    record = {
        "id": doc_id,
        "validated_at": now.isoformat(),
        "file_name": payload.get("file_name") if is_envelope else None,
        "original_extraction": payload.get("original") if is_envelope else None,
        "changes": payload.get("changes", []) if is_envelope else [],
        "verified_items": payload.get("verified_items") if is_envelope else None,
        "data": data,
    }
    (VALIDATED_DIR / f"{doc_id}.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return {"status": "validated", "id": doc_id}


# Mounted last so /api/* routes take priority
STATIC_DIR = BASE_DIR / "static"
if not (STATIC_DIR / "index.html").is_file():
    STATIC_DIR = BASE_DIR
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
