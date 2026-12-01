# Engineering areas that need owner input

Source inspection cannot establish whether a team has adopted these policies. No decision is inferred from
repository frequency. A team owner must either provide a separately reviewed policy/check or record a future
decision here.

| Area | Current handling | Required input |
| --- | --- | --- |
| Code review, approvals, commits, branching and releases | Not measured | Owner-provided policy or separate process check |
| Test strategy, flaky tests, integration and end-to-end coverage | Partial source evidence only | Owner-defined expectations and an appropriate test/CI check |
| Threat modelling, key management, vulnerability and supply-chain response | Not measured | Security owner policy and separate security checks |
| Operations, observability, timeouts, retries and shutdown | Some code patterns are observable | Service owner requirements and runtime checks |
| API compatibility, data ownership and migrations | Not reliably inferred | API/data owner policy and compatibility checks |
| Developer setup, build commands and IDE support | Documentation may exist | Maintainer-approved onboarding requirements |
| Accessibility and internationalisation | Not measured | Product/accessibility owner requirements and suitable checks |

These rows are scope statements, not accepted policy. Record a decision only after the named owner has reviewed
the proposed rule and its enforcement method.
