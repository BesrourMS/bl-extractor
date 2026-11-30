import base64
import json
import mimetypes
import os
import re
from pathlib import Path

import requests
from PIL import Image, ImageFilter, ImageOps

# =====================================================
# CONFIGURATION (environment variables)
# =====================================================

API_KEY = os.environ.get("OVH_API_KEY")
URL = os.environ.get(
    "OVH_URL",
    "https://oai.endpoints.kepler.ai.cloud.ovh.net/v1/chat/completions",
)
MODEL = os.environ.get("OVH_MODEL", "Qwen3.8-27B")
DPI = int(os.environ.get("PDF_DPI", "200"))
PREPROCESS = os.environ.get("PREPROCESS", "1") == "1"
MAX_PAGES = int(os.environ.get("MAX_PAGES", "10"))

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
ALLOWED_SUFFIXES = IMAGE_SUFFIXES | {".pdf"}


# =====================================================
# IMAGE PREPROCESSING
# =====================================================

def preprocess_image(src, dst):
    img = ImageOps.exif_transpose(Image.open(src)).convert("L")

    if img.width < 1600:
        ratio = 1600 / img.width
        img = img.resize((1600, int(img.height * ratio)), Image.LANCZOS)

    img = ImageOps.autocontrast(img, cutoff=1)
    img = img.filter(ImageFilter.SHARPEN)
    img.save(dst)
    return dst


# =====================================================
# PDF / IMAGE INPUT PREPARATION
# =====================================================

def prepare_input(path: Path, workdir: Path, dpi=DPI, preprocess=PREPROCESS):
    if not path.is_file():
        raise FileNotFoundError(f"Input file not found: {path}")

    workdir.mkdir(parents=True, exist_ok=True)
    suffix = path.suffix.lower()

    if suffix != ".pdf":
        if suffix not in IMAGE_SUFFIXES:
            raise ValueError(f"Unsupported input type: {suffix}")
        if not preprocess:
            return [path]
        cleaned = workdir / "clean_page_1.png"
        preprocess_image(str(path), str(cleaned))
        return [cleaned]

    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(str(path))
    pages = []
    try:
        for i in range(min(len(pdf), MAX_PAGES)):
            raw = workdir / f"raw_page_{i + 1}.png"
            pdf[i].render(scale=dpi / 72).to_pil().convert("RGB").save(raw)

            if preprocess:
                cleaned = workdir / f"clean_page_{i + 1}.png"
                preprocess_image(str(raw), str(cleaned))
                pages.append(cleaned)
            else:
                pages.append(raw)
    finally:
        pdf.close()

    return pages


# =====================================================
# PROMPT
# =====================================================

PROMPT = """
Extract all information from this Tunisian Bon de Livraison.

Return a valid JSON object using exactly this structure:

{
  "document_type": "delivery_note",
  "currency": "TND",
  "supplier": {
    "name": null,
    "address": null,
    "tax_id": null,
    "commercial_register": null,
    "email": null,
    "phones": []
  },
  "document": {
    "number": null,
    "date": null,
    "page": null,
    "total_pages": null
  },
  "items": [
    {
      "reference": null,
      "description": null,
      "quantity": null,
      "unit_price_ht": null,
      "discount_percent": null,
      "vat_rate": null,
      "amount_ht": null
    }
  ],
  "totals": {
    "total_ht": null,
    "total_vat": null,
    "total_ttc": null
  },
  "vat_breakdown": [
    {
      "rate": null,
      "taxable_base": null,
      "vat_amount": null
    }
  ]
}

RULES:
- Extract the supplier information.
- Extract every product row.
- Preserve references and descriptions.
- Extract REM as discount percentage.
- Extract original printed amounts.
- Do not calculate or modify financial values.
- Use null for missing or unreadable values.
- Use numeric values for quantities, prices and percentages.
- Dates must use YYYY-MM-DD format.
- Do not invent information.
- Return JSON only.
"""


# =====================================================
# API REQUEST
# =====================================================

def _parse_json(content: str):
    content = content.strip()
    # Safety net if the model wraps the JSON in a code fence
    content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content)
    return json.loads(content)


def extract_page(image_path: Path):
    if not API_KEY:
        raise RuntimeError("OVH_API_KEY is not configured on the server.")

    image_data = Path(image_path).read_bytes()
    mime_type, _ = mimetypes.guess_type(str(image_path))
    mime_type = mime_type or "image/jpeg"
    encoded_image = f"data:{mime_type};base64,{base64.b64encode(image_data).decode()}"

    payload = {
        "max_tokens": 8192,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": PROMPT},
                    {"type": "image_url", "image_url": {"url": encoded_image}},
                ],
            }
        ],
        "model": MODEL,
        "temperature": 0.1,
        "top_p": 0.9,
        "stream": False,
        "response_format": {"type": "json_object"},
    }

    response = requests.post(
        URL,
        json=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {API_KEY}",
        },
        timeout=180,
    )
    response.raise_for_status()

    choice = response.json()["choices"][0]
    content = choice.get("message", {}).get("content")
    if not content:
        raise ValueError(f"No JSON content. Finish reason: {choice.get('finish_reason')}")

    return _parse_json(content)


# =====================================================
# MULTI-PAGE MERGE
# =====================================================

def _is_empty_item(item):
    return not any(v not in (None, "") for v in (item or {}).values())


def merge_pages(results):
    """Page 1 provides supplier/document; items are concatenated;
    totals and VAT breakdown come from the last page that has them."""
    merged = results[0]
    merged.setdefault("items", [])
    merged.setdefault("totals", {})
    merged.setdefault("supplier", {})

    for page in results[1:]:
        merged["items"].extend(page.get("items") or [])

        for key, value in (page.get("totals") or {}).items():
            if value is not None:
                merged["totals"][key] = value

        if any(v.get("rate") is not None for v in page.get("vat_breakdown") or []):
            merged["vat_breakdown"] = page["vat_breakdown"]

        for key, value in (page.get("supplier") or {}).items():
            if merged["supplier"].get(key) in (None, "", []) and value not in (None, "", []):
                merged["supplier"][key] = value

    merged["items"] = [i for i in merged["items"] if not _is_empty_item(i)]
    merged.setdefault("document", {})["total_pages"] = len(results)
    return merged


# =====================================================
# PUBLIC ENTRY POINT
# =====================================================

def extract_document(path: Path, workdir: Path):
    pages = prepare_input(path, workdir)
    return merge_pages([extract_page(p) for p in pages])
