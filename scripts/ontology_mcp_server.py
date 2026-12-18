"""Start the read-only Memory Palace OS ontology MCP server (stdio).

Environment:
- OXIGRAPH_URL: derived RDF graph store (default http://localhost:7878/store)
- MEMORY_PALACE_BASE_URL: API base for the incident relation graph
- MEMORY_PALACE_API_KEY: API key used for the incident relation graph endpoint
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.memory_palace.ontology.mcp_server import main

if __name__ == "__main__":
    main()
