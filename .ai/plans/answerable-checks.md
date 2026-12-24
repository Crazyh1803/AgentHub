# Checks Dan can answer

Asked by Dan 2026-12-23, after the GagaBall hero plans: checks showed him
code, or nothing, or a pile of unlike pictures with no hint what to judge.
Of 40 checks since run 839, 13 had no picture or video at all, and three were
approved though no art had been made. No new concept: still a flag on a step.

## AC1 (this change)
- **No code checks.** A code step that made nothing to look at goes on; the
  plan's independent AI review covers it. Text he can read (a script, a
  proposal) still stops.
- **No empty checks.** A step meant to make a picture (`shows: picture`; the
  hub sets it on picture tools) that made none, and names none that exists,
  fails. A 3D file with no preview goes on, with a note.
- **One question.** The planner writes `look_for`; the hub has a default. It
  shows above the pictures, on the page and on the phone.
- **Main picture first.** A comparison or overview picture is shown large;
  the rest are folded under "Working files". An agent whose step stops for
  his check is asked to make that one overview picture.

## AC2 locked look (2026-12-23)
- **Dan locks it.** "Lock as approved look" under any picture, at a check or in
  the Assets tab, with a short name (Hero). Locking isn't an answer to the check.
- **A copy.** It is kept in `assets/look/`; a run that changes it has it put back.
- **Every agent gets it.** Each brief names the looks and says to work from the
  picture. The planner says which look a step must match, or none; Dan can
  change that on the plan. A ComfyUI step that must match starts from the picture.
- **Always beside the result.** The check shows it first and asks if the new
  picture matches; the phone sends it after the new ones.
- Art that must match a look stops for Dan before other steps build on it.
- Not promised: that the art matches. An AI can still drift; he sees it sooner.

## AC3 better replies (2026-12-23)
GagaBall runs 1119 to 1154: every reply about the hero went to Haiku, the model
that had written the plan's summary.
- **Never the summary's model.** A reply to a plan goes to the quality setting's
  model; other replies keep their run's model.
- **About looks: the best model.** A tick in the reply bar, set by itself when
  the conversation made or changed art; the bar names the model either way.
  The phone says so before Start. Change it at a picture check does the same.
- **Before and after.** The agent makes one side-by-side picture. The hub also
  shows each changed picture as it was, from its own snapshot, so a before never
  depends on the agent, and says so when no picture changed.

## PS1-PS3 picture steps (2026-12-24)
GagaBall plan 1155: asked for a side view, ComfyUI painted three fronts, starting
from step 1's comparison sheet, and the check took only name=value lines.
- **PS1 plain words.** He types what to change; Qwen makes the settings, free.
- **PS2 no sheets.** A comparison sheet is only to look at: never picked, never
  a starting picture.
- **PS3 no turning.** A repaint asked for another view is stopped before it
  runs, and says to get that view drawn and locked first.
- Not promised: a tool that can turn a character. None is installed.
