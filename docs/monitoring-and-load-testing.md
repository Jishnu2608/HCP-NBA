# Monitoring and load testing

## Logs

`app/core/observability.py` configures logging for the web process and the worker.

- One line per event: JSON outside a local run, readable text locally (`NBA_LOG_FORMAT=json|text`,
  `NBA_LOG_LEVEL`). Every line carries the request id of its request; responses return it in
  `X-Request-ID` (a client value is kept only if it is a plain 8-64 character id).
- Access log (`nba.access`): method, route **template** (`/api/patients/{patient_id}`), status,
  duration, SQL statements and database time. Never the requested address, its query string, the
  account, or any body.
- Redaction on every record, including uvicorn's: email addresses, `PAT_` / `HCP_` / `NBA_` / `CNT_`
  ids, invitation links, bearer tokens, `token=` / `password=` / `code=` parameters, query
  strings, and any 32+ character opaque string.
- uvicorn's own access log is turned off in the run scripts (`--no-access-log`): it writes the raw
  address, including search text such as `?q=<patient name>`.

## Metrics

`GET /api/metrics`, Prometheus text format. An account with `engine:operate` (the administrator)
may read it; a scraper presents `NBA_METRICS_TOKEN` as `Authorization: Bearer <token>`.

| Metric | Meaning |
|---|---|
| `nba_http_requests_total{method,route,status}` | Requests by route template and status class |
| `nba_http_server_errors_total` | 5xx responses |
| `nba_http_request_duration_seconds` | Latency histogram per route |
| `nba_http_request_db_seconds` | Database time per request, per route |
| `nba_http_request_db_statements_total{method,route}` | SQL statements per route (divide by requests: N+1 detector) |
| `nba_http_requests_in_flight` | Concurrency now |
| `nba_db_statements_total`, `nba_db_seconds_total` | All SQL |
| `nba_db_up`, `nba_db_health_query_seconds` | Database reachable, and how fast |
| `nba_db_pool_size`, `_checked_out`, `_overflow` | Connection pool use |
| `nba_db_pool_timeouts_total` | Requests answered 503 because no connection came free in time |
| `nba_jobs{status}` | Background job queue |
| `nba_process_uptime_seconds` | Process age |

Labels are route templates, methods and status classes only. Counters are per process and reset
on restart: with several server processes, scrape each one.

## Load testing

`backend/loadtest/` (Locust 2.46.7, `pip install -e ".[load]"`):

```
.venv\Scripts\python loadtest\start_load_server.py --workers 4    # terminal 1
.venv\Scripts\python loadtest\run_load.py --label w4              # terminal 2
```

`start_load_server.py` recreates the throwaway PostgreSQL database `nba_load` (that name only),
seeds the standard synthetic population (3,000 patients, 300 HCPs, 10 care managers, 20 reps),
and serves on 127.0.0.1:8200 with mail, AI, the worker, rate limits and the demo reset off, and
the production password-hashing cost. `run_load.py` runs the stepped profile
(10 → 25 → 50 → 100 → 200 → 300 users, one minute each; care managers 50 %, reps 30 %, patients
10 %, admins 10 %, 2-6 s think time, attention polling), samples PostgreSQL connections every 2 s
and writes `loadtest/.tmp/<label>/summary.json`.

### Results, 2026-10-26 (one Windows laptop, 8 logical CPUs; Locust on the same machine)

After the fixes below, 4 server processes:

| Users | Req/s | p50 | p95 | Errors | DB connections (active) |
|---|---|---|---|---|---|
| 10 | 2.4 | 27 ms | 1.1 s | 0 % | 11 (0) |
| 25 | 5.7 | 24 ms | 1.0 s | 0 % | 18 (1) |
| 50 | 11.9 | 20 ms | 1.1 s | 0.2 % | 28 (2) |
| 100 | 23.8 | 32 ms | 1.2 s | 0.6 % | 37 (4) |
| 200 | 35.0 | 630 ms | 3.9 s | 4.3 % | 75 (12) |
| 300 | 19.5 | 2.5 s | 27 s | 25 % | 80 (5) |

Comfortable up to about 100 concurrent users, degrading from about 200 (it was 50 to 100 before).
p95 near 1 s at low load is sign-in (deliberately slow password hashing). Every server error is
now a 503 with `Retry-After` (pool timeout), none a 500. Failures above 200 users are mostly the
operating system resetting connections the server could not accept in time, and 401s from
simulated users whose sign-in was refused with 503.

### Fixes made after the first run

- Work queue (`/api/nba`) and care insights read each page with a fixed number of queries: SQL
  statements per request 397 to 19 for a 50-item queue page, 908 to 19 for 200 items, 257 to 14
  for care insights (synthetic test world). Responses compared byte for byte before and after.
  (`nba.revalidate.current_failures_many`, `serializers.nba_summaries`, `engine_config.all_config`.)
- Sign-in counts the attempt as a failure, commits, then hashes the password without holding a
  database connection; a successful sign-in takes the count back. The limit check and the count
  still run under the same lock, so parallel guesses cannot slip past the limit.
- Pool 10 + 10 per process, request threads limited to the same number, wait 10 s, then 503
  with `Retry-After: 5`. A request can still hold a connection between the steps it runs on
  different threads, so the limit reduces, but does not rule out, waits for a connection.

### First run, 2026-10-25 (before the fixes)

1 server process:

| Users | Req/s | p50 | p95 | Errors |
|---|---|---|---|---|
| 10 | 2.2 | 55 ms | 1.5 s | 1.1 % |
| 25 | 5.0 | 220 ms | 2.3 s | 0.5 % |
| 50 | 6.8 | 2.3 s | 9.0 s | 1.2 % |
| 100 | 1.5 | 31 s | 37 s | 75 % |

4 server processes:

| Users | Req/s | p50 | p95 | Errors | DB connections (active) |
|---|---|---|---|---|---|
| 10 | 2.5 | 49 ms | 1.1 s | 1.0 % | 11 (1) |
| 25 | 6.1 | 44 ms | 1.3 s | 0 % | 16 (1) |
| 50 | 11.4 | 60 ms | 1.7 s | 0.2 % | 24 (4) |
| 100 | 10.4 | 1.1 s | 18 s | 6.0 % | 51 (5) |
| 200 | 9.1 | 1.6 s | 40 s | 19.6 % | 58 (3) |

Breaking point: about 25-50 concurrent users for one process, 50-100 for four. PostgreSQL itself
is not the limit (at most 5 active connections, no lock waits).

### Bottlenecks found in the first run (all fixed above)

1. Pool exhaustion turned into 500 errors after 30 s (`QueuePool limit of size 5 overflow 10
   reached`): 40 request threads per process shared 15 connections.
2. N+1 queries: `/api/nba` ~265 statements per request, `/api/insights/care` ~249.
3. Sign-in held a database connection while hashing the password.

### What limits it now

- CPU in each Python process: throughput tops out near 35 requests/s with four processes on
  this laptop, shared with Locust. More processes or machines raise it; PostgreSQL stays lightly
  loaded (at most 12 active connections, no lock waits).
- Sign-in cost (scrypt N=2^17) is deliberate: a wave of sign-ins is CPU-heavy.
- Still above a few dozen statements: HCP 360 (~52), audit (~48), Patient 360 (~39).

### Limits of these measurements

Single machine (Locust competes for the same CPUs), Windows, local PostgreSQL, synthetic data,
read-heavy browsing (no sends or approvals under load), one run per configuration.
