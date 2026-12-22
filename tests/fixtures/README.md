# Test fixtures

Real MCRIT reports, captured from a live backend so the result pages can be rendered
offline. Everything here is the **backend's** wire format — what `McritClient` hands
to the views — not MCRITweb's.

`tests/fixtureData.py` loads them and serves them through `CorpusMcritClient`.

## The corpus

Thirteen samples on a local `docker-mcrit` instance:

| family | samples | note |
|---|---|---|
| win.citadel | 3 | versions 1.3.5.1, 1.3.4.0, 0.0.1.1 |
| win.vmzeus | 2 | 2.x and 3.x |
| win.dridex | 2 | |
| MSVC | 6 | `is_library`, 2003–2013 x86, ~330k functions |

The library family is what makes these fixtures worth having: library matching and
the non-library scores only mean anything against a corpus that contains one.

All samples predate 2015, so nothing here is redacted — filenames and hashes are as
captured.

## What is here

| file | content |
|---|---|
| `status`, `version` | backend identity, for the admin server page |
| `families`, `samples` | the whole corpus, untrimmed; each family carries its samples |
| `queue`, `queue_statistics` | 17 finished jobs, for the jobs page |
| `matches_for_sample.*` | 1-vs-corpus match report, sample 0 |
| `matches_for_sample_vs.*` | 1-vs-1 match report, samples 1 and 3 |
| `matches_for_query.*` | query report — `is_query`, negative sample id |
| `cross_compare.*` | cross compare over five samples |
| `unique_blocks.*` | unique blocks for a family, with its YARA rule |
| `maintenance_*.*` | the three maintenance jobs (`rebuildIndex`, `recalculatePicHashes`, `recalculateMinHashes`) and their results, one per branch of `result_maintenance.html` |
| `functions_reference_<id>` | first 100 functions of a reference sample, graphs intact |
| `functions_matched` | every function the 1-vs-1 page resolves by id, graphs dropped |
| `openapi` | the backend's `GET /openapi.json` (familiary/mcrit#335), copied from mcrit's `mcrit/server/openapi.json` (familiary/mcrit#388) rather than by `regenerate.py`; for `/api/openapi.json` and `/api/docs` |

Each report is a `.job` and a `.result` pair: `data.result()` dispatches on
`job_info.parameters`, so the job record is as load-bearing as the report.

## Regenerating

```bash
python tests/fixtures/regenerate.py [http://127.0.0.1:8000]
```

It finds jobs by method name and recency rather than by id, so it runs against any
instance that has one finished job of each type. If a type is missing it says so and
writes nothing for it, rather than leaving a stale fixture in place.

Families are read one at a time, from `/families/{id}?with_samples=true`, because the
`/families` collection does not carry a family's samples — storage does not keep that
list, and only the single-family endpoint fills it in. `data.get_sample_versions`
reads sample versions straight off the family entry a result page already holds, so a
`families` fixture captured off the collection leaves that path untested.

Two things are trimmed, and both trims are load-bearing rather than cosmetic — read
the module docstring in `regenerate.py` before changing them. In short: the reference
function pool keeps its `xcfg`, because `clusterLinkHuntResult()` rebuilds an
`SmdaFunction` from every entry it is given; and the by-id pool must be *complete*
for the reports it serves, because `data.py` indexes that lookup directly instead of
tolerating a miss.

Of the filtered result views, `?famid=` and `?funid=` render against these fixtures
as they stand, and so does `?samid=` on `matches_for_sample_vs` - a 1-vs-1 report
matched one sample, so a pool that is complete for the report is complete for its
`?samid=` page too. `?samid=` on the 1-vs-corpus and query reports is the one that is
not: it keeps every match against the chosen sample, `assign_matched_offsets` then
asks for matched entries beyond the pool, and the view renders `result_corrupted.html`.
Widen the pools when a test needs that.

## `cfg_loop_functions.json`

Not part of the corpus above, and not touched by `regenerate.py`: five real
functions (with `xcfg` and `picblockhashes` intact) captured by hand from a
different live instance for issue #204's CFG dot-graph/loop-detection equivalence
tests. See the module docstring of `tests/testCfgLoopDetection.py`, which loads it
directly rather than through `CorpusMcritClient`.
