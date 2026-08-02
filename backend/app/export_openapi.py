"""Export the runtime FastAPI contract for assignment evidence and CI drift checks."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from .main import app


def main() -> None:
    output = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/openapi.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(app.openapi(), indent=2) + "\n")
    print(f"OpenAPI written to {output}")


if __name__ == "__main__":
    main()
