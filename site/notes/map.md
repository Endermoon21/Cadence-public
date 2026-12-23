---
title: The map
description: An interactive map of the Cadence code, built from the repository
tags: [overview]
---

There are two ways to look at the code here. Both get read from the repository every time the site builds, so nothing is drawn by hand.

- **Journey:** turn the record from search to the card and see which modules do each step.
- **Modules:** a mosaic with one block per module. Bigger block, more code. The colour is its package. Click one and you'll see what it uses (teal) and what uses it (gold), plus links to its page and source.

<iframe src="static/visualizer/index.html" title="Cadence map" class="map-frame" loading="lazy"></iframe>

It's easier to see [full screen](static/visualizer/index.html). The module pages also have the same graph in the side panel ([[modules/index|all modules]]).
