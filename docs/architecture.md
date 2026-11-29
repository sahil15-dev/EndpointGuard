# Architecture and measurements

The CLI validates the YAML configuration before scheduling checks. A semaphore caps concurrent endpoints, and each endpoint runs its samples in order. Each attempt resolves the configured host, validates the returned addresses, and connects to the first validated address while preserving the HTTP Host header and TLS server name.

A completed final attempt records the HTTP status and elapsed time. A GET with the expected status can also produce schema and freshness findings and contribute to a baseline. When the status differs from the expected value, the engine records the time to receive response headers and skips the body. Timeouts and transport failures record an issue without a latency sample. Retry notices are advisory unless `--fail-on-warning` is set.

## Timing definitions

- The attempt deadline includes DNS, connection, and any permitted response-body transfer.
- The latency sample starts after DNS resolution and client construction. It measures elapsed time for the final exchange, including connection/TLS setup, headers, and the body when read. Schema validation is outside that measurement.
- Each series keeps only completed final attempts. p50 and p95 use linear interpolation over ordered samples. With one sample, the HTML and terminal show one measured value. JSON keeps its compatible percentile fields.
- Run duration covers concurrent check execution and retry backoff. It excludes configuration loading, report writing, and local-demo baseline capture.

The engine creates one TLS verification context before scheduling endpoint checks. This keeps synchronous CA loading out of concurrent attempts. Each attempt uses a fresh client and connection, so sockets cannot be reused across authorities. Demo timings include scheduling and connection overhead in addition to the slow endpoint's 180 ms delay.
