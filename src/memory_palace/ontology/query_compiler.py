"""Deterministic compiler/executor for validated ontology query IR.

Identifiers (tables/columns) come exclusively from ``ontology/mapping.yaml``
and are checked against a strict identifier pattern; every user/model value is
bound as a SQL parameter. Queries are read-only, always tenant-scoped by
``venue_id`` and capped by ``limit`` (max 50).
"""

from __future__ import annotations

import time
from typing import Any

from .query_ir import build_query_catalog, validate_query_ir

_PREFERRED_DISPLAY = (
    "title",
    "name",
    "description",
    "normalized_query",
    "query_text",
    "display_name",
    "summary",
    "lifecycle",
    "status",
    "priority",
    "severity",
    "business_id",
)


def _escape_like(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )


def _default_fields(info: dict[str, Any]) -> list[str]:
    fields = list(info["fields"].keys())
    ordered: list[str] = []
    key_attr = info.get("key_attr")
    if key_attr in fields:
        ordered.append(key_attr)
    for candidate in _PREFERRED_DISPLAY:
        if candidate in fields and candidate not in ordered:
            ordered.append(candidate)
    for attr in fields:
        if attr not in ordered:
            ordered.append(attr)
    return ordered[:8]


def compile_query(
    ir: dict[str, Any],
    *,
    venue_id: str,
    now: float | None = None,
    catalog: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Validate IR and compile to a tenant-scoped, parameterized SQL query."""
    catalog = catalog if catalog is not None else build_query_catalog()
    normalized = validate_query_ir(ir, catalog)
    info = catalog[normalized["class"]]
    table = info["table"]
    columns = info["fields"]

    params: list[Any] = []
    where: list[str] = []
    if table == "venues":
        venue_column = columns.get("venue_id") or "id"
    else:
        venue_column = "venue_id"
    where.append(f"{venue_column} = ?")
    params.append(venue_id)

    for item in normalized["filters"]:
        column = columns[item["field"]]
        op = item["op"]
        value = item["value"]
        if op == "eq":
            where.append(f"{column} = ?")
            params.append(value)
        elif op == "ne":
            where.append(f"{column} != ?")
            params.append(value)
        elif op in {"gt", "gte", "lt", "lte"}:
            sql_op = {"gt": ">", "gte": ">=", "lt": "<", "lte": "<="}[op]
            where.append(f"{column} {sql_op} ?")
            params.append(value)
        elif op in {"in", "not_in"}:
            placeholders = ", ".join("?" for _ in value)
            keyword = "IN" if op == "in" else "NOT IN"
            where.append(f"{column} {keyword} ({placeholders})")
            params.extend(value)
        elif op == "contains":
            where.append(f"{column} LIKE ? ESCAPE '\\'")
            params.append(f"%{_escape_like(str(value))}%")

    time_window = normalized.get("time_window")
    if time_window:
        column = columns[time_window["field"]]
        cutoff = (now if now is not None else time.time()) - float(
            time_window["last_hours"]
        ) * 3600.0
        where.append(f"{column} >= ?")
        params.append(cutoff)

    where_sql = " AND ".join(where)
    if normalized["aggregate"] == "count":
        sql = f"SELECT COUNT(*) AS total FROM {table} WHERE {where_sql}"
        return {
            "sql": sql,
            "params": tuple(params),
            "ir": normalized,
            "table": table,
            "class": normalized["class"],
            "aggregate": "count",
            "selected_fields": [],
        }

    selected_fields = normalized.get("fields") or _default_fields(info)
    select_sql = ", ".join(
        f"{columns[attr]} AS {attr}" for attr in selected_fields
    )
    order_sql = ""
    order_by = normalized.get("order_by")
    if order_by:
        order_column = columns[order_by["field"]]
        direction = "DESC" if order_by["direction"] == "desc" else "ASC"
        order_sql = f" ORDER BY {order_column} {direction}"
    elif info.get("pk"):
        order_sql = f" ORDER BY {info['pk']} DESC"
    limit = int(normalized["limit"])
    sql = (
        f"SELECT {select_sql} FROM {table} WHERE {where_sql}"
        f"{order_sql} LIMIT {limit}"
    )
    return {
        "sql": sql,
        "params": tuple(params),
        "ir": normalized,
        "table": table,
        "class": normalized["class"],
        "aggregate": "list",
        "selected_fields": selected_fields,
    }


async def execute_compiled(database: Any, compiled: dict[str, Any]) -> dict[str, Any]:
    """Execute a compiled query against the read/write database abstraction."""
    if compiled["aggregate"] == "count":
        row = await database.fetch_one(compiled["sql"], compiled["params"])
        total = int(dict(row).get("total") or 0) if row is not None else 0
        return {"total": total, "rows": []}
    raw_rows = await database.fetch_all(compiled["sql"], compiled["params"])
    rows = [dict(row) for row in raw_rows or []]
    return {
        "total": len(rows),
        "rows": rows,
        "truncated": len(rows) >= int(compiled["ir"]["limit"]),
    }


async def execute_query(
    database: Any,
    ir: dict[str, Any],
    *,
    venue_id: str,
    now: float | None = None,
    catalog: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Validate → compile → execute one ontology query IR."""
    compiled = compile_query(ir, venue_id=venue_id, now=now, catalog=catalog)
    result = await execute_compiled(database, compiled)
    return {"compiled": compiled, "result": result}


__all__ = ["compile_query", "execute_compiled", "execute_query"]
