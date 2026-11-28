import csv
import hashlib
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from . import __version__
from .normalize import normalize_snapshot, validate_tables, validation_json

INT_COLUMNS = {"page_id", "position"}


def schema_for(rows: list[dict[str, Any]], sample_columns: list[str] | None = None) -> pa.Schema:
    columns: list[str] = []
    seen: set[str] = set()
    for row in rows:
        for key in row:
            if key not in seen:
                seen.add(key)
                columns.append(key)
    ordered: list[str] = []
    for first in ("page_id", "page_name", "position"):
        if first in seen:
            ordered.append(first)
    ordered.extend(sorted(name for name in columns if name not in ordered))
    fields = []
    for name in ordered:
        arrow_type = pa.int64() if name in INT_COLUMNS else pa.string()
        fields.append(pa.field(name, arrow_type))
    return pa.schema(fields)


def csv_value(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


def write_csv(path: Path, rows: list[dict[str, Any]], schema: pa.Schema) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=schema.names, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({name: csv_value(row.get(name)) for name in schema.names})


def write_parquet(path: Path, rows: list[dict[str, Any]], schema: pa.Schema) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = [
        {name: row.get(name) for name in schema.names} for row in rows
    ]
    table = pa.Table.from_pylist(normalized, schema=schema)
    pq.write_table(table, path, compression="zstd")


def write_table_files(directory: Path, name: str, rows: list[dict[str, Any]], schema: pa.Schema) -> None:
    write_parquet(directory / f"{name}.parquet", rows, schema)
    write_csv(directory / f"{name}.csv", rows, schema)


def sha256sum(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_checksums(directory: Path) -> None:
    files = sorted(
        path for path in directory.iterdir() if path.is_file() and path.name != "checksums.sha256"
    )
    lines = [f"{sha256sum(path)}  {path.name}" for path in files]
    (directory / "checksums.sha256").write_text("\n".join(lines) + "\n", encoding="utf-8")


def copy_public_docs(project_root: Path, dist_dir: Path) -> list[str]:
    copied = []
    for name in ["DATASET_README.md", "DATA_NOTICE.md", "DISCLAIMER.md", "DATA_LICENSE.md", "LICENSE"]:
        source = project_root / name
        if source.exists():
            shutil.copyfile(source, dist_dir / name)
            copied.append(name)
    return copied


def write_data_dictionary(dist_dir: Path, metadata: dict[str, Any], counts: dict[str, int]) -> None:
    lines = ["# Data dictionary", ""]
    lines.append("Columns are lowercase snake_case versions of the PCGamingWiki Cargo field names.")
    lines.append("Every table has page_id (the wiki page ID) and page_name (the wiki page title).")
    lines.append("Date columns are ISO 8601 prefixes: YYYY for year-only values, YYYY-MM for")
    lines.append("month-only values, and YYYY-MM-DD for full dates. List fields are split into")
    lines.append("relationship tables named <table>__<field> with one row per value.")
    lines.append("")
    for cargo_table, schema in sorted(metadata.get("schemas", {}).items()):
        lines.append(f"## {cargo_table}")
        lines.append("")
        for field_name, info in sorted(schema.items()):
            type_text = str(info.get("type", ""))
            extra = ""
            if type_text.lower().startswith("list"):
                extra = f" Split with delimiter {info.get('delimiter', ',')!r} into a relationship table."
            lines.append(f"- `{field_name}` ({type_text}){extra}")
        lines.append("")
    lines.append("## Output tables")
    lines.append("")
    for name in sorted(counts):
        lines.append(f"- `{name}`: {counts[name]} rows")
    lines.append("")
    (dist_dir / "DATA_DICTIONARY.md").write_text("\n".join(lines), encoding="utf-8")


def build_snapshot(
    data_dir: Path, snapshot_date: str, project_root: Path, allow_partial: bool = False
) -> dict[str, Any]:
    raw_dir = data_dir / "raw"
    dist_dir = data_dir / "dist" / snapshot_date
    snapshot_dir = raw_dir / snapshot_date
    crawl_manifest_path = snapshot_dir / "crawl_manifest.json"
    crawl_manifest: dict[str, Any] = {}
    if crawl_manifest_path.exists():
        crawl_manifest = json.loads(crawl_manifest_path.read_text(encoding="utf-8"))
    if crawl_manifest.get("partial") and not allow_partial:
        raise ValueError(
            f"snapshot {snapshot_date} is partial; rerun crawl without --limit-pages "
            "or pass --allow-partial"
        )

    tables, metadata = normalize_snapshot(raw_dir, snapshot_date)
    validation = validate_tables(tables, metadata)
    validation["partial"] = bool(crawl_manifest.get("partial"))
    if validation["errors"]:
        raise ValueError(validation_json(validation))

    dist_dir.mkdir(parents=True, exist_ok=True)
    for pattern in ("*.csv", "*.parquet"):
        for stale in dist_dir.glob(pattern):
            stale.unlink()
    for name in sorted(tables):
        rows = tables[name]
        write_table_files(dist_dir, name, rows, schema_for(rows))

    (dist_dir / "validation.json").write_text(validation_json(validation) + "\n", encoding="utf-8")
    copied_docs = copy_public_docs(project_root, dist_dir)
    write_data_dictionary(dist_dir, metadata, validation["counts"])

    per_table = []
    expected = {t["table"]: t for t in crawl_manifest.get("tables", [])}
    from .tables import TABLE_NAMES
    for cargo_table, out_name in TABLE_NAMES.items():
        info = expected.get(cargo_table, {})
        per_table.append({
            "table": cargo_table,
            "output_table": out_name,
            "expected_rows": info.get("expected_rows"),
            "rows_written": validation["counts"].get(out_name, 0),
        })
    manifest = {
        "dataset": "pcgw-data",
        "schema_version": 1,
        "tool_version": __version__,
        "snapshot_date": snapshot_date,
        "built_at": datetime.now(UTC).isoformat(),
        "partial": bool(crawl_manifest.get("partial")),
        "source": {
            "api": "https://www.pcgamingwiki.com/w/api.php",
            "site": "https://www.pcgamingwiki.com",
        },
        "crawl_started": crawl_manifest.get("crawl_started"),
        "crawl_ended": crawl_manifest.get("crawl_ended"),
        "schema_hashes": metadata.get("schema_hashes", {}),
        "tables": per_table,
        "counts": validation["counts"],
        "warnings": validation["warnings"],
        "copied_docs": copied_docs,
    }
    (dist_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    write_checksums(dist_dir)
    return {"dist_dir": str(dist_dir), "manifest": manifest, "validation": validation}
