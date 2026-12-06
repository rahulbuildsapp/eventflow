# Bulk Database & ORM Benchmark Guide

Isolated local benchmark environment under `bulk/` containing its own PostgreSQL cluster, media files, virtual environment, and data-generation scripts. It does not touch your development database and is designed for testing query plans, N+1 queries, and dirty-data edge cases at scale.

To remove everything: `./bulk/ctl.sh stop && rm -rf bulk` from the project root.

## 1. Initial Setup

```bash
./bulk/ctl.sh setup
```

On the first run, this creates `bulk/venv`, installs project dependencies, initializes an isolated PostgreSQL cluster in `bulk/pgdata` (port `55432`, Unix socket only), applies Django migrations, loads ~300K synthetic rows via `COPY`, and links sample media in `bulk/media`. Setup ends with a data-quality audit—the reported defects are seeded intentionally to surface dirty-data edge cases.

## 2. Running Queries & Benchmarks

```bash
./bulk/ctl.sh status                                     # check cluster status
./bulk/ctl.sh sql -c "SELECT count(*) FROM events_rsvp;" # run raw SQL
./bulk/ctl.sh sql                                        # interactive psql session
./bulk/ctl.sh exercises                                  # 12 naive-vs-correct SQL lessons
./bulk/ctl.sh exercises --only 11 --explain              # single lesson with EXPLAIN query plan
./bulk/ctl.sh orm                                        # N+1 query counts, prefetch, Subquery checks
./bulk/ctl.sh shell                                      # Django shell against the benchmark DB
./bulk/ctl.sh serve                                      # local server on http://127.0.0.1:8000/
```

The server and shell run with `rsvp.settings_bulk`, reading from the isolated PostgreSQL cluster without requiring Redis, Celery, or SMTP.

In the shell, `DEBUG=True` is enabled so you can inspect the queries executed by any queryset:

```python
from django.db import connection, reset_queries
from events.models import Event

reset_queries()
list(Event.objects.all()[:10])
print(len(connection.queries))
```

## 3. Reloading & Resetting Data

```bash
./bulk/ctl.sh load              # reload default ~300K dataset with deliberate anomalies
./bulk/ctl.sh load 5 0          # ~1.5M rows, clean dataset (no seeded anomalies)
./bulk/ctl.sh clear             # stop cluster and delete pgdata/ and media/event_img/
./bulk/ctl.sh setup             # rebuild after clear
```

To generate a dataset with a custom seed directly:

```bash
./bulk/venv/bin/python bulk/generate.py --dsn "$(./bulk/pg.sh dsn)" --seed 999 --truncate
```

## Files

| Path | Purpose |
|---|---|
| `ctl.sh` | Unified CLI entrypoint for cluster lifecycle, data loading, and benchmark runs |
| `pg.sh`, `psql` | Isolated cluster control and `psql` wrapper |
| `generate.py` | Bulk loader (~300K–1.5M rows via `COPY`), seeded anomalies, and data-quality audit |
| `exercises.py` | 12 SQL benchmarks comparing naive queries against correct implementations |
| `orm_check.py` | ORM equivalents with query counts, `prefetch_related`/`Subquery` checks, and timings |
| `fetch_images.py` | Links a local photo pool across generated image paths |
| `verify_schema.py` | Validates `COPY` targets against the migrated Django schema |
| `make_admin.py` | Provisions a local admin user for `/admin/` |
| `pgdata/`, `media/`, `venv/` | Locally generated artifacts (git-ignored and safe to delete) |

## Notes

- Always use `--settings=rsvp.settings_bulk` when invoking `manage.py` manually (`ctl.sh shell` and `ctl.sh serve` set this automatically); `rsvp.settings` targets your regular database.
- The benchmark cluster binds only to a Unix socket inside `bulk/` (port `55432`) with no TCP listener.
- `fsync=off` trades crash safety for faster local seed and benchmark resets in this disposable cluster.
- Seeded anomalies are intentional test cases: stale `EventAnalytics` counters, cancelled RSVPs mixed into raw counts, placeholder strings such as `"N/A"` passing `IS NOT NULL`, and similar dirty-data edge cases.
- For additional ORM background, see `ADVANCED_ORM_STUDY_GUIDE.md` in the repository root.
