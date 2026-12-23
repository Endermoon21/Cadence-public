---
title: Safety rules
description: What Cadence will never do, and where the code enforces it
tags: [overview]
---

This is a tool that downloads and moves your music. The scary thing would be it doing that when you didn't mean it to, so the code is built around five rules. Each one names the module where you can check it.

1. **It never deletes or overwrites your files.** Placing a file never replaces another one ({{mod:fetch.run}}, {{mod:fetch.getalbum}}). The only deletes are ones you ask for from the trash ({{mod:ledger.trash}}). The trash *moves* files first and remembers the ledger row, so a restore puts things back how they were.
2. **Dry run is the default** for anything that changes something. You have to add `--execute` yourself, command by command ({{mod:cli}}).
3. **Nothing downloads without `--execute` or your approval.** A request gets read ({{mod:inbox.parse}}), planned as a dry run and saved as pending. It only runs when you approve it with a one-time token ({{mod:inbox.store}}, {{mod:inbox.flow}}).
4. **Secrets stay out of the repository and never get printed.** Settings are flags and environment variables, and the ntfy token is sent as a header and never logged ({{mod:inbox.ntfy}}).
5. **Soulseek only goes through the VPN container.** If the VPN is down, it just stops ({{mod:fetch.fallback}}).

Two more come out of those:

- **Lossless only.** If a file isn't really lossless, it sits in staging and doesn't get placed. {{mod:fetch.spectral}} catches lossy audio re-saved as FLAC, and {{mod:audit.flac_sig}} checks FLAC signatures without changing anything.
- **When in doubt, ask a person.** A matching name isn't enough to link an artist. The Tidal artist also has to have an album you already own ({{mod:catalog.artistids}}, {{mod:catalog.artistmerge}}).
