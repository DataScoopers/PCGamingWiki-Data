import json

import httpx
import pytest

from pcgw_data.crawl import (
    CrawlAbort,
    CrawlError,
    RateState,
    Settings,
    api_get,
    crawl_table,
    fields_param,
    login,
    parse_cargofields,
    read_env_file,
    write_jsonl_gz,
)


def make_client(handler):
    transport = httpx.MockTransport(handler)
    return httpx.Client(transport=transport, headers={"User-Agent": "test-agent"})


def fast_sleep(records):
    def sleeper(seconds):
        records.append(seconds)
    return sleeper


def test_login_success():
    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json={"query": {"tokens": {"logintoken": "tok+\\"}}})
        body = request.content.decode()
        assert "lgname=bot%40test" in body or "lgname=bot%2540test" in body or "lgname=" in body
        return httpx.Response(200, json={"login": {"result": "Success", "lgusername": "Bot"}})

    client = make_client(handler)
    state = RateState()
    login(client, "bot@test", "secretpass", state, 0.0, lambda s: None)


def test_login_failure_no_secret_leakage(caplog):
    password = "supersecretpassword123"

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json={"query": {"tokens": {"logintoken": "tok"}}})
        return httpx.Response(
            200,
            json={"login": {"result": "Failed", "reason": "The supplied credentials could not be authenticated."}},
        )

    client = make_client(handler)
    state = RateState()
    with caplog.at_level("DEBUG"), pytest.raises(CrawlError) as excinfo:
        login(client, "bot@test", password, state, 0.0, lambda s: None)
    assert password not in str(excinfo.value)
    for record in caplog.records:
        assert password not in record.getMessage()


def cargoquery_rows(table, rows, count):
    def handler(request):
        params = dict(httpx.QueryParams(request.url.params))
        if params.get("action") == "cargofields":
            return httpx.Response(200, json={"cargofields": {"fields": {"Name": {"type": "String"}}}})
        fields = params.get("fields", "")
        if "COUNT(*)" in fields:
            return httpx.Response(200, json={"cargoquery": [{"title": {"count": str(count)}}]})
        if fields == "_ID=row_id":
            return httpx.Response(200, json={"cargoquery": [{"title": {"row_id": "1"}}]})
        offset = int(params.get("offset", "0"))
        return httpx.Response(200, json={"cargoquery": [{"title": r} for r in rows[offset:offset + 500]]})
    return handler


def test_pagination_short_last_page(tmp_path):
    rows = [{"page_id": str(i), "page_name": f"Game {i}", "Name": f"n{i}"} for i in range(501)]
    client = make_client(cargoquery_rows("Game", rows, 501))
    state = RateState()
    settings = Settings(data_dir=tmp_path, snapshot_date="2026-01-01", tables=("Game",), min_interval=0.0)
    result = crawl_table(client, "Game", tmp_path / "raw/2026-01-01/Game", state, settings, lambda s: None)
    assert result["rows"] == 501
    assert result["count_matches"] is True
    pages = sorted((tmp_path / "raw/2026-01-01/Game").glob("page_*.jsonl.gz"))
    assert len(pages) == 2


def test_count_mismatch(tmp_path):
    rows = [{"page_id": "1", "page_name": "G", "Name": "x"}]
    client = make_client(cargoquery_rows("Game", rows, 5))
    state = RateState()
    settings = Settings(data_dir=tmp_path, snapshot_date="2026-01-01", tables=("Game",), min_interval=0.0)
    result = crawl_table(client, "Game", tmp_path / "raw/2026-01-01/Game", state, settings, lambda s: None)
    assert result["count_matches"] is False
    assert result["expected_rows"] == 5


def test_429_waits_at_least_65_seconds():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "60"})
        return httpx.Response(200, json={"ok": True})

    client = make_client(handler)
    state = RateState()
    sleeps = []
    result = api_get(client, {"action": "query"}, state, 0.0, fast_sleep(sleeps))
    assert result == {"ok": True}
    assert any(s >= 65.0 for s in sleeps)


def test_429_abort_after_three_consecutive():
    def handler(request):
        return httpx.Response(429)

    client = make_client(handler)
    state = RateState()
    sleeps = []
    with pytest.raises(CrawlAbort):
        api_get(client, {"action": "query"}, state, 0.0, fast_sleep(sleeps))
    assert len([s for s in sleeps if s >= 65.0]) == 2


def test_maxlag_honors_retry_after():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(200, headers={"Retry-After": "7"}, json={"error": {"code": "maxlag"}})
        return httpx.Response(200, json={"ok": 1})

    client = make_client(handler)
    state = RateState()
    sleeps = []
    api_get(client, {"action": "query"}, state, 0.0, fast_sleep(sleeps))
    assert any(7.0 <= s < 9.0 for s in sleeps)


def test_maxlag_param_always_sent():
    seen = {}

    def handler(request):
        seen.update(dict(httpx.QueryParams(request.url.params)))
        return httpx.Response(200, json={})

    client = make_client(handler)
    state = RateState()
    api_get(client, {"action": "query"}, state, 0.0, lambda s: None)
    assert seen.get("maxlag") == "5"


def test_resume_uses_cache_without_refetching(tmp_path):
    rows_a = [{"page_id": str(i), "page_name": f"G{i}", "Name": "x"} for i in range(500)]
    rows_b = [{"page_id": "500", "page_name": "G500", "Name": "y"}]
    table_dir = tmp_path / "raw/2026-01-01/Game"
    write_jsonl_gz(table_dir / "page_00001.jsonl.gz", rows_a)
    (table_dir / "state.json").write_text(json.dumps({"offset": 500, "rows": 500, "done": False}))
    schema = {"Name": {"type": "String"}}
    (table_dir / "schema.json").write_text(json.dumps(schema))

    requests = {"cargoquery_pages": 0}

    def handler(request):
        params = dict(httpx.QueryParams(request.url.params))
        fields = params.get("fields", "")
        if "COUNT(*)" in fields:
            return httpx.Response(200, json={"cargoquery": [{"title": {"count": "501"}}]})
        if fields == "_ID=row_id":
            return httpx.Response(200, json={"cargoquery": [{"title": {"row_id": "1"}}]})
        requests["cargoquery_pages"] += 1
        offset = int(params.get("offset", "0"))
        assert offset == 500
        return httpx.Response(200, json={"cargoquery": [{"title": r} for r in rows_b]})

    client = make_client(handler)
    state = RateState()
    settings = Settings(data_dir=tmp_path, snapshot_date="2026-01-01", tables=("Game",), min_interval=0.0)
    result = crawl_table(client, "Game", table_dir, state, settings, lambda s: None)
    assert result["rows"] == 501
    assert requests["cargoquery_pages"] == 1


def test_fields_param_uses_stable_aliases():
    schema = {"Steam_AppID": {"type": "String"}, "Genres": {"type": "list of String"}}
    param = fields_param(schema)
    assert "_pageName=page_name" in param
    assert "_pageID=page_id" in param
    assert "Steam_AppID=Steam_AppID" in param
    assert "Genres=Genres" in param


def test_parse_cargofields_shapes():
    assert parse_cargofields({"cargofields": {"fields": {"A": {"type": "String"}}}}) == {"A": {"type": "String"}}
    assert parse_cargofields({"cargofields": {"A": {"type": "String"}}}) == {"A": {"type": "String"}}
    assert parse_cargofields({"cargofields": [{"name": "A", "type": "String"}]}) == {"A": {"name": "A", "type": "String"}}


def test_env_file_parsing(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text('PCGW_BOT_USER="user@bot"\nPCGW_BOT_PASSWORD=plain\n# comment\n\nQUOTED="a=b"\n')
    values = read_env_file(env_path)
    assert values["PCGW_BOT_USER"] == "user@bot"
    assert values["PCGW_BOT_PASSWORD"] == "plain"
    assert values["QUOTED"] == "a=b"


def test_env_does_not_leak_into_errors(tmp_path):
    def handler(request):
        return httpx.Response(500)

    client = make_client(handler)
    state = RateState()
    with pytest.raises(CrawlError) as excinfo:
        api_get(client, {"action": "login", "lgpassword": "secret"}, state, 0.0, lambda s: None)
    assert "secret" not in str(excinfo.value)


def table_handler(rows, count, schema=None):
    schema = schema or {"Name": {"type": "String"}}

    def handler(request):
        params = dict(httpx.QueryParams(request.url.params))
        if request.method == "POST":
            return httpx.Response(200, json={"login": {"result": "Success"}})
        if params.get("type") == "login":
            return httpx.Response(200, json={"query": {"tokens": {"logintoken": "tok"}}})
        if params.get("action") == "cargofields":
            return httpx.Response(200, json={"cargofields": {"fields": schema}})
        fields = params.get("fields", "")
        if "COUNT(*)" in fields:
            return httpx.Response(200, json={"cargoquery": [{"title": {"count": str(count)}}]})
        if fields == "_ID=row_id":
            return httpx.Response(200, json={"cargoquery": [{"title": {"row_id": "1"}}]})
        offset = int(params.get("offset", "0"))
        return httpx.Response(200, json={"cargoquery": [{"title": r} for r in rows[offset:offset + 500]]})

    return handler


def run_crawl_with_mock(tmp_path, handler, limit_pages=None, monkeypatch=None):
    import pcgw_data.crawl as crawl_mod

    rows_client = make_client(handler)
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: rows_client)
    monkeypatch.setenv("PCGW_BOT_USER", "bot@test")
    monkeypatch.setenv("PCGW_BOT_PASSWORD", "pw")
    monkeypatch.setenv("PCGW_USER_AGENT", "agent")
    settings = Settings(
        data_dir=tmp_path,
        snapshot_date="2026-01-01",
        tables=("Game",),
        limit_pages=limit_pages,
        min_interval=0.0,
        env_file=tmp_path / "missing.env",
    )
    return crawl_mod.crawl(settings, lambda s: None)


def test_limited_run_then_full_run_correct_rows(tmp_path, monkeypatch):
    rows = [{"page_id": str(i), "page_name": f"G{i}", "Name": "x"} for i in range(501)]
    handler = table_handler(rows, 501)
    first = run_crawl_with_mock(tmp_path, handler, limit_pages=1, monkeypatch=monkeypatch)
    assert first["tables"][0]["rows"] == 500
    assert first["count_failures"] == []
    monkeypatch.undo()
    second = run_crawl_with_mock(tmp_path, handler, limit_pages=None, monkeypatch=monkeypatch)
    assert second["tables"][0]["rows"] == 501
    assert second["tables"][0]["count_matches"] is True
    assert second["count_failures"] == []


def test_genuine_mismatch_lands_in_count_failures(tmp_path, monkeypatch):
    rows = [{"page_id": str(i), "page_name": f"G{i}", "Name": "x"} for i in range(3)]
    handler = table_handler(rows, 10)
    result = run_crawl_with_mock(tmp_path, handler, monkeypatch=monkeypatch)
    assert result["tables"][0]["rows"] == 3
    assert result["count_failures"] == ["Game"]


def test_recount_snapshot_rewrites_rows(tmp_path):
    snapshot = tmp_path / "raw" / "2026-01-01"
    rows = [{"page_id": str(i), "page_name": f"G{i}"} for i in range(501)]
    write_jsonl_gz(snapshot / "Game" / "page_00001.jsonl.gz", rows[:500])
    write_jsonl_gz(snapshot / "Game" / "page_00002.jsonl.gz", rows[500:])
    manifest = {
        "snapshot_date": "2026-01-01",
        "partial": False,
        "tables": [{"table": "Game", "expected_rows": 501, "rows": 1001, "count_matches": False, "partial": False}],
        "count_failures": ["Game"],
    }
    (snapshot / "crawl_manifest.json").write_text(json.dumps(manifest))
    from pcgw_data.crawl import recount_snapshot

    result = recount_snapshot(snapshot)
    assert result["tables"][0]["rows"] == 501
    assert result["tables"][0]["count_matches"] is True
    assert result["count_failures"] == []


def test_recount_keeps_genuine_failures(tmp_path):
    snapshot = tmp_path / "raw" / "2026-01-01"
    write_jsonl_gz(snapshot / "Game" / "page_00001.jsonl.gz", [{"page_id": "1", "page_name": "G"}])
    manifest = {
        "snapshot_date": "2026-01-01",
        "partial": False,
        "tables": [{"table": "Game", "expected_rows": 2, "rows": 1, "count_matches": False, "partial": False}],
        "count_failures": ["Game"],
    }
    (snapshot / "crawl_manifest.json").write_text(json.dumps(manifest))
    from pcgw_data.crawl import recount_snapshot

    result = recount_snapshot(snapshot)
    assert result["count_failures"] == ["Game"]
