---
name: Discrimination Map
description: A calm, plain tool for reading and reporting incidents on a map
---

# Design system

Built for a phone, for people who may be upset or in a hurry. Plain words, few controls, documentary tone ("documentation, not accusation").

## Rules

- **No tracking by assets.** No Google Fonts or any font service. Fonts are served from our server, and so is the map background (`backend/basemap.py`).
- **One font:** Clear Sans (Apache 2.0). Arabic uses the device's font. Text is 16px; controls are at least 44px high.
- **Light and dark**, following the system until the visitor chooses (`localStorage dx.theme`).
- **Red is only for Report and Send.**
- No ticker, clock, effects, globe or splash screen.

## Kind of incident

Colour is always paired with a symbol (`web/src/lib/kinds.ts`, tokens `--kind-*` in `web/src/theme.css`).

| Kind | Dark | Light |
|---|---|---|
| Attack on a person | #BA6A55 | #913A00 |
| Threat or insult | #CC2D94 | #CD258B |
| Damage or arson | #A99D00 | #9C9541 |
| Symbol or hate speech | #8062F7 | #9D5DEF |
| March or gathering | #2EA9D0 | #399EC8 |

## Certainty

Shown by the fill: filled = checked by a person, outline = one person's account, dashed = not checked yet. Several entries close together are a ring split by kind, with a count.

## Pages

The app (`web/`) holds Map, List, Learn, Help out and the report form. The plain pages (guide, privacy, terms, awareness, admin) take the same look from `frontend/site.css` and `frontend/theme.js`.
