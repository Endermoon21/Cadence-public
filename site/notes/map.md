---
title: The pond map
description: An interactive map of the Cadence code, built from the repository
tags: [overview]
---

Two views of the same code, both read from the repository when this site is built (nothing here is hand-drawn data):

- **Journey**: follow an album from search to the card, and see which modules do each step.
- **Modules**: every module as a dot, sized by lines of code, joined by the imports between them. Filter by package, click a dot for what it does and a link to its source and note.

<iframe src="static/visualizer/index.html" title="Cadence pond map" class="pond-map" loading="lazy"></iframe>

[Open the map full screen](static/visualizer/index.html). The note pages have the same graph in the side panel ([[modules/index|all modules]]).
