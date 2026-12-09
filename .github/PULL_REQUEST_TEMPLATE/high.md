## High: <change name>

<!-- This file starts as the branch's spec (docs/specs/<branch>.md) and becomes the pull request's
     description: gh pr create --body-file docs/specs/<branch>.md
     The maintainer writes Why and Acceptance. The Verified section is filled in after the work.
     docs/review-tiers.md -->

### Why
<the problem, who it affects, and why now>

### Acceptance
1. Given <state>, when <action>, then <outcome>.
2. Given <state>, when <action>, then <outcome>.
3. Given <invalid or hostile input>, when <action>, then <it is refused and logged>.

### Out of scope
- <what this change will not do>

### Boundaries for the AI
- Do not touch: <paths>
- Ask first: <anything not covered above>

### Failure modes
- If this is wrong, <what happens: a wrong order sent, access granted, the audit chain broken>
- How it would be noticed: <test, replay mismatch, log line>

### Open questions
<!-- One line each, as [NEEDS CLARIFICATION: question]. The hook holds edits to high paths until
     every one is answered and removed. -->

### Verified
<!-- The gate checks these itself and needs no box: CI green, a test added, the size limit,
     the entry in docs/DECISIONS.md. The boxes below are the ones only a person can vouch for. -->
- [ ] Each acceptance line has a test: <names>
- [ ] Replay re-derives the audit log for an affected run: <run directory>
- [ ] AI review read; findings fixed or answered: <summary>
- [ ] I read the full diff myself

### Rollback
<how to undo it: revert the commit, a flag, or a config value>
