$ErrorActionPreference = "Stop"
if (-not (Test-Path ".venv")) { py -3.12 -m venv .venv }
. .\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev,research]"
python tools\ai_harness\preflight.py
python -m unittest discover -s tests -v
python -m ov1 status
Write-Host "OV1 bootstrap complete. Live trading remains disabled."
