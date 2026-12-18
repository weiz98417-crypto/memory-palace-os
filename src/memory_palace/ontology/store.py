"""SPARQL store adapters: Oxigraph HTTP (deployment) and in-process (tests).

The RDF graph is a derived projection. This module never writes PostgreSQL.
"""

from __future__ import annotations

import os
from typing import Any

DEFAULT_OXIGRAPH_URL = "http://localhost:7878/store"


def _query_url(base_url: str) -> str:
    base = base_url.rstrip("/")
    if base.endswith("/store"):
        return base[: -len("/store")] + "/query"
    return base + "/query"


def _update_url(base_url: str) -> str:
    base = base_url.rstrip("/")
    if base.endswith("/store"):
        return base[: -len("/store")] + "/update"
    return base + "/update"


class OxigraphHttpStore:
    """Oxigraph HTTP store (SPARQL 1.1 Query / Graph Store HTTP Protocol)."""

    def __init__(self, base_url: str | None = None, *, timeout: float = 30.0) -> None:
        self.base_url = (base_url or os.environ.get("OXIGRAPH_URL") or DEFAULT_OXIGRAPH_URL).rstrip("/")
        self.timeout = timeout

    @property
    def store_url(self) -> str:
        return self.base_url if self.base_url.endswith("/store") else self.base_url + "/store"

    @property
    def query_url(self) -> str:
        return _query_url(self.base_url)

    @property
    def update_url(self) -> str:
        return _update_url(self.base_url)

    async def replace(self, ttl: str) -> None:
        """Replace the whole store content with a fresh Turtle export."""
        import httpx

        # trust_env=False: the store is a local/internal service and must not go
        # through a desktop or OS HTTP proxy.
        async with httpx.AsyncClient(timeout=self.timeout, trust_env=False) as client:
            await client.post(
                self.update_url,
                content=b"CLEAR ALL",
                headers={"Content-Type": "application/sparql-update"},
            )
            response = await client.put(
                self.store_url,
                content=ttl.encode("utf-8"),
                headers={"Content-Type": "text/turtle"},
            )
            response.raise_for_status()

    async def query(self, sparql: str) -> list[dict[str, Any]]:
        import httpx

        async with httpx.AsyncClient(timeout=self.timeout, trust_env=False) as client:
            response = await client.post(
                self.query_url,
                content=sparql.encode("utf-8"),
                headers={
                    "Content-Type": "application/sparql-query",
                    "Accept": "application/sparql-results+json",
                },
            )
            response.raise_for_status()
            payload = response.json()
        return bindings_from_sparql_json(payload)

    async def dump_turtle(self) -> str:
        """Return the whole store serialized as Turtle via a CONSTRUCT dump."""
        import httpx

        query = "CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o }"
        async with httpx.AsyncClient(timeout=self.timeout, trust_env=False) as client:
            response = await client.post(
                self.query_url,
                content=query.encode("utf-8"),
                headers={
                    "Content-Type": "application/sparql-query",
                    "Accept": "text/turtle",
                },
            )
            response.raise_for_status()
            return response.text


def bindings_from_sparql_json(payload: dict[str, Any]) -> list[dict[str, Any]]:
    variables = payload.get("head", {}).get("vars", [])
    rows: list[dict[str, Any]] = []
    for binding in payload.get("results", {}).get("bindings", []):
        row: dict[str, Any] = {}
        for variable in variables:
            cell = binding.get(variable)
            row[variable] = cell.get("value") if isinstance(cell, dict) else None
        rows.append(row)
    return rows


class InMemorySparqlStore:
    """In-process Oxigraph store backed by pyoxigraph (no server needed)."""

    def __init__(self) -> None:
        import pyoxigraph

        self._pyoxigraph = pyoxigraph
        self._store = pyoxigraph.Store()
        self._ttl = ""

    async def replace(self, ttl: str) -> None:
        self._store = self._pyoxigraph.Store()
        self._store.load(ttl.encode("utf-8"), self._pyoxigraph.RdfFormat.TURTLE)
        self._ttl = ttl

    async def dump_turtle(self) -> str:
        return self._ttl

    async def query(self, sparql: str) -> list[dict[str, Any]]:
        results = self._store.query(sparql)
        variables = [variable.value for variable in results.variables]
        rows: list[dict[str, Any]] = []
        for solution in results:
            row: dict[str, Any] = {}
            for variable in variables:
                term = solution[variable]
                row[variable] = term.value if term is not None else None
            rows.append(row)
        return rows


def store_from_env() -> Any:
    """Pick Oxigraph HTTP when OXIGRAPH_URL is configured, else in-process."""
    if (os.environ.get("OXIGRAPH_URL") or "").strip():
        return OxigraphHttpStore()
    return InMemorySparqlStore()


__all__ = [
    "OxigraphHttpStore",
    "InMemorySparqlStore",
    "bindings_from_sparql_json",
    "store_from_env",
]
