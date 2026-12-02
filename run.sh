#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
python3 -c "import uvicorn, fastapi" 2>/dev/null || pip install -r requirements.txt
python3 -m uvicorn server:app --host 0.0.0.0 --port 8001
