<!--
Template. Copy into the dispatch prompt (or a scratch file) for a role agent.
Keep it free of hostnames, addresses and personal identifiers.

The `role:`, `model:` and `issue:` lines are read by machines (the guard hook): each alone at the start of its line,
lowercase key, exactly one value. `role:` is one role name from roles/. `model:` is the exact model id or alias passed
to the dispatch, never `inherit`. `issue:` is `owner/repo#N` for an open GitHub issue.

The `research:` line stands alone and has one value, `n/a - <reason>` or `ladder - <the sources to follow, in order>`.
A claim about a vendor, a price, a version or a limit needs the ladder.
-->

# Work brief

role: builder
model: claude-sonnet-5-5
issue: owner/repo#0

research: n/a - editing the repository's own files; no outside facts needed

- Task / owner:
- Outcome and who uses it:
- In scope / non-goals:
- Acceptance criteria, with observable examples (input and expected output):
- Language and runtime (Python version, or Windows PowerShell 5.1 / PowerShell 7), target OS:
- Base commit, branch or worktree (absolute path) and permitted files:
- Fix round number and prior findings: round 1 (none) | round N addressing findings <numbers> from <report>. A third round on the same finding class is not dispatched; the Warchief escalates instead.
- Domain packs to load (from packs/): <names, or none>. The report must say which it loaded.
- Data class and what must not appear (real hostnames, addresses, usernames, employer or customer names, secrets):
- Targeted checks to run locally (CI runs the full gate and is the judge):
- Safe-run command (dry-run, -WhatIf or fixture run) that proves the script does what it says without touching anything real:
- Stop conditions (ambiguous scope, a check that would have to be weakened, security-sensitive code unsure): the agent returns its report instead of guessing.
- Required approvals: the agent never pushes, merges, tags, releases or runs against a live system. Note what the Warchief will do after the report and where the human's approval is recorded (the human's own message, not this file).
- Evidence the report must carry (gate exit code, red evidence, revert check, safe-run output, other gates as pass | fail | not-run | n-a):
- Report format and line cap (default 12 lines of free text; header fields, the role's report fields and the NEEDS line are exempt and never dropped):
