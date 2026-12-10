# Local model assistant (`cadence assist`)

A small language model running on your own hardware helps with the judgement calls Cadence refuses to make on its
own. It **only suggests**: nothing in the ledger changes until you accept a suggestion, and every answer is checked
against hard facts first.

## Run a model

Any OpenAI-compatible endpoint works. The recommended model is **Qwen3.5 4B** (chosen 2026-11-03): CPU-only at 4-bit
it needs about 4-5 GB of RAM and answers a review question in a few seconds to a minute. With 16 GB or more free,
Gemma 4 E4B (`gemma4:e4b`) is the alternative; `phi4-mini` fits machines with less memory.

- **Ollama** (simplest): `docker run -d -v ollama:/root/.ollama -p 11434:11434 --name ollama ollama/ollama`, then
  `docker exec ollama ollama pull qwen3.5:4b`.
  `CADENCE_LLM_URL=http://<host>:11434/v1`, `CADENCE_LLM_MODEL=qwen3.5:4b`.
- **llama.cpp server**: `llama-server -m <model>.gguf --host 0.0.0.0 --port 8080`;
  `CADENCE_LLM_URL=http://<host>:8080/v1`, `CADENCE_LLM_MODEL` = any name.
- `CADENCE_LLM_KEY` only if your endpoint wants a Bearer key.
- **Thinking is off.** Cadence sends `reasoning_effort: "none"`, which Ollama turns into "don't think": every question is a
  short pick-from-a-list, and on CPU a thinking model can spend minutes reasoning first. An endpoint that refuses the
  field is asked again without it (once; Cadence then stops sending it). `CADENCE_LLM_THINK=1` lets the model think.

Try it before relying on it: `cadence assist links --limit 3`, then `cadence assist list`.

Unset, every `assist` command says so and does nothing.

## Link review

`cadence link` never guesses between two recordings; such files wait in `cadence link --review`. The assistant asks the
model about each one, giving it the file's tags, path and length and each candidate with the releases it is on.

```
cadence assist links [--artist NAME] [--limit N]   # ask the model (the only network call is to your model)
cadence assist list                                # pending suggestions, with confidence and a one-line reason
cadence assist accept ID                           # link the file to that recording (match=manual; ledger only)
cadence assist dismiss ID
```

An answer is dropped (and logged as `assist.rejected`) when it names something that was not a candidate, when the
file's ISRC and the recording's disagree, or when their lengths differ by more than 3 s. "None of the candidates" is
kept as a suggestion you can dismiss. An accepted link is `match='manual'`, which `cadence link` never changes.

## Aliases and variant releases

```
cadence assist aliases                     # tag-name artists not matched to Tidal -> probably another artist?
cadence assist variants [--artist NAME]    # unowned releases that are variant editions the rules missed
cadence assist list | accept ID | dismiss ID
cadence assist unhide RELEASE_ID           # undo an accepted variant
```

- **Alias:** the model sees the tag name and a shortlist of Tidal-matched artists that share a word with it, and may
  only pick from that list. Accepting runs `cadence alias add` (files move to that artist; manual links are kept).
- **Variant:** the model sees unowned release titles (25 per call) that the title rules call regular, and may only
  name titles from that batch. Accepting hides the release from "missing" (`hidden_reason = 'variant (assist)'`, which
  a catalogue sync leaves alone); `assist unhide` brings it back. Owned releases are never offered.
- Each artist / release is asked about once; a dismissal is final.

## Free-form voice requests

When the strict request rules cannot read a request ("that piano one from Paquin's first record") and a model is
configured, `cadence request` and `cadence serve` let the model try: first it picks the artist from your ledger's
artists, then the release from that artist's releases (or "newest", "the rest", "everything"). A name not on the list
it was shown is a refusal. The notification starts "Understood as ... (local model's reading of '...')", so you see
the interpretation before you approve anything.

## Daily digest

```
cadence digest            # print what happened since the last digest (or the last 24 h)
cadence digest --send     # send it to ntfy and remember when (CADENCE_NTFY_URL / _TOPIC)
```

Run `cadence digest --send` nightly (Unraid User Scripts or cron). The body is facts from the event log: tracks added
and from where, no lossless copy found, held, conflicts, failures, VPN stops, requests, and what is waiting for you.
With a model configured it also writes an opening line, which is used only when every number in it is one of those
facts.
