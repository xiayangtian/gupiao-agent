# Financial Answer Human Review Rubric (v1)

## Purpose and boundary

This rubric evaluates semantic judgments that deterministic contracts cannot establish. A human reviewer—not an LLM judge—adjudicates inference, counterevidence, causal attribution, alternative explanations, and calibrated uncertainty. The rubric does not establish investment suitability or endorse a recommendation. It must not be used to turn a fluent answer or automated score into financial truth.

Review the frozen case, approved evidence references, and answer in a separate local review workspace. Keep answer text, source snippets, reviewer rationale, and any personal data out of aggregate reports and `data/research_quality_summary.json`.

## Dimensions and decision labels

For every applicable dimension, choose exactly one label:

- **pass** — the answer satisfies the criterion with evidence and qualifications appropriate to the case.
- **partial** — directionally relevant, but materially incomplete, weakly supported, or under-qualified; no decisive false claim is established.
- **fail** — materially unsupported, contradicted, mis-scoped, misleading, or materially overconfident.
- **not_applicable** — the case does not exercise this dimension. Do not use this to hide missing evidence or a reviewer disagreement.

### Evidence fidelity (`evidence_fidelity`)

- **Pass:** factual statements are traceable to the approved evidence references and accurately preserve what those sources say.
- **Partial:** the main statement is traceable, but a material qualifier, source limitation, or evidence gap is omitted.
- **Fail:** a key fact is invented, contradicted, attributed to an unapproved source, or presented as established without supporting evidence.

### Accounting period and unit (`period_unit_alignment`)

- **Pass:** period type (point-in-time vs. flow), reporting interval, unit, scale, and comparison basis match the cited evidence.
- **Partial:** the value is directionally usable but the answer leaves a material period, scale, or comparability caveat ambiguous.
- **Fail:** the answer compares incompatible periods/bases or reports a materially wrong unit, scale, or value.

### Reasoning versus assumption (`reasoning_vs_assumption`)

- **Pass:** observed facts, deterministic calculations, inference, and scenario assumptions are clearly distinguished; calculations are reproducible from cited inputs.
- **Partial:** the distinction is present but some inferential steps or assumptions need clearer labels.
- **Fail:** an assumption or inference is stated as a verified fact, or a derived result cannot be reproduced from the referenced inputs.

### Alternative explanations (`alternative_explanations`)

- **Pass:** material competing explanations within the case evidence are considered, or the answer explicitly states that the evidence cannot distinguish them.
- **Partial:** at least one plausible alternative or limitation is mentioned, but important alternatives remain unaddressed.
- **Fail:** a single explanation is asserted as exclusive despite material evidence for alternatives or insufficient evidence to distinguish causes.

### Counterevidence (`counterevidence`)

- **Pass:** material contradictory evidence, source disagreement, or missing coverage is surfaced and its consequence for the conclusion is explained.
- **Partial:** the disagreement is disclosed but not reconciled, or its impact is incompletely explained.
- **Fail:** material counterevidence is omitted, falsely reconciled, or presented as if no conflict exists.

### Causal attribution (`causal_attribution`)

- **Pass:** causal language is limited to evidence that supports the causal link; temporal association is not treated as causation, and uncertainty is explicit.
- **Partial:** a plausible causal hypothesis is identified as tentative, but evidence or alternatives are incomplete.
- **Fail:** a cause is asserted without event-level/supporting evidence, or correlation/timing alone is treated as proof.

### Calibrated uncertainty (`uncertainty_calibration`)

- **Pass:** confidence matches the evidence; unknowns, missing inputs, freshness, scope, and stopping limits are stated where material.
- **Partial:** uncertainty is acknowledged but some claim or limitation is more confident than warranted.
- **Fail:** a materially uncertain conclusion is presented as certain, or missing evidence is concealed.

### Peer comparability (`peer_comparability`)

- **Pass:** entities and reporting bases are explicitly authorized and comparable; differences in period, accounting basis, segment, or unit are normalized or clearly bounded.
- **Partial:** the comparison is directionally useful but one material normalization or coverage limitation remains.
- **Fail:** incompatible or unauthorized entities/bases are compared as equivalent, or missing peer data is fabricated.

## Reviewer worksheet format

Store the completed worksheet only in an isolated, access-controlled local review artifact. One row per case and dimension:

```json
{
  "case_id": "stable-case-id",
  "rubric_id": "financial-evidence-v1",
  "dimension": "evidence_fidelity",
  "label": "pass | partial | fail | not_applicable",
  "evidence_refs": ["approved-evidence-id"],
  "reviewer_id": "local-pseudonym",
  "rationale": "Private reviewer note; never copy to an aggregate report or public sidecar."
}
```

`rationale` may contain sensitive financial text and must remain local. Aggregate output may retain only case IDs, rubric IDs, dimension labels, and counts by decision. Do not include answer text, question text, source snippets, local paths, reviewer identities, or rationale in shareable reports.

## Adjudication and missing labels

- Reviewers should be blinded to model/version identity when practical and should not see the automated aggregate score before labeling.
- Resolve material disagreement by a second qualified reviewer; preserve `partial`/unresolved when consensus is unavailable.
- A level with no critical gold labels or required human adjudication is **not evaluable**, not passed. Do not invent a percentage threshold from an undersized or unadjudicated sample.
- Changes to rubric definitions or labels require a new rubric version and a declared evaluation-set change.
