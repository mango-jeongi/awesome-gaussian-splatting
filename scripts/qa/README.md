# Portal browser acceptance recipes

These CLI recipes exercise a real browser through Playwright CLI; they are not
Playwright Test specifications. Install the pinned CSS development dependencies,
rebuild CSS, and use the workspace SSD Python environment before running them.

```sh
npm ci --ignore-scripts --include=dev
npm run build:css
uv run python -m scripts.qa.build_portal_fixture --output <temporary-portal-directory>
uv run python -m scripts.qa.serve_portal --root <temporary-portal-directory> --port 8893
```

The fixture cycles the current canonical metadata under 5,000 unique synthetic IDs.
Each node references its next 50 peers; all other nodes also reference the first
node. This produces 254,949 directed edges and 4,999 citations of the hub. None of
these synthetic records or edges are canonical observations. The output records
source hashes, asset hashes, fixture counts and build measurements. The generator
refuses output locations inside canonical `data` or deployed `docs` directories.

Open a dedicated browser session at the project base path, then run the recipes:

```sh
npx --package @playwright/cli playwright-cli -s=portal-qa open http://127.0.0.1:8893/awesome-gaussian-splatting/ --browser msedge
npx --package @playwright/cli playwright-cli -s=portal-qa --raw run-code --filename scripts/qa/portal_cold_loads.js
npx --package @playwright/cli playwright-cli -s=portal-qa --raw run-code --filename scripts/qa/portal_controls.js
npx --package @playwright/cli playwright-cli -s=portal-qa --raw run-code --filename scripts/qa/relationship_pagination.js
npx --package @playwright/cli playwright-cli -s=portal-qa --raw run-code --filename scripts/qa/inline_relationships.js
npx --package @playwright/cli playwright-cli -s=portal-qa --raw run-code --filename scripts/qa/dense_graph.js
npx --package @playwright/cli playwright-cli -s=portal-qa close
```

Inspect every returned JSON result and its pass fields; CLI transport success
alone does not prove acceptance. Save evidence in `output/playwright/`. Stop the
owned preview server after QA. The cold-load recipe verifies five distinct
navigation origins with caches disabled, 4× CPU slowdown, 10/1 Mbps and 100 ms
latency. It measures 50 mounted cards through two animation frames. Graph timing
uses 4× CPU slowdown and unthrottled loopback; only ego views have the specified
two-second post-resource target. Cross-origin transfer sizes may be unavailable
without Timing-Allow-Origin. Five samples support a median and slowest result,
not a robust p95 claim.

## Full-corpus storage rehearsal

```sh
uv run python -m scripts.qa.storage_rehearsal --workdir <temporary-directory> --report <report-path>
```

This separate offline recipe clones the current legacy corpus and its provider
and reviewed-extraction sidecars. It verifies v2 round-trip/order/alias/archive
parity, byte-identical generated artifacts, no-op behavior, stale-writer fencing,
rollback, missing/corrupt components and interrupted staging. All mutation and
failure injection occurs in the isolated directory. It refuses work/report paths
inside canonical data or deployed docs. Successful execution does not switch
writer defaults or activate a remote store.

For every missing baseline citation, the rehearsal checks that each inactive
endpoint has a reviewed exclusion. The archived source must name the target in
its references, or the archived target must name the source in its citations.
A missing edge between active papers, a merge, or a reversed citation cannot
serve as exclusion evidence.

## Full offline CLI performance budget

```sh
uv run python -m scripts.qa.offline_cli_budget --workdir <temporary-directory> --report <report-path>
```

This builds an isolated 5,000-record fixture with 254,949 synthetic source
references. It times separate CLI subprocesses for validate, graph, build and a
final validation, including process startup and disk I/O. Fixture preparation
and post-run edge assertions are excluded from timing. It verifies every outgoing
and incoming edge and citation count, checks that the canonical source is unchanged,
and exits unsuccessfully when the 60-second budget is exceeded. Output paths inside
canonical data and deployed docs are refused. The receipt records source/code
hashes, fixture hashes, operation timings and environment details.
