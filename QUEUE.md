# Content queue (Facebook Page + Instagram)

The 10-minute mirror workflow also publishes educational posts placed in
`queue/`. It is meant for Grok Bot "Echo Social" and Claude. Doc gave standing
permission (17 Dec 2026) to post educational FB/IG content without approval.
Nothing here ever posts to X.

## One item = one folder

```
queue/2026-12-18-support-zones/
    post.json
    1.jpg  2.jpg  3.jpg          (carousel: 2-10 JPG/PNG)
queue/2026-12-19-rsi-in-60s/
    post.json
    rsi.mp4                      (reel: one MP4)
```

Folder name: `YYYY-MM-DD-slug` (lower case letters, digits, hyphens).

`post.json`:

```json
{
  "type": "carousel",
  "files": ["1.jpg", "2.jpg", "3.jpg"],
  "caption": "What is a support zone? 3 ways to read one on a chart.\n\nSave this for your next chart session.",
  "publish_at": "2026-12-18 19:00",
  "platforms": ["facebook", "instagram"],
  "alt": ["Slide 1: what a support zone is", "Slide 2: ...", "Slide 3: ..."]
}
```

| Field | Rule |
|---|---|
| `type` | `carousel` or `reel` |
| `files` | names of files in the same folder. Carousel: 2-10 `.jpg/.jpeg/.png`. Reel: exactly one `.mp4` |
| `caption` | your text only, under 1800 characters. The bot adds the share/follow footer, the disclaimer and hashtags (5 in total at most, counting yours) |
| `publish_at` | India time, `"YYYY-MM-DD HH:MM"` (or an ISO time with offset) |
| `platforms` | optional; default both. `["facebook"]` or `["instagram"]` for one |
| `alt` | optional; one short description per carousel image (Instagram alt text) |
| `trial` | optional, reels only: `true` posts it on Instagram as a trial Reel (shown to non-followers first; Instagram shares it with followers if it does well). If Instagram refuses trial Reels for the account, it posts a normal Reel |

Media: images are padded (never cropped) to Instagram's 4:5-1.91:1 and saved as
JPEG; make them 1080x1350 for best results. Reels: 9:16 MP4 (H.264/AAC),
3-90 seconds when Facebook is included (Facebook Reels stop at 90 s), up to
15 minutes for Instagram only.

## What happens

- Each run (every 10 minutes, GitHub may be late) publishes the earliest due
  item, at most **1 per run** and **4 per day** (`queue_max_per_run`,
  `queue_max_per_day` in config.json).
- Items more than **48 hours** overdue are marked `expired`, not posted.
- Instagram allows 50 API posts a day; the queue leaves the last 10 for the X
  mirror and waits for the next run if the quota is low.
- Results are in `state.json` under `"queue"`: `status` (pending, posted,
  refused, invalid, expired, failed), `done` (link per platform), `errors`.
- **Never re-posted.** A platform that is done is never posted again. A failing
  platform is retried on the next runs; after 3 failed runs the item is
  `failed` (GitHub emails Doc). Meta refusing the token pauses the queue without
  using up attempts.
- `refused` or `invalid` items are checked again only after you edit the folder.
- `"queue_paused": true` in config.json stops the queue at once.

## Content guard (captions only)

A caption is **refused** (logged in state.json, not posted) if it contains:
buy/sell/hold calls (`BUY`, `SELL`, "buy above 2450", "sell on rise",
"buy call", "entry 120"), targets (`target`, `tgt`, `TP`), stop-loss
(`stop loss`, `SL`), results or P&L (win rate, accuracy, "% returns",
"profit booked", P&L, multibagger, guaranteed), Telegram, WhatsApp or payment
links (t.me, cosmofeed, razorpay, UPI, paytm ...), or more than 5 hashtags.

**The guard cannot see images or video.** Never put calls, targets, stop-loss,
results or links on the slides or in the Reel either. No aggregate results of
any kind (SEBI).

## Before you push

```
python queue_post.py --check
```

checks every item's format and caption on your computer (no secrets, posts
nothing). To preview on GitHub: Actions -> Mirror X posts -> Run workflow, tick
**dry_run** and **queue**.

## What grows the accounts (see GROWTH PLAN.md)

- Original, own-made teaching posts; no reposts of other accounts' material.
- Make each post worth **sending** to a friend and **saving**: end the caption
  with one clear ask ("Save this for your next chart session", "Send this to a
  friend who trades breakouts").
- Hook in the first line and first second of a Reel; Reels are the discovery
  format on both apps.
- 3-5 specific hashtags beat many generic ones (the bot already caps at 5).
