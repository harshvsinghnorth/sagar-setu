# Putting Sagar Setu online

One free server on Render serves both the page and the answers, at one address. No card, no database.
Everything it needs is in `Dockerfile` and `render.yaml`.

## First time

1. Upload the code: `git push origin main`.
2. Make a free account at [render.com](https://render.com) and connect it to GitHub.
3. In the dashboard choose **New > Blueprint** and press **Connect** next to `sagar-setu`.
4. Render reads `render.yaml` and asks for `GEMINI_API_KEY`. Paste the key from your `.env` file **there and
   nowhere else**.
5. Press **Deploy Blueprint**. Building takes some minutes. The address is then shown at the top, something like
   `https://sagar-setu.onrender.com`.

If Render asks for a card at any point, stop: it should not be needed for the free plan.

## Before showing it

| When | What |
|---|---|
| A week before | Check that the AI models still exist, refresh the saved data (`uv run python scripts/snapshot.py`), read the new fishing-ban orders (`geo/closed_season.py`), run the tests, deploy again |
| 5 minutes before | Open the address and ask one question. The server sleeps after 15 minutes without visitors |
| On the day | Have the version on the laptop ready as well |

The Gemini allowance starts again at midnight Pacific time: 13:30 in India in winter, 12:30 from mid-March to early
November. Do not use it up on tests that morning.

## New version

Push to GitHub, then **Manual Deploy > Deploy latest commit** in the dashboard. It is manual on purpose
(`autoDeployTrigger: "off"`), so that a push the evening before a presentation changes nothing online.

## What the free server can do

Measured 2026-12-30 in Docker with Render's limits (a tenth of a processor, 512 MB). Render's own processors may be
slower.

| | |
|---|---|
| Page opens after waking | 23 s, and Render's own start on top |
| Quick answers after waking | about 1 minute |
| Repeated question | under 1 s |
| New question, AI included | 3 to 6 s |
| Three visitors at the same moment | 10 s each |
| Memory | 125 of 512 MB |

## Limits for visitors

`marine/limits.py`, only when `OPEN_TO_ALL=1` (set in the `Dockerfile`, not on a laptop):

- 60 questions an hour from one address, and 400 a day in all, are written with the AI. After that the answer comes
  without it: **the same verdict and the same numbers, in simpler words.**
- More than 20 questions a minute from one address are refused.

## Known limits

- Open-Meteo allows 10 000 calls a day from one internet address, free and only for non-commercial use. Render's free
  servers most likely share their addresses, and on the first day (1 January 2027) the weather was refused from the start
  (HTTP 429). Then the visitor's own browser fetches the forecast and hands it over (`sources/relay.py`).
- If that fails as well, the saved copy answers. A forecast older than 24 hours never gives GO. **For a demo without
  internet, refresh the saved data on the same day.**
- Before sharing the address widely: ask INCOIS about reusing its data, and have a native speaker read the Tamil, Hindi
  and Malayalam sentences.

## Trying it on the laptop

```bash
docker build -t sagar-setu .
docker run --rm -p 10000:10000 --memory 512m --cpus 0.1 -e GEMINI_API_KEY sagar-setu
```
