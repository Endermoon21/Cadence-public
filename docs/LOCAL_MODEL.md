# Local model assistant (`cadence assist`)

A small language model running on your own hardware helps with the judgement calls Cadence refuses to make on its
own. It **only suggests**: nothing in the ledger changes until you accept a suggestion, and every answer is checked
against hard facts first.

## Run a model

Any OpenAI-compatible endpoint works. CPU-only, a 3-4B model at 4-bit needs about 3 GB of RAM and answers a review
question in a few seconds to a minute.

- **Ollama** (simplest): `docker run -d -v ollama:/root/.ollama -p 11434:11434 --name ollama ollama/ollama`, then
  `docker exec ollama ollama pull qwen3:4b` (or `gemma3:4b`, `phi4-mini`).
  `CADENCE_LLM_URL=http://<host>:11434/v1`, `CADENCE_LLM_MODEL=qwen3:4b`.
- **llama.cpp server**: `llama-server -m <model>.gguf --host 0.0.0.0 --port 8080`;
  `CADENCE_LLM_URL=http://<host>:8080/v1`, `CADENCE_LLM_MODEL` = any name.
- `CADENCE_LLM_KEY` only if your endpoint wants a Bearer key.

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
