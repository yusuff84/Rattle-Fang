# Cost of request fields

A one-time measurement for [pull request 597](https://github.com/hvckfy/Rattle-Fang/pull/597). It is not meant to be merged.

One [server](input_probe.rt) calls `Request::query_u64` and `Request::multipart`. It is built from base `b3321b89` and head `ec1088ce` in the same directory, with proofs, the same toolchain and the release optimization, and both builds are measured on one runner. [The script](measure.py) checks the status and the whole body of every response, and any mismatch ends the run without a result.

## Metrics

- **Instructions and allocator calls:** Callgrind counts 500 and 100 requests, and the difference is divided by 400. An allocator call is a call that enters the heap from outside it: allocate, reallocate or free. Three repetitions per build.
- **Peak resident memory:** `VmHWM` of a new server process, without Valgrind, after one upload. Twelve rounds per build. The base build runs twice in each round as an A/A control, and each round starts with another build.

## Decision rule

The rule was fixed before the first run.

1. Head uses less, or more, of a metric only if every head value is on one side of every base value and the medians differ by more than a floor.
2. For Callgrind, the floor is the whole spread of the `plain` control over both builds. This request calls neither function.
3. For memory, the floor is the larger of 1% and the difference between the medians of the two base series. The A/A row, judged with a floor of 1%, must itself show no difference; otherwise the memory result of that case is void.
4. Anything else is "no difference shown".
5. A case where head uses more is reported with its cause. The result holds for these cases only. It says nothing about latency, throughput or the ordinary request path.
