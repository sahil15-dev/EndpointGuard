# Architecture and measurements

The Typer CLI loads a size-limited YAML mapping and validates it before scheduling work. The async engine holds an endpoint semaphore for each series of sequential samples. Each attempt resolves the configured host, checks every DNS answer, and connects to a validated address while preserving Host and TLS identity. A single verified CA context is constructed per run. Attempts use separate clients and connections so a socket established for one authority cannot be reused for another.

A completed final attempt supplies a status and timing. Successful-status GET bodies also supply schema and freshness evidence, and can contribute to a structural snapshot. Expected-status failures retain status and response-header timing. The engine skips those bodies. Timeout and transport failures supply issue records without a completed timing. Retry notices are advisory unless strict warning handling is enabled.

## Timing definitions

- The attempt deadline includes DNS, connection, and any permitted response-body transfer.
- The latency sample starts after DNS resolution and client construction. It measures elapsed time for the final exchange, including connection/TLS setup, headers, and the body when read. Schema validation is outside that measurement.
- Each series keeps only completed final attempts. p50 and p95 use linear interpolation over ordered samples. With one sample, the HTML and terminal show one measured value. JSON keeps its compatible percentile fields.
- Run duration covers concurrent check execution and retry backoff. It excludes configuration loading, report writing, and local-demo baseline capture.

A diagnostic localhost run of 0.1.0 showed that creating the HTTP client and CA context synchronously cost roughly 270–420 ms per attempt on the development host. While one task was waiting on a socket, setup for other tasks could occupy the event loop and inflate that request's elapsed time. Sharing the CA context addresses that source of blocking while keeping a verified TLS context and independent connections. These observations describe one environment. The demo adds 180 ms of delay to the slow endpoint and real measurements still include scheduling and network overhead.
