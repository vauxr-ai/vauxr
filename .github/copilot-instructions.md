# Pull request reviews

During code review, use only the checks listed below. Comment only when the diff provides concrete evidence that a check is violated. Point to the affected line and explain the impact. Skip praise, style preferences, speculative concerns, and findings already raised. If no listed check applies, leave no inline comments.

## Review checks

**Function comments and docstrings.** State what the function does and why it is needed. One sentence is enough when it covers both; keep the summary to three sentences at most. A separate brief note is optional for non-obvious behavior, such as required call ordering or an unexpected side effect. Do not ask for a comment on a self-explanatory function or flag the absence of an optional note.

**PR explainers and visuals.** Keep existing explanations and visuals when they already make the change clear. If a specific relationship, execution path, or before/after behavior is still hard to follow, explain the gap and suggest the smallest improvement. Use Mermaid when it is sufficient. When richer layout or interaction is useful, include a legible static preview in the PR and link a self-contained, offline HTML or SVG GitHub Actions artifact for the reviewed commit. Label relationships, make details available on keyboard focus as well as hover, and verify the downloaded artifact offline. Refresh the preview and artifact when the depicted behavior changes. If you cannot publish or verify the artifact, ask the author to address the specific gap rather than claiming it exists.
