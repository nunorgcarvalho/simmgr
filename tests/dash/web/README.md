# Interface tests

The dashboard's interface (`simmgr/dash/web/`) runs here on fixtures, with no project and no
Slurm.

- `fixture_server.py` serves the page and answers `/api/...` from `../fixtures/` (the data
  layer's fixtures) and `fixtures/` (the few more the acceptance run descends through, written by
  `make_extra_fixtures.py` from the former). To look at the interface:
  `python tests/dash/web/fixture_server.py --port 8765`, then open `http://127.0.0.1:8765/`.
- `acceptance.mjs` is the scripted Playwright run of design section 10.1 (D3): it starts the
  server, drives Chromium, checks, and writes screenshots of every level at 1600 and 1200 px in
  both themes to `--out` (default `screens/`, not committed). Exit code 0 when every check holds.
  It needs Node and the `playwright` package with its Chromium; Playwright is not a simmgr
  dependency, so point `PLAYWRIGHT_DIR` at a directory whose `node_modules` has it:

      PLAYWRIGHT_DIR=/path/to/dir node tests/dash/web/acceptance.mjs --out /tmp/screens

- `test_interface.py` validates the extra fixtures against the schemas and runs the acceptance
  run (without screenshots) when Node and Playwright are found; otherwise that test is skipped.
