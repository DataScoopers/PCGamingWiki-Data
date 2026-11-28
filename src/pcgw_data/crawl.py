import gzip
import json
import random
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

API_URL = "https://www.pcgamingwiki.com/w/api.php"
PAGE_LIMIT = 500
MAX_ATTEMPTS = 6
MAX_CONSECUTIVE_429 = 3


class CrawlError(RuntimeError):
    pass


class CrawlAbort(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    snapshot_date: str
    tables: tuple[str, ...]
    limit_pages: int | None = None
    min_interval: float = 2.0
    force: bool = False
    env_file: Path = Path(".env")


@dataclass
class RateState:
    consecutive_429: int = 0
    next_at: float = 0.0


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, raw = line.partition("=")
        value = raw.strip()
        if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
            value = value[1:-1]
        values[key.strip()] = value
    return values


def resolve_config(env_file: Path, environ: dict[str, str] | None = None) -> dict[str, str]:
    import os

    env = os.environ if environ is None else environ
    file_values = read_env_file(env_file)
    config: dict[str, str] = {}
    for key in ("PCGW_BOT_USER", "PCGW_BOT_PASSWORD", "PCGW_USER_AGENT"):
        config[key] = env.get(key) or file_values.get(key, "")
    return config


def write_json_gz(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp_path = Path(tmp.name)
        with gzip.GzipFile(fileobj=tmp, mode="wb") as gz:
            gz.write(payload)
    tmp_path.replace(path)


def read_json_gz(path: Path) -> Any:
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        return json.load(handle)


def write_jsonl_gz(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = "".join(
        json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n" for row in rows
    ).encode("utf-8")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp_path = Path(tmp.name)
        with gzip.GzipFile(fileobj=tmp, mode="wb") as gz:
            gz.write(payload)
    tmp_path.replace(path)


def read_jsonl_gz(path: Path) -> list[dict[str, Any]]:
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def api_get(
    client: httpx.Client,
    params: dict[str, Any],
    state: RateState,
    min_interval: float,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    full_params = {**params, "format": "json", "formatversion": "2", "maxlag": "5"}
    for attempt in range(MAX_ATTEMPTS):
        now = monotonic()
        if now < state.next_at:
            sleep(state.next_at - now)
            now = monotonic()
        state.next_at = max(now, state.next_at) + min_interval
        try:
            response = client.get(API_URL, params=full_params, timeout=60.0)
        except httpx.HTTPError as exc:
            if attempt == MAX_ATTEMPTS - 1:
                raise CrawlError(f"network error after {MAX_ATTEMPTS} attempts: {type(exc).__name__}") from exc
            sleep(min(60.0, 2.0**attempt) + random.uniform(0.0, 1.0))
            continue
        if response.status_code == 429:
            state.consecutive_429 += 1
            if state.consecutive_429 >= MAX_CONSECUTIVE_429:
                raise CrawlAbort("aborting crawl after 3 consecutive HTTP 429 responses")
            retry_after = response.headers.get("Retry-After")
            wait = 65.0
            if retry_after and retry_after.isdigit():
                wait = max(65.0, float(retry_after))
            if attempt == MAX_ATTEMPTS - 1:
                raise CrawlError("too many attempts after HTTP 429")
            sleep(wait)
            continue
        if response.status_code >= 500:
            if attempt == MAX_ATTEMPTS - 1:
                raise CrawlError(f"server error {response.status_code} after {MAX_ATTEMPTS} attempts")
            sleep(min(60.0, 2.0**attempt) + random.uniform(0.0, 1.0))
            continue
        if response.status_code >= 400:
            raise CrawlError(f"unexpected HTTP status {response.status_code}")
        try:
            data = response.json()
        except json.JSONDecodeError as exc:
            if attempt == MAX_ATTEMPTS - 1:
                raise CrawlError("invalid JSON response") from exc
            sleep(min(60.0, 2.0**attempt) + random.uniform(0.0, 1.0))
            continue
        error = data.get("error")
        if error:
            code = error.get("code", "unknown")
            if code == "maxlag":
                retry_after = response.headers.get("Retry-After")
                wait = float(retry_after) if retry_after and retry_after.isdigit() else 5.0
                if attempt == MAX_ATTEMPTS - 1:
                    raise CrawlError("maxlag persisted across retries")
                sleep(wait + random.uniform(0.0, 1.0))
                continue
            raise CrawlError(f"API error: {code}")
        state.consecutive_429 = 0
        return data
    raise CrawlError("unreachable")


def login(
    client: httpx.Client,
    bot_user: str,
    bot_password: str,
    state: RateState,
    min_interval: float,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    token_data = api_get(
        client,
        {"action": "query", "meta": "tokens", "type": "login"},
        state,
        min_interval,
        sleep,
    )
    token = token_data.get("query", {}).get("tokens", {}).get("logintoken")
    if not token:
        raise CrawlError("login token missing from response")
    now = time.monotonic()
    if now < state.next_at:
        sleep(state.next_at - now)
    state.next_at = time.monotonic() + min_interval
    response = client.post(
        API_URL,
        data={
            "action": "login",
            "lgname": bot_user,
            "lgpassword": bot_password,
            "lgtoken": token,
            "format": "json",
            "formatversion": "2",
        },
        timeout=60.0,
    )
    if response.status_code != 200:
        raise CrawlError(f"login request failed with HTTP {response.status_code}")
    try:
        data = response.json()
    except json.JSONDecodeError as exc:
        raise CrawlError("login response was not valid JSON") from exc
    result = data.get("login", {}).get("result", "")
    if result != "Success":
        reason = data.get("login", {}).get("reason", "")
        raise CrawlError(f"login failed with result {result!r} reason {reason!r}")


def parse_cargofields(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    cargo = data.get("cargofields", {})
    if isinstance(cargo, dict) and "fields" in cargo:
        cargo = cargo["fields"]
    fields: dict[str, dict[str, Any]] = {}
    if isinstance(cargo, dict):
        for name, info in cargo.items():
            if isinstance(info, dict):
                fields[name] = info
    elif isinstance(cargo, list):
        for info in cargo:
            if isinstance(info, dict) and "name" in info:
                fields[info["name"]] = info
    return fields


def fetch_schema(
    client: httpx.Client,
    table: str,
    state: RateState,
    min_interval: float,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, dict[str, Any]]:
    data = api_get(client, {"action": "cargofields", "table": table}, state, min_interval, sleep)
    fields = parse_cargofields(data)
    if not fields:
        raise CrawlError(f"no fields discovered for table {table}")
    return fields


def cargo_query(
    client: httpx.Client,
    params: dict[str, Any],
    state: RateState,
    min_interval: float,
    sleep: Callable[[float], None] = time.sleep,
) -> list[dict[str, Any]]:
    data = api_get(client, {"action": "cargoquery", **params}, state, min_interval, sleep)
    return [row["title"] for row in data.get("cargoquery", []) if "title" in row]


def cargo_count(
    client: httpx.Client,
    table: str,
    state: RateState,
    min_interval: float,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    rows = cargo_query(
        client,
        {"tables": table, "fields": "COUNT(*)=count", "limit": "1"},
        state,
        min_interval,
        sleep,
    )
    if not rows:
        raise CrawlError(f"COUNT(*) returned no rows for table {table}")
    row = rows[0]
    for key in ("count", "COUNT(*)", "Count(*)"):
        if key in row:
            return int(row[key])
    if len(row) == 1:
        return int(next(iter(row.values())))
    raise CrawlError(f"COUNT(*) key missing for table {table}")


def fields_param(schema: dict[str, dict[str, Any]]) -> str:
    parts = ["_pageName=page_name", "_pageID=page_id"]
    for name in schema:
        parts.append(f"{name}={name}")
    return ",".join(parts)


def probe_order_by(
    client: httpx.Client,
    table: str,
    state: RateState,
    min_interval: float,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    try:
        cargo_query(
            client,
            {"tables": table, "fields": "_ID=row_id", "order_by": "_ID", "limit": "1"},
            state,
            min_interval,
            sleep,
        )
        return "_ID"
    except CrawlError:
        return "_pageID,_ID"


def load_state(path: Path) -> dict[str, Any]:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"offset": 0, "rows": 0, "done": False}


def save_state(path: Path, state_data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state_data, indent=2) + "\n", encoding="utf-8")


def crawl_table(
    client: httpx.Client,
    table: str,
    table_dir: Path,
    state: RateState,
    settings: Settings,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    table_dir.mkdir(parents=True, exist_ok=True)
    schema_path = table_dir / "schema.json"
    if schema_path.exists() and not settings.force:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
    else:
        schema = fetch_schema(client, table, state, settings.min_interval, sleep)
        schema_path.write_text(json.dumps(schema, indent=2) + "\n", encoding="utf-8")

    order_by = probe_order_by(client, table, state, settings.min_interval, sleep)
    expected = cargo_count(client, table, state, settings.min_interval, sleep)
    state_path = table_dir / "state.json"
    if settings.force:
        for stale in table_dir.glob("page_*.jsonl.gz"):
            stale.unlink()

    def disk_pages() -> list[tuple[Path, int]]:
        pages = []
        for path in sorted(table_dir.glob("page_*.jsonl.gz")):
            with gzip.open(path, "rt", encoding="utf-8") as handle:
                pages.append((path, sum(1 for line in handle if line.strip())))
        return pages

    fields = fields_param(schema)
    while True:
        pages = disk_pages()
        rows_so_far = sum(count for _, count in pages)
        if pages and pages[-1][1] < PAGE_LIMIT:
            break
        if settings.limit_pages is not None and len(pages) >= settings.limit_pages:
            break
        offset = rows_so_far
        rows = cargo_query(
            client,
            {
                "tables": table,
                "fields": fields,
                "order_by": order_by,
                "limit": str(PAGE_LIMIT),
                "offset": str(offset),
            },
            state,
            settings.min_interval,
            sleep,
        )
        page_index = offset // PAGE_LIMIT + 1
        write_jsonl_gz(table_dir / f"page_{page_index:05d}.jsonl.gz", rows)
        if not rows:
            break

    pages = disk_pages()
    total_rows = sum(count for _, count in pages)
    save_state(state_path, {
        "offset": total_rows,
        "rows": total_rows,
        "done": bool(pages and pages[-1][1] < PAGE_LIMIT),
        "limit_pages": settings.limit_pages,
    })
    partial = settings.limit_pages is not None and total_rows < expected
    count_matches = total_rows == expected
    result = {
        "table": table,
        "expected_rows": expected,
        "rows": total_rows,
        "count_matches": count_matches,
        "partial": partial,
        "order_by": order_by,
    }
    return result


CRAWL_TABLES = (
    "AI", "API", "Audio", "Availability", "Cloud", "Company", "Controller", "Engine",
    "GFWL", "Game", "GameData", "GameEngine", "Input", "L10n", "Middleware", "Mods",
    "Multiplayer", "SafeDisc", "Software", "StarForce", "StoreFeature", "StoreKeys",
    "VR", "Video", "XDG",
)


def crawl(settings: Settings, sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    config = resolve_config(settings.env_file)
    if not config["PCGW_BOT_USER"] or not config["PCGW_BOT_PASSWORD"]:
        raise CrawlError("PCGW_BOT_USER and PCGW_BOT_PASSWORD are required for cargoquery access")
    if not config["PCGW_USER_AGENT"]:
        raise CrawlError("PCGW_USER_AGENT is required")
    snapshot_dir = settings.data_dir / "raw" / settings.snapshot_date
    state = RateState()
    started = datetime.now(UTC).isoformat()
    results: list[dict[str, Any]] = []
    tables = settings.tables or CRAWL_TABLES
    headers = {"User-Agent": config["PCGW_USER_AGENT"], "Accept": "application/json"}
    with httpx.Client(headers=headers, follow_redirects=True) as client:
        login(client, config["PCGW_BOT_USER"], config["PCGW_BOT_PASSWORD"], state, settings.min_interval, sleep)
        aborted = False
        for table in tables:
            try:
                result = crawl_table(client, table, snapshot_dir / table, state, settings, sleep)
                results.append(result)
                print(
                    f"{table}: {result['rows']}/{result['expected_rows']} rows",
                    file=sys.stderr,
                )
            except CrawlAbort:
                aborted = True
                print("aborting crawl: too many consecutive 429 responses", file=sys.stderr)
                break
    ended = datetime.now(UTC).isoformat()
    partial = settings.limit_pages is not None or aborted or any(r["partial"] for r in results)
    failures = [r["table"] for r in results if not r["count_matches"] and not r["partial"]]
    manifest = {
        "snapshot_date": settings.snapshot_date,
        "crawl_started": started,
        "crawl_ended": ended,
        "partial": partial,
        "aborted": aborted,
        "limit_pages": settings.limit_pages,
        "tables": results,
        "count_failures": failures,
    }
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    (snapshot_dir / "crawl_manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def recount_snapshot(snapshot_dir: Path) -> dict[str, Any]:
    manifest_path = snapshot_dir / "crawl_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    failures = []
    for entry in manifest.get("tables", []):
        table_dir = snapshot_dir / entry["table"]
        total = 0
        for path in sorted(table_dir.glob("page_*.jsonl.gz")):
            with gzip.open(path, "rt", encoding="utf-8") as handle:
                total += sum(1 for line in handle if line.strip())
        entry["rows"] = total
        entry["count_matches"] = total == entry.get("expected_rows")
        if not entry["count_matches"] and not entry.get("partial"):
            failures.append(entry["table"])
    manifest["count_failures"] = failures
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest
