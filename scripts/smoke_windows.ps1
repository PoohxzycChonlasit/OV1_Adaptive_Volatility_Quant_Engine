$ErrorActionPreference = "Stop"
. .\.venv\Scripts\Activate.ps1
python tools\ai_harness\preflight.py
python -m unittest discover -s tests -v
python -m ov1 smoke
