# Dashboard fixtures

One JSON file per API response of a small synthetic project `demo` (12 nodes: populations, traits
and measures, 6 studies, 2 plans) and an unreadable project `old`. Every file validates against its
schema in `simmgr/dash/schemas/` (`tests/dash/test_dash_schemas.py`), so the interface can be built
and tested on them while the data layer is written.

`index.json` maps a request to its file. The key is the route path, then `?` and the query
parameters sorted by name and URL-encoded (Python's `urllib.parse.urlencode`), leaving out
parameters with empty values. `by` is a comma-separated list of dimensions; `path` is a JSON
array of keys (strings, numbers, or `null` for "(none)"). The static export uses the same keys.

Conventions in every response:

- `state` is one of the six groups (`done running queued pending blocked failed`); `status` is
  simmgr's exact status. Packing groups are `group_id`, never `group`.
- `live: true` marks a value that comes from the live overlay (not yet collected), with
  `live_note` saying why.
- Project responses carry `project`, `fingerprint`, `registry_as_of`, `live_as_of`.
- Errors are `{"error": {"code", "message"}}` with HTTP 400, 401, 403, 404 or 409 (a project that
  cannot be read).
- `/api/changed?since=` takes the `fingerprints` map of the previous answer, JSON-encoded, and
  lists the projects whose fingerprint differs; the first poll sends no `since`.
- `/api/refresh` runs the Slurm queries now (at most every 10 s) and lets the overlays recompute.

The files are static and hand-maintained; `test_dash_schemas.py` validates every one, and the
server's tests validate real responses against the same schemas.
