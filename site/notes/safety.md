---
title: Safety rules
description: What Cadence will never do, and where the code enforces it
tags: [overview]
---

The code is built around five rules. Each one names the module where it is enforced.

1. **Never delete or overwrite a user file.** Placement is no-clobber ({{mod:fetch.run}}, {{mod:fetch.getalbum}}). The only deletions are explicit ones from the trash ({{mod:ledger.trash}}), which first *moves* files and keeps a snapshot of the ledger row so a restore puts it back as it was.
2. **A dry run is the default** for every stage that changes anything. `--execute` is opt-in, per command ({{mod:cli}}).
3. **No download without an explicit `--execute` or an approval.** Requests are parsed ({{mod:inbox.parse}}), planned as a dry run, stored as pending, and only run once you approve with a single-use token ({{mod:inbox.store}}, {{mod:inbox.flow}}).
4. **Secrets never live in the repository and are never printed.** Configuration is flags and environment variables only; the ntfy token is sent as a header and never logged ({{mod:inbox.ntfy}}).
5. **Soulseek traffic only leaves through the VPN container.** If the VPN is down the stage stops ({{mod:fetch.fallback}}).

Two more that follow from them:

- **Lossless only.** A file that is not truly lossless is held in staging, not placed ({{mod:fetch.spectral}} looks for lossy audio re-encoded as FLAC; {{mod:audit.flac_sig}} checks FLAC signatures without writing anything).
- **Ambiguity goes to a person.** Artist matching never links on a bare exact name: a Tidal artist must also have an album the ledger holds ({{mod:catalog.artistids}}, {{mod:catalog.artistmerge}}).
