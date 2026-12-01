# Vendored scripts

Plain UMD builds, served as classic scripts so the page runs with no build step and opens
from disk (design section 7.3). Each file defines one global.

| file | package | version | global |
|---|---|---|---|
| `preact.umd.js` | preact (`dist/preact.min.umd.js`) | 10.24.3 | `preact` |
| `preact-hooks.umd.js` | preact (`hooks/dist/hooks.umd.js`) | 10.24.3 | `preactHooks` |
| `htm.umd.js` | htm (`dist/htm.umd.js`) | 3.1.1 | `htm` |

Taken from the npm tarballs (`npm pack preact@10.24.3 htm@3.1.1`). The only change is that the
trailing `//# sourceMappingURL=` comments were removed, since the maps are not vendored.
Licenses: `LICENSE.preact` (MIT), `LICENSE.htm` (Apache-2.0).

To upgrade, replace the three files from the new tarballs, update this table, and run the
interface tests (`tests/dash/web/`).
