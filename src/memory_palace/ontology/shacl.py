"""SHACL validation of exported runtime facts against ontology-derived shapes.

Two execution engines validate the same generated constraints:

- ``validate_store`` (runtime default): translates the ontology's SHACL shape
  subset (key ``minCount``, datatype / enum ``in`` / numeric ``or``, relation
  ``class``) into one SPARQL query per class and runs it against the existing
  SPARQL store. This keeps live ``/ontology/audit`` and MCP audits fast on
  300k-triple venue graphs.
- ``validate_turtle`` (canonical): runs pySHACL over the exported Turtle graph.
  Used in tests to prove both engines report the same violations on fixture
  graphs; available for offline validation of any exported TTL.
"""

from __future__ import annotations

from typing import Any

from .schema import INST_PREFIX, ONTO_PREFIX, load_ontology, ontology_version
from .shapes import SH_PREFIX, XSD_PREFIX, build_shapes_turtle

RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
VALIDATION_RESULT = f"{SH_PREFIX}ValidationResult"
_MAX_STORED_VIOLATIONS = 200

_SH_DATATYPE = "sh:DatatypeConstraintComponent"
_SH_OR = "sh:OrConstraintComponent"
_SH_IN = "sh:InConstraintComponent"
_SH_MINCOUNT = "sh:MinCountConstraintComponent"
_SH_CLASS = "sh:ClassConstraintComponent"

_DATATYPES = {
    "string": "xsd:string",
    "integer": "xsd:integer",
    "decimal": "xsd:decimal",
    "boolean": "xsd:boolean",
    "date": "xsd:date",
    "datetime": "xsd:dateTime",
}


def _shorten(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    for prefix, short in (
        (ONTO_PREFIX, "mp:"),
        (INST_PREFIX, "mpi:"),
        (SH_PREFIX, "sh:"),
        (XSD_PREFIX, "xsd:"),
        ("http://www.w3.org/1999/02/22-rdf-syntax-ns#", "rdf:"),
        ("http://www.w3.org/2000/01/rdf-schema#", "rdfs:"),
    ):
        if text.startswith(prefix):
            return short + text[len(prefix) :]
    return text


def _sparql_literal(value: Any) -> str:
    text = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{text}"'


def _sort_violations(violations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        violations,
        key=lambda item: (
            str(item.get("focus_node") or ""),
            str(item.get("path") or ""),
            str(item.get("constraint") or ""),
        ),
    )


def _report(
    *,
    ok: bool,
    violation_count: int,
    violations: list[dict[str, Any]],
    shape_count: int,
    property_shape_count: int,
    engine: str,
    version: str,
) -> dict[str, Any]:
    return {
        "available": True,
        "engine": engine,
        "ok": bool(ok),
        "conforms": bool(ok),
        "violation_count": violation_count,
        "violations": violations,
        "truncated": violation_count > len(violations),
        "shape_count": shape_count,
        "property_shape_count": property_shape_count,
        "ontology_version": version,
    }


def build_validation_queries(
    path: str | None = None,
) -> list[dict[str, Any]]:
    """Generate one SPARQL SELECT per class implementing the SHACL constraints."""
    data = load_ontology(path)
    classes = data.get("classes") or {}
    slots = data.get("slots") or {}
    enums = data.get("enums") or {}
    queries: list[dict[str, Any]] = []

    for class_name in sorted(classes):
        spec = classes.get(class_name) or {}
        branches: list[str] = []

        for attr_name, attr in (spec.get("attributes") or {}).items():
            attr = attr or {}
            path_token = f"mp:{attr_name}"
            if attr.get("key"):
                branches.append(
                    f"{{ ?focus a mp:{class_name} . "
                    f"FILTER NOT EXISTS {{ ?focus mp:{attr_name} ?keyValue }} "
                    f"BIND({_sparql_literal(path_token)} AS ?path) "
                    f"BIND({_sparql_literal(_SH_MINCOUNT)} AS ?constraint) "
                    f'BIND("" AS ?value) }}'
                )
            range_name = str(attr.get("range") or "string")
            if range_name in enums:
                permissible = (
                    (enums.get(range_name) or {}).get("permissible_values") or {}
                ).keys()
                allowed = ", ".join(_sparql_literal(value) for value in permissible)
                filter_expr = (
                    f"(isLiteral(?value) && DATATYPE(?value) = xsd:string && "
                    f"STR(?value) IN ({allowed}))"
                )
                constraint = _SH_IN
            elif range_name in classes:
                filter_expr = (
                    f"(isIRI(?value) && EXISTS {{ ?value a mp:{range_name} }})"
                )
                constraint = _SH_CLASS
            elif range_name == "decimal":
                filter_expr = (
                    "(isLiteral(?value) && "
                    "DATATYPE(?value) IN (xsd:decimal, xsd:integer))"
                )
                constraint = _SH_OR
            else:
                datatype = _DATATYPES.get(range_name)
                if not datatype:
                    continue
                filter_expr = (
                    f"(isLiteral(?value) && DATATYPE(?value) = {datatype})"
                )
                constraint = _SH_DATATYPE
            branches.append(
                f"{{ ?focus a mp:{class_name} ; mp:{attr_name} ?value . "
                f"FILTER(!{filter_expr}) "
                f"BIND({_sparql_literal(path_token)} AS ?path) "
                f"BIND({_sparql_literal(constraint)} AS ?constraint) }}"
            )

        for slot_name in spec.get("slots") or []:
            slot = slots.get(slot_name) or {}
            range_name = str(slot.get("range") or "")
            if range_name not in classes:
                continue
            branches.append(
                f"{{ ?focus a mp:{class_name} ; mp:{slot_name} ?value . "
                f"FILTER(!(isIRI(?value) && EXISTS {{ ?value a mp:{range_name} }})) "
                f"BIND({_sparql_literal(f'mp:{slot_name}')} AS ?path) "
                f"BIND({_sparql_literal(_SH_CLASS)} AS ?constraint) }}"
            )

        if not branches:
            continue
        query = (
            f"PREFIX mp: <{ONTO_PREFIX}>\n"
            f"PREFIX xsd: <{XSD_PREFIX}>\n"
            "SELECT ?focus ?path ?constraint ?value WHERE {\n  "
            + "\n  UNION\n  ".join(branches)
            + "\n}"
        )
        queries.append({"class": class_name, "query": query})
    return queries


def _fast_message(constraint: str, path: str | None, value: Any) -> str:
    suffix = f" (value={str(value)[:60]})" if value not in (None, "") else ""
    if constraint == _SH_MINCOUNT:
        return f"Less than 1 value for {path} (key attribute is required)"
    if constraint == _SH_IN:
        return f"Value is not in the allowed enum set for {path}{suffix}"
    if constraint == _SH_DATATYPE:
        return f"Value does not have the expected datatype for {path}{suffix}"
    if constraint == _SH_OR:
        return f"Value is not numeric (xsd:decimal or xsd:integer) for {path}{suffix}"
    if constraint == _SH_CLASS:
        return f"Value does not have the expected class for {path}{suffix}"
    return f"Constraint {constraint} violated for {path}{suffix}"


def _shape_counts(data: dict[str, Any]) -> tuple[int, int]:
    classes = data.get("classes") or {}
    node_count = len(classes)
    property_count = sum(
        len((spec or {}).get("attributes") or {})
        + len((spec or {}).get("slots") or [])
        for spec in classes.values()
    )
    return node_count, property_count


async def validate_store(store: Any) -> dict[str, Any]:
    """Validate the graph in a SPARQL store using queries derived from the ontology."""
    version = ontology_version()
    data = load_ontology()
    shape_count, property_shape_count = _shape_counts(data)
    violations: list[dict[str, Any]] = []
    violation_count = 0

    for item in build_validation_queries():
        rows = await store.query(item["query"])
        for row in rows or []:
            violation_count += 1
            if len(violations) >= _MAX_STORED_VIOLATIONS:
                continue
            constraint = str(row.get("constraint") or "")
            path = str(row.get("path") or "") or None
            violations.append(
                {
                    "focus_node": _shorten(row.get("focus")),
                    "path": path,
                    "message": _fast_message(constraint, path, row.get("value")),
                    "constraint": constraint,
                    "severity": "sh:Violation",
                }
            )
    violations = _sort_violations(violations)
    return _report(
        ok=violation_count == 0,
        violation_count=violation_count,
        violations=violations,
        shape_count=shape_count,
        property_shape_count=property_shape_count,
        engine="sparql",
        version=version,
    )


def validate_turtle(
    turtle: str, *, shapes_turtle: str | None = None
) -> dict[str, Any]:
    """Validate one exported Turtle graph with pySHACL (canonical SHACL engine)."""
    version = ontology_version()
    try:
        import rdflib
        from pyshacl import validate
    except ImportError as exc:  # optional extras not installed
        return {
            "available": False,
            "engine": "pyshacl",
            "ok": None,
            "conforms": None,
            "violation_count": 0,
            "violations": [],
            "shape_count": 0,
            "property_shape_count": 0,
            "ontology_version": version,
            "error": f"{type(exc).__name__}: {exc}",
        }

    shapes = shapes_turtle if shapes_turtle is not None else build_shapes_turtle()
    data_graph = rdflib.Graph()
    data_graph.parse(data=turtle, format="turtle")
    shacl_graph = rdflib.Graph()
    shacl_graph.parse(data=shapes, format="turtle")

    conforms, results_graph, _results_text = validate(
        data_graph,
        shacl_graph=shacl_graph,
        inference="none",
        abort_on_first=False,
        allow_infos=False,
        allow_warnings=False,
        meta_shacl=False,
        advanced=False,
    )

    sh = rdflib.Namespace(SH_PREFIX)
    rdf = rdflib.RDF
    violations: list[dict[str, Any]] = []
    violation_count = 0
    for result in results_graph.subjects(rdf.type, sh.ValidationResult):
        violation_count += 1
        if len(violations) >= _MAX_STORED_VIOLATIONS:
            continue
        violations.append(
            {
                "focus_node": _shorten(results_graph.value(result, sh.focusNode)),
                "path": _shorten(results_graph.value(result, sh.resultPath)),
                "message": _shorten(results_graph.value(result, sh.resultMessage)),
                "constraint": _shorten(
                    results_graph.value(result, sh.sourceConstraintComponent)
                ),
                "severity": _shorten(results_graph.value(result, sh.resultSeverity)),
            }
        )
    violations = _sort_violations(violations)
    return _report(
        ok=bool(conforms),
        violation_count=violation_count,
        violations=violations,
        shape_count=shapes.count("a sh:NodeShape"),
        property_shape_count=shapes.count("a sh:PropertyShape"),
        engine="pyshacl",
        version=version,
    )


__all__ = [
    "build_validation_queries",
    "validate_store",
    "validate_turtle",
]
