"""Generate SHACL shapes from the business ontology YAML.

`ontology/scenic.yaml` remains the single source of truth: SHACL shapes are
derived at runtime (not hand-maintained in a second file) so class attributes,
enums, key fields and relations can never drift from the ontology.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .schema import ONTO_PREFIX, load_ontology

SH_PREFIX = "http://www.w3.org/ns/shacl#"
XSD_PREFIX = "http://www.w3.org/2001/XMLSchema#"

_DATATYPES = {
    "string": "xsd:string",
    "integer": "xsd:integer",
    "decimal": "xsd:decimal",
    "boolean": "xsd:boolean",
    "date": "xsd:date",
    "datetime": "xsd:dateTime",
}


def _quote(value: Any) -> str:
    text = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{text}"'


def _datatype_constraints(range_name: str) -> list[str]:
    if range_name == "decimal":
        # SQLite/PG may surface whole numbers as xsd:integer; accept both numeric forms.
        return ["sh:or ( [ sh:datatype xsd:decimal ] [ sh:datatype xsd:integer ] )"]
    datatype = _DATATYPES.get(range_name)
    if datatype:
        return [f"sh:datatype {datatype}"]
    return []


def build_shapes_turtle(path: str | Path | None = None) -> str:
    """Return a Turtle SHACL shapes graph derived from scenic.yaml."""
    data = load_ontology(path)
    classes = data.get("classes") or {}
    slots = data.get("slots") or {}
    enums = data.get("enums") or {}

    lines: list[str] = [
        f"@prefix mp: <{ONTO_PREFIX}> .",
        f"@prefix sh: <{SH_PREFIX}> .",
        f"@prefix xsd: <{XSD_PREFIX}> .",
        "",
    ]

    for class_name in sorted(classes):
        spec = classes.get(class_name) or {}
        attributes = spec.get("attributes") or {}
        class_slots = spec.get("slots") or []
        shape_refs: list[str] = []

        for attr_name in attributes:
            attr = attributes.get(attr_name) or {}
            range_name = str(attr.get("range") or "string")
            constraints: list[str] = [f"sh:path mp:{attr_name}"]
            if range_name in enums:
                permissible = (
                    (enums.get(range_name) or {}).get("permissible_values") or {}
                ).keys()
                constraints.append("sh:datatype xsd:string")
                constraints.append(
                    "sh:in ( " + " ".join(_quote(value) for value in permissible) + " )"
                )
            elif range_name in classes:
                constraints.append(f"sh:class mp:{range_name}")
            else:
                constraints.extend(_datatype_constraints(range_name))
            if attr.get("key"):
                constraints.append("sh:minCount 1")
            constraints.append("sh:maxCount 1")

            shape_id = f"mp:{class_name}_{attr_name}_attrShape"
            body = " ;\n    ".join(constraints)
            lines.append(
                f"{shape_id} a sh:PropertyShape ;\n    {body} .\n"
            )
            shape_refs.append(shape_id)

        for slot_name in class_slots:
            slot = slots.get(slot_name) or {}
            range_name = str(slot.get("range") or "")
            constraints = [f"sh:path mp:{slot_name}"]
            if range_name in classes:
                constraints.append(f"sh:class mp:{range_name}")
            elif range_name in enums:
                constraints.append("sh:datatype xsd:string")
                permissible = (
                    (enums.get(range_name) or {}).get("permissible_values") or {}
                ).keys()
                constraints.append(
                    "sh:in ( " + " ".join(_quote(value) for value in permissible) + " )"
                )
            else:
                constraints.extend(_datatype_constraints(range_name))

            shape_id = f"mp:{class_name}_{slot_name}_relShape"
            body = " ;\n    ".join(constraints)
            lines.append(
                f"{shape_id} a sh:PropertyShape ;\n    {body} .\n"
            )
            shape_refs.append(shape_id)

        node_lines = [
            f"mp:{class_name}Shape a sh:NodeShape",
            f"    sh:targetClass mp:{class_name}",
        ]
        for ref in shape_refs:
            node_lines.append(f"    sh:property {ref}")
        lines.append(" ;\n".join(node_lines) + " .\n")

    return "\n".join(lines).rstrip() + "\n"


def shape_stats(shapes_turtle: str | None = None) -> dict[str, int]:
    """Count node and property shapes in a generated shapes graph."""
    turtle = shapes_turtle if shapes_turtle is not None else build_shapes_turtle()
    return {
        "node_shape_count": turtle.count("a sh:NodeShape"),
        "property_shape_count": turtle.count("a sh:PropertyShape"),
    }


__all__ = ["build_shapes_turtle", "shape_stats"]
