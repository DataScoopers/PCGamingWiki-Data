import csv
import json
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from pcgw_data.crawl import write_jsonl_gz
from pcgw_data.normalize import (
    fold_date,
    normalize_snapshot,
    snake,
    split_list_value,
    validate_tables,
)
from pcgw_data.output import build_snapshot


def test_fold_date_precision():
    assert fold_date("1999-11-19", 1) == "1999-11-19"
    assert fold_date("1999-11-19", 2) == "1999-11"
    assert fold_date("1999-11-19", 3) == "1999"
    assert fold_date("1999-11-19 00:00:00", 1) == "1999-11-19"
    assert fold_date("", 3) is None
    assert fold_date(None, 3) is None


def test_split_list_delimiter():
    assert split_list_value("Action,Adventure", ",") == ["Action", "Adventure"]
    assert split_list_value("a;b;c", ";") == ["a", "b", "c"]
    assert split_list_value("", ",") == []
    assert split_list_value("one, two,three", ",") == ["one", "two", "three"]


def test_snake():
    assert snake("Steam_AppID") == "steam_appid"
    assert snake("Release date") == "release_date"
    assert snake("Genres") == "genres"
    assert snake("XDG") == "xdg"


SCHEMA_GAME = {
    "Steam_AppID": {"type": "String", "isList": True, "delimiter": ","},
    "GOGcom_ID": {"type": "String", "isList": True, "delimiter": ","},
    "Genres": {"type": "String", "isList": True, "delimiter": ","},
    "Developers": {"type": "Page", "isList": True, "delimiter": ","},
    "Publishers": {"type": "Page", "isList": True, "delimiter": ","},
    "Released": {"type": "Date", "isList": True, "delimiter": ";"},
    "License": {"type": "String"},
    "Cover": {"type": "File"},
    "Cover_URL": {"type": "URL"},
}

SCHEMA_VIDEO = {
    "Fullscreen": {"type": "String"},
    "Widescreen_resolution": {"type": "String"},
}


def make_raw_snapshot(base: Path, date: str = "2026-01-01") -> Path:
    game_dir = base / date / "Game"
    video_dir = base / date / "Video"
    for directory, schema in ((game_dir, SCHEMA_GAME), (video_dir, SCHEMA_VIDEO)):
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "schema.json").write_text(json.dumps(schema))
    game_rows = [
        {
            "page_id": "100",
            "page_name": "Half-Life 2",
            "Steam_AppID": "220, 221",
            "GOGcom_ID": "",
            "Genres": "FPS,Action",
            "Developers": "Company:Valve",
            "Publishers": "Company:Valve",
            "Released": "2004-11-16",
            "Released__precision": "1",
            "License": "commercial",
            "Cover": "Half-Life 2 cover.jpg",
            "Cover_URL": "https://images.pcgamingwiki.com/a/aa/Half-Life_2_cover.jpg",
        },
        {
            "page_id": "101",
            "page_name": "Old Game",
            "Steam_AppID": "",
            "GOGcom_ID": "12345",
            "Genres": "RPG",
            "Developers": "Company:WTFOMGames",
            "Publishers": "",
            "Released": "1989-01-01",
            "Released__precision": "3",
            "License": "commercial",
            "Cover": "",
        },
    ]
    video_rows = [
        {"page_id": "100", "page_name": "Half-Life 2", "Fullscreen": "true", "Widescreen_resolution": "true"},
        {"page_id": "101", "page_name": "Old Game", "Fullscreen": "hackable", "Widescreen_resolution": "unknown"},
    ]
    write_jsonl_gz(game_dir / "page_00001.jsonl.gz", game_rows)
    write_jsonl_gz(video_dir / "page_00001.jsonl.gz", video_rows)
    manifest = {
        "snapshot_date": date,
        "partial": False,
        "tables": [
            {"table": "Game", "expected_rows": 2, "rows": 2, "count_matches": True, "partial": False},
            {"table": "Video", "expected_rows": 2, "rows": 2, "count_matches": True, "partial": False},
        ],
    }
    (base / date / "crawl_manifest.json").write_text(json.dumps(manifest))
    return base / date


def test_normalize_end_to_end(tmp_path):
    make_raw_snapshot(tmp_path / "raw")
    tables, metadata = normalize_snapshot(tmp_path / "raw", "2026-01-01")
    games = tables["games"]
    assert len(games) == 2
    hl2 = next(row for row in games if row["page_id"] == 100)
    assert hl2["url"] == "https://www.pcgamingwiki.com/wiki/Half-Life_2"
    assert hl2["cover_url"] == "https://images.pcgamingwiki.com/a/aa/Half-Life_2_cover.jpg"
    old = next(row for row in games if row["page_id"] == 101)
    assert "released" not in old
    rel = tables["games__released"]
    assert {r["value"] for r in rel} == {"2004-11-16", "1989"}

    steam = tables["games__steam_appid"]
    assert [(r["value"], r["position"]) for r in steam] == [("220", 1), ("221", 2)]
    devs = tables["games__developers"]
    assert devs[0]["value"] == "Company:Valve"
    assert devs[0]["name"] == "Valve"

    store_ids = tables["store_ids"]
    assert {tuple(sorted(r.items())) for r in store_ids} >= {
        tuple(sorted({"page_id": 100, "store": "steam", "store_id": "220"}.items())),
        tuple(sorted({"page_id": 101, "store": "gog", "store_id": "12345"}.items())),
    }
    video = tables["video"]
    assert video[1]["fullscreen"] == "hackable"

    validation = validate_tables(tables, metadata)
    assert validation["errors"] == []


def test_build_csv_parquet_parity(tmp_path):
    data_dir = tmp_path / "data"
    make_raw_snapshot(data_dir / "raw")
    result = build_snapshot(data_dir, "2026-01-01", tmp_path, allow_partial=True)
    dist = Path(result["dist_dir"])
    assert result["validation"]["errors"] == []
    for parquet_path in sorted(dist.glob("*.parquet")):
        csv_path = parquet_path.with_suffix(".csv")
        assert csv_path.exists(), parquet_path.name
        parquet_rows = pq.read_table(parquet_path).num_rows
        with csv_path.open(encoding="utf-8") as handle:
            csv_rows = sum(1 for _ in csv.DictReader(handle))
        assert parquet_rows == csv_rows, parquet_path.name
    assert (dist / "validation.json").exists()
    assert (dist / "manifest.json").exists()
    assert (dist / "checksums.sha256").exists()
    assert (dist / "DATA_DICTIONARY.md").exists()
    assert (dist / "games__steam_appid.parquet").exists()
    assert (dist / "store_ids.parquet").exists()


def test_partial_snapshot_refused(tmp_path):
    data_dir = tmp_path / "data"
    snapshot_dir = make_raw_snapshot(data_dir / "raw")
    manifest = json.loads((snapshot_dir / "crawl_manifest.json").read_text())
    manifest["partial"] = True
    (snapshot_dir / "crawl_manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="partial"):
        build_snapshot(data_dir, "2026-01-01", tmp_path)
    result = build_snapshot(data_dir, "2026-01-01", tmp_path, allow_partial=True)
    assert result["manifest"]["partial"] is True
    assert result["validation"]["partial"] is True
