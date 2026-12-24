# Voice requests: Home Assistant -> Cadence -> ntfy -> approve

You say "Hey, get the new Will Paquin album" and you get a notification on your phone:

> **Fetch Wonderful Life?**
> Wonderful Life by Will Paquin: 11 track(s) to fetch from 1 release(s): Wonderful Life (11). Dry run: nothing is
> downloaded until you approve.
> [Approve] [Reject]

Nothing is fetched until you tap **Approve**. When you do, it fetches exactly the tracks in that notification, with the
usual lossless rules, fallbacks and fake-FLAC check. Then a second notification tells you how it went.

## What Cadence understands

The artist has to be in the ledger and matched to Tidal (or named by an alias). For example:

| Say | Plans |
|---|---|
| get the new Will Paquin album / Will Paquin's latest album | the newest dated album (or EP) in the ledger |
| get the latest single / EP by Will Paquin | the newest single / EP |
| get Hyperventilating by Will Paquin / Will Paquin's Hyperventilating | that release (its latest edition) |
| get the rest of Neil Young | missing tracks of releases you already own some of (scope partial) |
| download everything by Neil Young | every unowned track (scope all) |

"New" means newest **in the ledger**. So if an album came out after your last sync, run
`cadence sync-catalog --artist "Will Paquin"` first (or let a scheduled sync do it). If Cadence can't pin something down,
you get "Cadence didn't catch that" and the reason. It never guesses.

## 1. Run the endpoint

These are the settings it reads. Secrets go in env files, never in the repo.

| Variable | Meaning |
|---|---|
| `CADENCE_API_KEY` | 24+ random characters; Home Assistant sends it as `Authorization: Bearer ...` |
| `CADENCE_NTFY_URL`, `CADENCE_NTFY_TOPIC` | your ntfy server and topic (both or neither) |
| `CADENCE_NTFY_TOKEN` | optional ntfy access token |
| `CADENCE_PUBLIC_URL` | how your **phone** reaches `cadence serve` (e.g. the Tailscale HTTPS name); the buttons POST there |
| `CADENCE_LIBRARY`, `CADENCE_STAGING`, `CADENCE_FALLBACKS`, Tidal/slskd/gluetun variables | as for `cadence fetch` |

```
cadence serve --bind <LAN or Tailscale address> --port 8765
```

Use a private ntfy topic, or your own ntfy server with an access token. The reason is that the Approve button carries a
token. It only works once, only for that request, and only for 24 hours. Cadence stores just its hash.

No ntfy? Approve from the command line. `cadence requests` lists the requests and `cadence requests --approve ID` fetches.

## 2. Home Assistant

`configuration.yaml`:

```yaml
rest_command:
  cadence_request:
    url: "http://<cadence-host>:8765/api/requests"
    method: POST
    headers:
      Authorization: !secret cadence_bearer        # secrets.yaml: cadence_bearer: "Bearer <CADENCE_API_KEY>"
    content_type: "application/json"
    payload: '{"text": {{ text | tojson }}, "source": "home-assistant"}'

intent_script:
  CadenceRequest:
    action:
      - action: rest_command.cadence_request
        data:
          text: "{{ request }}"
    speech:
      text: "Okay. I'll plan that and send you a notification to approve."
```

`custom_sentences/en/cadence.yaml`:

```yaml
language: "en"
intents:
  CadenceRequest:
    data:
      - sentences:
          - "(get|download|grab|fetch) {request}"
          - "cadence (get|download|grab|fetch) {request}"
lists:
  request:
    wildcard: true
```

If "get ..." clashes with another sentence you have, just keep the "cadence ..." one.

## 3. Try it without voice

```
curl -s -X POST http://<cadence-host>:8765/api/requests \
  -H "Authorization: Bearer $CADENCE_API_KEY" -H "Content-Type: application/json" \
  -d '{"text": "get the new Will Paquin album"}'
```

Or run `cadence request "get the new Will Paquin album"`. Add `--no-notify` if you only want to see the plan.
