# Local model assistant (`cadence assist`)

This is a small language model on your own hardware that helps with the judgement calls Cadence won't make on its own.
The important part is that it **only suggests**. Nothing in the ledger changes until you accept, and every answer is
checked against hard facts first.

## Run a model

Any OpenAI-compatible endpoint works. The one to use is **Qwen3.5 4B** (chosen 2026-11-03). On CPU only, at 4-bit, it
needs about 4-5 GB of RAM and answers a review question in a few seconds to a minute. If you have 16 GB or more free,
Gemma 4 E4B (`gemma4:e4b`) is the other option. If you have less memory, `phi4-mini` fits.

- **Ollama** (simplest): `docker run -d -v ollama:/root/.ollama -p 11434:11434 --name ollama ollama/ollama`, then
  `docker exec ollama ollama pull qwen3.5:4b`.
  `CADENCE_LLM_URL=http://<host>:11434/v1`, `CADENCE_LLM_MODEL=qwen3.5:4b`.
- **llama.cpp server**: `llama-server -m <model>.gguf --host 0.0.0.0 --port 8080`;
  `CADENCE_LLM_URL=http://<host>:8080/v1`, `CADENCE_LLM_MODEL` = any name.
- `CADENCE_LLM_KEY` only if your endpoint wants a Bearer key.
- **Thinking is off.** Cadence sends `reasoning_effort: "none"`, which Ollama reads as "don't think". The reason is that
  every question is a short pick from a list, and on CPU a thinking model can spend minutes reasoning first. If an endpoint
  refuses the field, it's asked again without it (once, then Cadence stops sending it). `CADENCE_LLM_THINK=1` lets the
  model think.

Try it before you rely on it: `cadence assist links --limit 3`, then `cadence assist list`.

If you haven't set it up, every `assist` command just says so and does nothing.

## Link review

`cadence link` never guesses between two recordings. Those files wait in `cadence link --review`. The assistant asks the
model about each one, giving it the file's tags, path and length, plus each candidate and the releases it's on.

```
cadence assist links [--artist NAME] [--limit N]   # ask the model (the only network call is to your model)
cadence assist list                                # pending suggestions, with confidence and a one-line reason
cadence assist accept ID                           # link the file to that recording (match=manual; ledger only)
cadence assist dismiss ID
```

An answer is thrown out (and logged as `assist.rejected`) in three cases. First, it names something that wasn't a
candidate. Second, the file's ISRC and the recording's disagree. Last off, their lengths differ by more than 3 s. "None of
the candidates" is kept as a suggestion you can dismiss. A link you accept is `match='manual'`, which `cadence link` never
changes.

## Aliases and variant releases

```
cadence assist aliases                     # tag-name artists not matched to Tidal -> probably another artist?
cadence assist variants [--artist NAME]    # unowned releases that are variant editions the rules missed
cadence assist list | accept ID | dismiss ID
cadence assist unhide RELEASE_ID           # undo an accepted variant
```

- **Alias:** the model sees the tag name and a shortlist of Tidal-matched artists that share a word with it, and it can
  only pick from that list. If you accept, it runs `cadence alias add` (files move to that artist, and manual links are
  kept).
- **Variant:** the model sees unowned release titles (25 per call) that the title rules call regular, and it can only name
  titles from that batch. If you accept, the release is hidden from "missing" (`hidden_reason = 'variant (assist)'`, which
  a catalogue sync leaves alone), and `assist unhide` brings it back. Releases you own are never offered.
- Each artist or release is only asked about once, and a dismissal is final.

## Free-form voice requests

Sometimes the strict request rules can't read what you said ("that piano one from Paquin's first record"). If a model is
set up, `cadence request` and `cadence serve` let it try. First it picks the artist from the artists in your ledger, then
the release from that artist's releases (or "newest", "the rest", "everything"). If it answers with a name that wasn't on
the list, that's a refusal. The notification starts "Understood as ... (local model's reading of '...')", so you can see
how it read you before you approve anything.

## Daily digest

```
cadence digest            # print what happened since the last digest (or the last 24 h)
cadence digest --send     # send it to ntfy and remember when (CADENCE_NTFY_URL / _TOPIC)
```

Run `cadence digest --send` every night (Unraid User Scripts or cron). The body is facts from the event log: tracks added
and where from, no lossless copy found, held, conflicts, failures, VPN stops, requests, and what's waiting for you. With
a model set up it also writes an opening line. That line is only used when every number in it is one of those facts.
