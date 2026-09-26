$ErrorActionPreference = "Stop"
. .\.venv\Scripts\Activate.ps1
python -m ov1 validate-config
python -m ov1 paper --once
