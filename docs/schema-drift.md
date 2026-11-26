# Schema drift

A baseline stores an observed response shape. Shape properties record JSON types, nesting, and whether a field appeared in every observed object at that location. Array element structure is aggregated across elements and samples. Empty arrays offer no element-type evidence. A single observation can make a field appear required even when the documented contract allows it to be absent.

| Change | Classification |
| --- | --- |
| Field added | Nonbreaking |
| Field removed | Potentially breaking |
| Type or nullability changed | Potentially breaking |
| Field became optional | Potentially breaking |
| Field became required | Nonbreaking for a response consumer |

These are heuristics on observed responses. A strict consumer can reject new fields, and rare response variants can make a change appear or disappear. Use the formal JSON Schema and consumer requirements when reviewing it.

```powershell
$eg = '.\.venv\Scripts\endpointguard.exe'
& $eg baseline checks.yaml -o approved.baseline.json
& $eg diff checks.yaml --baseline approved.baseline.json -o reports/drift
& $eg baseline checks.yaml -o approved.baseline.json --preview
& $eg baseline checks.yaml -o approved.baseline.json --approve
```

Capture requires passing GET checks with JSON evidence. Review the read-only preview before replacement. An approval captures fresh observations and shows their comparison before writing. A selected-endpoint replacement preserves other existing entries. A full replacement reports the count of removed endpoint entries. If the approved content changes during capture, restart the review. The first write uses a same-directory hard link so a concurrent creator cannot be overwritten. Replacement uses atomic file rename.

Format 1 baselines remain readable. Baselines contain retained field names and type metadata, so keep them in a controlled location. Reports display field labels only when listed in `report_fields`. Other field segments appear as `*`.
