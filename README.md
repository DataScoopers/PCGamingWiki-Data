# PCGamingWiki Data

PCGamingWiki Data builds dated CSV and Parquet snapshots of the PCGamingWiki Cargo tables. It is meant as a data source for launchers, self-hosted services, websites, and research.

The crawler uses the MediaWiki API at pcgamingwiki.com. It does not scrape HTML. It logs in with a bot password and paces itself under the wiki rate limit of 60 requests per minute. The default pacing is one request per 2 seconds.

## Data

The main tables are:

- `games`: one row per game page, with release dates, license, and links
- `software`: software pages
- `languages`: interface, audio, and subtitle rows from the L10n table
- Feature tables such as `availability`, `api`, `audio`, `video`, `input`, `middleware`, `multiplayer`, `vr`, `cloud`, `game_data`, `game_engines`, `store_features`, `store_keys`, `drm_gfwl`, `drm_safedisc`, `drm_starforce`, `ai`, `controller`, `xdg`, `mods`, `companies`, and `engines`
- Relationship tables named `<table>__<field>` for every Cargo list field, for example `games__genres`, `games__developers`, and `games__steam_appid`
- `store_ids`: a convenience table of Steam and GOG store IDs

Every table is written as CSV and Parquet with identical rows. Each snapshot includes a manifest, validation report, checksums, schema documentation, and legal notices.

Date columns use ISO 8601 prefixes. `YYYY` means the wiki only records a year, `YYYY-MM` means year and month, and `YYYY-MM-DD` is a full date. Tri-state values such as `true`, `false`, `hackable`, `limited`, `n/a`, and `unknown` are kept as the original strings.

See [DATA_DICTIONARY.md](DATA_DICTIONARY.md) in each snapshot for the full schema and [DATA_NOTICE.md](DATA_NOTICE.md) for redistribution notes.

## Build a snapshot

Install dependencies:

```sh
uv sync
```

Copy `.env.example` to `.env` and fill in a PCGamingWiki bot password. You can create one under Special:BotPasswords on the wiki. The bot needs the cargo query right.

```sh
cp .env.example .env
```

Crawl PCGamingWiki and build the tables:

```sh
uv run pcgw-data all
```

A full crawl takes about 55 minutes at the default pacing. Output is written to `data/dist/YYYY-MM-DD`. Raw API responses are written to `data/raw` and are not release artifacts. An interrupted crawl resumes from the raw cache without re-requesting finished pages.

Useful variants:

```sh
uv run pcgw-data crawl --limit-pages 1
uv run pcgw-data crawl --tables Game,L10n
uv run pcgw-data crawl --force
uv run pcgw-data build --snapshot-date 2026-11-28
uv run pcgw-data build --allow-partial
```

## Automation

The monthly GitHub Actions workflow runs at 05:11 UTC on the first day of the month. It crawls the wiki, builds the dataset, validates it, and publishes a dated GitHub release with the CSV, Parquet, and documentation files.

The pull request workflow runs ruff, pytest, and zizmor.

## Legal

This is an independent project. It is not affiliated with, endorsed by, or sponsored by PCGamingWiki.

The BSD Zero Clause License covers only the source code in this repository. The data is derived from PCGamingWiki and its contributors under CC BY-NC-SA 3.0. It is for non-commercial use only, and redistributions must use the same license. The PCGamingWiki robots.txt declares `ai-train=no`, so the dataset must not be used to train AI models.

Read [DATA_LICENSE.md](DATA_LICENSE.md), [DATA_NOTICE.md](DATA_NOTICE.md), and [DISCLAIMER.md](DISCLAIMER.md) before using or redistributing generated data.

## Development

```sh
uv run pytest -q
uv run ruff check src tests
```

Tests use local fixtures and do not call PCGamingWiki.

## License

0BSD for the code. CC BY-NC-SA 3.0 for the data. See [LICENSE](LICENSE) and [DATA_LICENSE.md](DATA_LICENSE.md).
