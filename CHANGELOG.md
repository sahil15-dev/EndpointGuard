# Changelog

## 0.2.0

- Added `init`, offline `validate`, read-only `diff`, offline `report`, and baseline replacement previews.
- Introduced version 2 JSON evidence with bounded schema diagnostics, individual latency measurements, and before/after drift metadata. The offline viewer accepts version 1 reports. Baselines retain format 1.
- Added interactive endpoint search, filters, sorting, latency dot plots, and before/after comparison in standalone HTML. Included theme switching, responsive layouts, and print styling.
- Masked field labels by default and prevented raw schema values and instance values from entering diagnostic reports. Added file-path checks and strict YAML mapping keys.
- Moved CA context creation outside concurrent attempts to reduce event-loop blocking while retaining per-attempt connections.
- Refreshed local demo visuals, usage instructions, and release verification.

## 0.1.0

- Added read-only GET and HEAD checks for status, timing, headers, Draft 2020-12, and freshness.
- Added approved response-shape baselines and drift classification.
- Added terminal, JSON, JUnit XML, and HTML reports, an offline demo, and CI.
