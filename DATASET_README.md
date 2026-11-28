# PCGamingWiki data snapshot

This directory contains one dated snapshot of the PCGamingWiki Cargo tables.

`games` contains one row per game page. Feature tables such as `availability`, `video`, `input`, and `languages` carry per-game technical metadata. Relationship tables named `<table>__<field>` hold one row per value of a Cargo list field and use `page_id` and `position` as keys. `store_ids` is a convenience table of Steam and GOG store IDs.

Every table is present as CSV and Parquet. Both formats contain the same rows. Scalar columns keep the original PCGamingWiki strings. Date columns use ISO 8601 prefixes: `YYYY` for year-only values, `YYYY-MM` for month-only values, and `YYYY-MM-DD` for full dates.

Start with these files:

- `manifest.json` for snapshot scope and row counts
- `validation.json` for validation results
- `DATA_DICTIONARY.md` for table and column definitions
- `DATA_NOTICE.md` for redistribution notes
- `DATA_LICENSE.md` for the data license
- `DISCLAIMER.md` for the project disclaimer
- `checksums.sha256` for file checksums

The data is derived from PCGamingWiki and its contributors under CC BY-NC-SA 3.0. It is for non-commercial use only. It must not be used to train AI models.
