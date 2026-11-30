BL Extractor

Files:
- main.py: FastAPI API, validated JSON audit storage, static serving
- extractor.py: OVH multimodal extraction (API key is read only from environment)
- index.html: split preview/review UI with editable fields and per-item verification
- requirements.txt: Python dependencies

Configuration (PowerShell):
  $env:OVH_API_KEY = "YOUR_NEW_OVH_API_KEY"
  $env:OVH_URL = "https://oai.endpoints.kepler.ai.cloud.ovh.net/v1/chat/completions"
  $env:OVH_MODEL = "Qwen3.8-27B"
  uvicorn main:app --host 0.0.0.0 --port 8000

Configuration (Linux):
  export OVH_API_KEY="YOUR_NEW_OVH_API_KEY"
  export OVH_URL="https://oai.endpoints.kepler.ai.cloud.ovh.net/v1/chat/completions"
  export OVH_MODEL="Qwen3.8-27B"
  uvicorn main:app --host 0.0.0.0 --port 8000

Open http://localhost:8000

Validated records are written to ./validated/ by default. Set VALIDATED_DIR to change it.
The UI is served from ./static/index.html when present; otherwise from the project root index.html.

IMPORTANT SECURITY NOTE:
The previous extractor.py contained an OVH API credential in source code. Revoke/rotate that key in OVH and use the new key only in the OVH_API_KEY environment variable. Do not commit .env files or API keys.
