# Security model

Only check endpoints you are authorized to monitor. The YAML allowlist is an explicit operator decision. Endpoint Guard does not establish ownership or grant authorization. Ensure the service implements GET and HEAD safely before running checks.

- The engine rejects unapproved URLs, user information in URLs, unsupported methods, redirects, and private or otherwise disallowed DNS destinations. All returned DNS addresses must satisfy public-address policy. It uses the first validated address while preserving the original HTTP authority and TLS server name. It ignores environment proxy and CA overrides.
- The localhost demo grants only its bound HTTP loopback origin a temporary exception. The normal CLI exposes no private-target switch.
- Timeouts, retries, concurrency, samples, input sizes, and response bodies have limits. Successful GET requests accept up to 1 MiB using identity encoding. Transient status retries and per-attempt timeouts do not create a load-testing workload.
- Reports omit request values, URLs, bodies, cookies, and schema constants, patterns, and enums. Schema diagnostics use known validator keywords and JSON types. Use publicly shareable endpoint names. Field labels require an explicit `report_fields` declaration and known credential values are masked. A report cannot recognize every secret that an operator deliberately labels as public. Treat preexisting JSON reports as untrusted and share only reports whose public labels you have reviewed.
- Baselines preserve retained structural field names. Store them as sensitive local artifacts if field names can reveal application data. Inputs are limited to regular files and the CLI rejects explicit network or reserved device paths. Protect directories where reports and baselines are written.

This is application-layer destination validation. It does not replace network egress controls or account for local routes that map public IP ranges to internal services. Private services, redirects, custom trust bundles, and configured proxies are outside the standard CLI scope.
