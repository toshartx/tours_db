"""Export the generated OpenAPI/Swagger schema to docs/openapi.json.

Usage (from repo root):
    cd backend && python scripts/export_openapi.py ../docs/openapi.json
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.main import app  # noqa: E402

output = Path(sys.argv[1] if len(sys.argv) > 1 else "../docs/openapi.json")
output.parent.mkdir(parents=True, exist_ok=True)
output.write_text(json.dumps(app.openapi(), ensure_ascii=False, indent=2), encoding="utf-8")
print(f"OpenAPI written to {output}")
