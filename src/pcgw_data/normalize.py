import hashlib
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .crawl import read_jsonl_gz
from .tables import NAME_STRIP_TABLES, ONE_TO_ONE_TABLES, TABLE_NAMES

SNAKE_CACHE: dict[str, str] = {}


def snake(name: str) -> str:
    if name in SNAKE_CACHE:
        return SNAKE_CACHE[name]
    value = name.replace(" ", "_").replace("-", "_")
    value = re.sub(r"_+", "_", value).strip("_").lower()
    SNAKE_CACHE[name] = value
    return value


def fold_date(value: Any, precision: Any) -> str | None:
    if value in (None, ""):
        return None
    text = str(value).strip()
    date_part = text.split(" ")[0].split("T")[0]
    match = re.match(r"^(\d{4})-(\d{2})-(\d{2})", date_part)
    if not match:
        year_only = re.match(r"^(\d{4})$", date_part)
        if year_only:
            return date_part
        return None
    year, month, day = match.groups()
    try:
        prec = int(precision) if precision not in (None, "") else 1
    except (TypeError, ValueError):
        prec = 1
    if prec == 3:
        return year
    if prec == 2:
        return f"{year}-{month}"
    return f"{year}-{month}-{day}"


def is_list_field(info: dict[str, Any]) -> bool:
    if info.get("isList") in (True, "true", "1", 1):
        return True
    type_text = str(info.get("type", "")).lower()
    return type_text.startswith("list")


def field_type(info: dict[str, Any]) -> str:
    return str(info.get("type", "")).strip().lower()


def split_list_value(value: str, delimiter: str) -> list[str]:
    if not value:
        return []
    parts = value.split(delimiter)
    return [part.strip() for part in parts if part.strip()]


KNOWN_NAMESPACES = {"Company", "Engine", "Series", "Software", "Store", "Mod"}


def strip_namespace(value: str) -> str:
    if ":" in value:
        prefix, rest = value.split(":", 1)
        if prefix in KNOWN_NAMESPACES:
            return rest
    return value


def game_url(page_name: str) -> str:
    return "https://www.pcgamingwiki.com/wiki/" + quote(page_name.replace(" ", "_"), safe=":_()!,'*-")


def read_table_rows(table_dir: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in sorted(table_dir.glob("page_*.jsonl.gz")):
        rows.extend(read_jsonl_gz(path))
    return rows


def normalize_snapshot(raw_dir: Path, snapshot_date: str) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    snapshot_dir = raw_dir / snapshot_date
    tables: dict[str, list[dict[str, Any]]] = {}
    metadata: dict[str, Any] = {"schemas": {}, "field_types": {}}
    schema_hashes: dict[str, str] = {}

    for cargo_table, out_name in sorted(TABLE_NAMES.items(), key=lambda kv: kv[1]):
        table_dir = snapshot_dir / cargo_table
        if not table_dir.exists():
            continue
        schema_path = table_dir / "schema.json"
        if not schema_path.exists():
            continue
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        schema_text = json.dumps(schema, sort_keys=True)
        schema_hashes[cargo_table] = hashlib.sha256(schema_text.encode("utf-8")).hexdigest()
        metadata["schemas"][cargo_table] = schema
        raw_rows = read_table_rows(table_dir)

        list_fields = {name: info for name, info in schema.items() if is_list_field(info)}
        date_fields = {
            name for name, info in schema.items() if field_type(info) == "date" and name not in list_fields
        }
        scalar_fields = [
            name for name in schema if name not in list_fields
        ]
        metadata["field_types"][cargo_table] = {
            name: str(info.get("type", "")) for name, info in schema.items()
        }

        out_rows: list[dict[str, Any]] = []
        rel_rows: dict[str, list[dict[str, Any]]] = {
            f"{out_name}__{snake(name)}": [] for name in list_fields
        }
        for raw in raw_rows:
            row: dict[str, Any] = {}
            page_id = raw.get("page_id")
            try:
                row["page_id"] = int(page_id)
            except (TypeError, ValueError):
                row["page_id"] = None
            row["page_name"] = raw.get("page_name") or None
            if out_name == "games" and row["page_name"]:
                row["url"] = game_url(row["page_name"])
            for name in scalar_fields:
                column = snake(name)
                if name in date_fields:
                    row[column] = fold_date(raw.get(name), raw.get(f"{name}__precision"))
                else:
                    value = raw.get(name)
                    row[column] = None if value in (None, "") else str(value)
            out_rows.append(row)

            for name, info in list_fields.items():
                rel_name = f"{out_name}__{snake(name)}"
                value = raw.get(name)
                if value in (None, ""):
                    continue
                delimiter = str(info.get("delimiter") or ",")
                precision = raw.get(f"{name}__precision")
                for position, item in enumerate(split_list_value(str(value), delimiter), start=1):
                    if field_type(info) == "date":
                        folded = fold_date(item, precision)
                        if folded is None:
                            continue
                        item = folded
                    rel_row: dict[str, Any] = {
                        "page_id": row["page_id"],
                        "position": position,
                        "value": item,
                    }
                    if rel_name in NAME_STRIP_TABLES or rel_name in {
                        "games__developers", "games__publishers", "game_engines__engine",
                    } or field_type(info) == "page":
                        rel_row["name"] = strip_namespace(item)
                    rel_rows.setdefault(rel_name, []).append(rel_row)

        tables[out_name] = out_rows
        for rel_name, rows in rel_rows.items():
            if rows or rel_name in {f"{out_name}__{snake(n)}" for n in list_fields}:
                tables[rel_name] = rows

    tables["store_ids"] = build_store_ids(tables)
    metadata["schema_hashes"] = schema_hashes
    return tables, metadata


def build_store_ids(tables: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for rel_name, store in (("games__steam_appid", "steam"), ("games__gogcom_id", "gog")):
        for rel in tables.get(rel_name, []):
            rows.append({"page_id": rel["page_id"], "store": store, "store_id": rel["value"]})
    rows.sort(key=lambda r: (r["page_id"] or 0, r["store"], r["store_id"]))
    return rows


def validate_tables(
    tables: dict[str, list[dict[str, Any]]], metadata: dict[str, Any]
) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    counts: dict[str, int] = {}
    game_ids = {row["page_id"] for row in tables.get("games", []) if row["page_id"] is not None}

    for name, rows in sorted(tables.items()):
        counts[name] = len(rows)
        if name.endswith("__" ) or "__" in name:
            continue
        if name in ONE_TO_ONE_TABLES:
            seen: set[Any] = set()
            dupes = 0
            for row in rows:
                pid = row.get("page_id")
                if pid in seen:
                    dupes += 1
                seen.add(pid)
            if dupes:
                errors.append(f"{name}: {dupes} duplicate page_id values")
        if name not in {"store_ids"}:
            empty_names = sum(1 for row in rows if not row.get("page_name"))
            if empty_names:
                errors.append(f"{name}: {empty_names} rows with empty page_name")

    feature_tables = [
        name for name in tables
        if "__" not in name and name not in ONE_TO_ONE_TABLES and name != "store_ids"
    ]
    orphan_total: dict[str, int] = {}
    for name in feature_tables:
        orphans = sum(
            1 for row in tables[name]
            if row.get("page_id") is not None and row["page_id"] not in game_ids
        )
        if orphans:
            orphan_total[name] = orphans
            warnings.append(f"{name}: {orphans} rows reference page_ids not present in games")

    return {
        "errors": errors,
        "warnings": warnings,
        "counts": counts,
        "orphan_page_ids": orphan_total,
    }


def validation_json(validation: dict[str, Any]) -> str:
    return json.dumps(validation, ensure_ascii=False, indent=2)
