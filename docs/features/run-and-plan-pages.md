# Run and plan pages

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(RV24, Dan 2026-12-21: result, evidence, decision)

## A run

The page reads from the top: the result (the conversation, as since C1), one
line of evidence (the files changed, the time, the tokens, and a link that
opens Details with the diff and the brief), then the decision bar
(`_decision.html`), with every choice on a result together:

- **Accept / Reject** (RV8): a record only.
- **Ask for changes**: goes to the reply box, which starts a follow-up.
- **Revert** (`app/revert.py`): one new commit, `hub: revert run N - title`,
  that applies the run's commit (`hub: run N - title`) backwards to the files
  it changed. The run's report (`runs/N.md`) and STATE.md stay. The patch
  applies whole or not at all, so if later work changed the same lines,
  nothing changes and the page says so. It is refused while the project has
  uncommitted changes, when the run's commit isn't on the checked-out branch,
  when it changed no files, or when it was reverted already; the bar says
  which. The route claims the project as a Git panel action does, so no run
  commits meanwhile, and marks the result rejected ("Reverted"). Nothing leaves
  git history. Deleting `app/revert.py` only removes the button.

## A plan

The decision sits beside the plan's status, above the steps: Approve and run
for a draft (it runs the saved plan; Save and check stays under the steps),
Carry on and Stop the plan once it runs, and a link to a step waiting for
Dan's check.
