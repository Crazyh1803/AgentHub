# Picture makers (PM1-PM3)

Dan, 2026-12-24, after the hub drew his GagaBall hero running (run 1162): "the hub has
access to gemini and codex, both of which can generate pictures on top of comfyui", and
"if it didn't work the first time, I am surely not going to be the one to come up with a
better prompt."

## Measured first (GagaBall hero, 8 GB RTX 3070 laptop)
- FLUX.2 klein 4B (fp8, Apache 2.0, 4.4 GB new) in ComfyUI: about 15 s a picture, 7.6 GB peak.
  Good at hair and shirt colour, a heavier build, a girl, and the hero from the side and from
  behind. Running poses: the same leg in front in all 5 tries, and most lost the pixel look.
- Gemini (agy) and Codex, headless as the hub runs them: both drew the first running pose from
  the reference and kept him himself. Gemini's stride was better.

## Steps
- **PM1 the edit model.** `config/workflows/flux2-klein-edit.json`, the default for a ComfyUI
  step with `image=`. A cut-out picture goes on plain magenta first.
- **PM2 agents that draw.** A plan's step may say `draws`; only `picture_agents` get it, with the
  brief that worked. ComfyUI's step given to an agent becomes one.
- **PM3 a better try, no prompt from Dan.** An agent looks at the picture he doesn't like and
  writes the next settings. In a plan's check and on a picture's own page; **Try again for me**
  needs no words. Qwen, which can't see, is the last resort.

Found in the throwaway hub: Gemini's picture allowance ran out (4 hours) while the agent itself
still worked and ended well, so the step now goes on to Codex by itself.

Not in it: single tasks choosing a drawing agent by themselves (he picks Gemini), and cutting out
the magenta without an agent.
