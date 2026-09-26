#!/usr/bin/env bash
set -euo pipefail
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -e ".[dev,research]"
python tools/ai_harness/preflight.py
python -m unittest discover -s tests -v
python -m ov1 status
