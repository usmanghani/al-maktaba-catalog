# Vendored harvest logic

This directory is the daily harvest logic cloned from
`abuameerkhusraw/al-maktaba-al-basiqa` (commit `3ddb3f3`, 2026-12-17) so
`usmanghani/al-maktaba-catalog` can maintain its own index daily without
cloning or depending on the upstream repository at runtime.

- `harvest.py` — harvests book links from archive.org, multi-book items, and
  configured book sites into `site/data/*.json`
- `classify.py`, `sections.py`, `telegram.py`, `sources/` — classification,
  sectioning, and per-source harvesters
- `../data/*.csv` — source/author/folder configuration vendored alongside
- `../tests/test_harvest.py` — upstream regression tests

Local daily run:
```sh
python3 harvest/harvest.py
python3 refresh_index.py --skip-harvest --catalog-out /data/maktaba/catalog.sqlite
```

GitHub Actions runs the same harvest daily via `.github/workflows/daily-harvest.yml`.
`refresh_index.py` validates the output, refuses a sharply shrunken index, builds
`catalog.sqlite` atomically, and archives the snapshot to S3.
