# Home

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(RV22, Dan 2026-12-21: direction A of the RV20 mockups, `.ai/mockups/rv20.html`)

Home reads from the top: what needs Dan, what is running, then the Workbench
and Live board (see [Workbench board](workbench-board.md)), then Discover, the
add-project forms and the latest runs. Park an idea stays in the header.

**Needs you** (`app/inbox.py`, `web/templates/_inbox.html`), most urgent
first, newest first within a kind, the first 8 listed and the rest counted:

1. Questions: a finished run that asked (`tasks.status` questions) with no
   answer yet. Its action opens the run to answer.
2. Checks: a plan stopped at a step for Dan's OK (`plans.CHECKING`).
3. Plans: a draft waiting for approval, or one that needs attention. Its
   action opens the plan page; nothing is approved from Home.
4. Results: an agent's run that did its work in the last 3 days
   (`inbox.RESULT_DAYS`) with no Accept or Reject and no follow-up. **Accept**
   on Home (`POST /home/accept/<run>`) records it as the run page's Accept
   does; Look opens the run.
5. Cut off: a run the hub's stop cut off in the last 7 days, not yet sent
   again (RV17); Look opens it, where Run again is.

Plans are read only from Workbench, Live and standing projects, so Home stays
quick however many projects are parked.

**Running now** lists the runs going, each with **Stop**
(`POST /home/stop/<run>`, as the run page's Stop). The section reloads itself
every 20 seconds (`GET /home/inbox`); Accept and Stop return it as it is then.
Both check the run's project uid against the page's, and say so when the
item changed since Home was opened.

**Compact gauges.** Home asks for `/usage?compact=1`: one line per agent with
its tightest limit's bar, % left and reset time, and Refresh. Every other page
keeps the full strip drawn by `web/gauges/`.
