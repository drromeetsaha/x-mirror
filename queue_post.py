"""Publish queued educational posts to the Facebook Page and Instagram.

A queue item is a folder queue/<YYYY-MM-DD-slug>/ holding post.json and its
media (see QUEUE.md). mirror.py calls run() on every 10-minute run; each due
item is published once, its links and errors are kept in state.json under
"queue", and nothing is ever posted twice. "queue_paused": true in
config.json stops it.

Check the queue on your own computer (no secrets, no network, posts nothing):
    python queue_post.py --check
Preview on GitHub (posts nothing): run the workflow with dry_run + queue.
"""

import hashlib
import json
import os
import re
import sys
import traceback
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from PIL import Image

import mirror as m

QUEUE_DIR = os.path.join(m.HERE, "queue")
# Echo's own repo (drromeetsaha/social-queue), checked out by the workflow.
ECHO_DIR = os.path.join(m.HERE, "echo-queue", "queue")
SLUG_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-[a-z0-9][a-z0-9-]*$")
IMAGE_EXT = (".jpg", ".jpeg", ".png")
PLATFORM_NAMES = ("facebook", "instagram")
MAX_ATTEMPTS = 3          # tries per item before it is marked failed
IG_RESERVE = 10           # Instagram API posts per day kept for the X mirror
CAPTION_MAX = 1800        # leaves room in Instagram's 2200 for footer and tags
REEL_MIN, FB_REEL_MAX, IG_REEL_MAX = 3, 90, 900  # seconds
HASHTAG_LIMIT = 5         # Instagram's cap per post (Dec 2025)

# What a queue caption must never carry (SEBI-safe education only). Each is
# (reason, pattern, case-sensitive?). Images are NOT checked: whoever makes
# them must keep calls, targets and results off the pictures too.
GUARD = [
    ("buy/sell/hold call", r"\b(BUY|SELL)\b", True),
    ("buy/sell/hold call", r"\b(strong buy|strong sell|buy now|sell now|must buy|"
     r"buy the dip|buy on dips?|sell on rise)\b", False),
    ("buy/sell/hold call", r"\b(buy|sell|hold|accumulate)\b"
     r"[^.\n]{0,30}?(\d|\bcmp\b)", False),
    ("buy/sell/hold call", r"\b(buy|sell|hold)\s+(call|signal|recommendation|"
     r"rating|tip)s?\b", False),
    ("buy/sell/hold call", r"\b(entry|enter)\b[^.\n]{0,20}?\d", False),
    ("target", r"\b(targets?|tgt|tp\d?)\b", False),
    ("stop-loss", r"\bstop[\s-]?loss(es)?\b", False),
    ("stop-loss", r"\bSL\b", True),
    ("results / P&L claim", r"(\bp\s?&\s?l\b|\bp/l\b|\bpnl\b|\bwin[\s-]?rate\b|"
     r"\bstrike rate\b|\bhit rate\b|\baccuracy\b|\bprofits? (booked|made|of)\b|"
     r"\bbooked profits?\b|\bmultibagger\b|\bguaranteed\b|\bjackpot\b)", False),
    ("results / P&L claim", r"\breturns?\b[^.\n]{0,25}?\d+(\.\d+)?\s?(%|x\b|times\b)|"
     r"\d+(\.\d+)?\s?%\s?"
     r"(returns?|profits?|gains?|accuracy)\b|\b\d+x\s+returns?\b", False),
    ("Telegram or payment link", r"(t\.me/|telegram|whatsapp|wa\.me/|cosmofeed|"
     r"razorpay|rzp\.io|instamojo|paytm|phonepe|gpay|google pay|\bupi\b|"
     r"payu|stripe\.com|paypal|\bpaid (group|channel|course)\b|"
     r"\bpremium (group|channel)\b)", False),
]


# ---------------------------------------------------------------- reading

def now_ist(cfg):
    return m.now_utc().astimezone(ZoneInfo(cfg.get("timezone", "Asia/Kolkata")))


def parse_time(text, cfg):
    """"2026-12-18 19:00" is India time; an ISO time with an offset is used
    as given."""
    when = datetime.fromisoformat(str(text).strip())
    if when.tzinfo is None:
        when = when.replace(tzinfo=ZoneInfo(cfg.get("timezone", "Asia/Kolkata")))
    return when


def spec_hash(folder):
    """Changes when post.json or any media file in the folder changes."""
    h = hashlib.md5()
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            h.update(name.encode())
            h.update(str(os.path.getsize(path)).encode())
            if name == "post.json":
                h.update(m.read_bytes(path))
    return h.hexdigest()[:12]


def has_symlink(folder):
    """Links could point outside the folder, so such items are ignored."""
    return os.path.islink(folder) or any(
        os.path.islink(os.path.join(folder, n)) for n in os.listdir(folder))


def load_items(queue_dir=None):
    if queue_dir is None:
        return load_items(QUEUE_DIR) + load_items(ECHO_DIR)
    if not os.path.isdir(queue_dir) or os.path.islink(queue_dir):
        return []
    items = []
    for slug in sorted(os.listdir(queue_dir)):
        folder = os.path.join(queue_dir, slug)
        path = os.path.join(folder, "post.json")
        if not os.path.isfile(path) or has_symlink(folder):
            continue
        item = {"slug": slug, "dir": folder, "hash": spec_hash(folder)}
        try:
            item["spec"] = m.load_json(path, {})
        except ValueError as e:
            item["spec"], item["load_error"] = {}, "post.json is not valid JSON: {}".format(e)
        if not isinstance(item["spec"], dict):
            item["spec"], item["load_error"] = {}, "post.json must be a JSON object"
        items.append(item)
    return items


def video_seconds(path):
    import imageio_ffmpeg
    return imageio_ffmpeg.count_frames_and_secs(path)[1]


def check_guard(caption, cfg):
    """Reasons a caption may not be published (empty list = fine)."""
    reasons, seen = [], set()
    for reason, pattern, case in GUARD:
        hit = re.search(pattern, caption, 0 if case else re.I)
        if hit and reason not in seen:
            seen.add(reason)
            reasons.append("{} ({!r})".format(reason, hit.group(0).strip()))
    for link in cfg.get("skip_link_match", []):
        if link in caption:
            reasons.append("Telegram or payment link ({!r})".format(link))
    if len(m.HASHTAG_RE.findall(caption)) > HASHTAG_LIMIT:
        reasons.append("more than {} hashtags".format(HASHTAG_LIMIT))
    return reasons


def validate(item, cfg):
    """Problems with an item's format (empty list = fine)."""
    if item.get("load_error"):
        return [item["load_error"]]
    spec, problems = item["spec"], []
    if not SLUG_RE.match(item["slug"]):
        problems.append("folder name must be YYYY-MM-DD-slug (lower case, digits, -)")
    kind = spec.get("type")
    if kind not in ("carousel", "reel"):
        problems.append("type must be carousel or reel")
    files = spec.get("files")
    if not isinstance(files, list) or not files:
        problems.append("files must be a list of file names in the folder")
        files = []
    for name in files:
        if not isinstance(name, str) or os.path.basename(name) != name \
                or not os.path.isfile(os.path.join(item["dir"], name)):
            problems.append("file not found in the folder: {!r}".format(name))
    caption = spec.get("caption")
    if not isinstance(caption, str) or not caption.strip():
        problems.append("caption is missing")
    elif len(caption) > CAPTION_MAX:
        problems.append("caption is {} characters; keep it under {}".format(
            len(caption), CAPTION_MAX))
    try:
        parse_time(spec.get("publish_at"), cfg)
    except (TypeError, ValueError):
        problems.append("publish_at must be like \"2026-12-18 19:00\" (India time)")
    platforms = spec.get("platforms", list(PLATFORM_NAMES))
    if not isinstance(platforms, list) or not platforms \
            or any(p not in PLATFORM_NAMES for p in platforms):
        problems.append("platforms must be a list from facebook, instagram")
        platforms = []
    alts = spec.get("alt")
    if alts is not None and (not isinstance(alts, list) or len(alts) != len(files)):
        problems.append("alt, if given, needs one text per file")
    if problems:
        return problems
    lower = [f.lower() for f in files]
    if kind == "carousel":
        if not 2 <= len(files) <= 10:
            problems.append("a carousel needs 2 to 10 images")
        if not all(f.endswith(IMAGE_EXT) for f in lower):
            problems.append("carousel files must be .jpg, .jpeg or .png")
        else:
            for name in files:
                try:
                    with Image.open(os.path.join(item["dir"], name)) as img:
                        img.verify()
                except Exception:  # noqa: BLE001 - any unreadable image
                    problems.append("not a readable image: {}".format(name))
    else:
        if len(files) != 1 or not lower[0].endswith(".mp4"):
            problems.append("a reel needs exactly one .mp4 file")
        else:
            try:
                secs = video_seconds(os.path.join(item["dir"], files[0]))
                longest = FB_REEL_MAX if "facebook" in platforms else IG_REEL_MAX
                if not REEL_MIN <= secs <= longest:
                    problems.append("reel is {:.0f}s; it must be {}-{}s{}".format(
                        secs, REEL_MIN, longest,
                        " (Facebook Reels stop at 90s)" if longest == FB_REEL_MAX else ""))
            except Exception as e:  # noqa: BLE001
                problems.append("could not read the video: {}".format(e))
    if spec.get("trial") and kind != "reel":
        problems.append("trial only works for reels")
    return problems


# ---------------------------------------------------------------- publishing

def image_jpegs(item, cfg):
    """Each image as a JPEG that fits Instagram (4:5 to 1.91:1, max 1440 wide)."""
    pad = m.THEMES.get(cfg.get("card_theme", "dark"), m.THEMES["dark"])["bg"]
    out = []
    for name in item["spec"]["files"]:
        with Image.open(os.path.join(item["dir"], name)) as img:
            out.append(m.fit_for_instagram(img, pad))
    return out


def captions(item, state, cfg):
    text = item["spec"]["caption"].strip()
    post = {"text": text, "media": []}
    fb = m.fb_message(post, cfg)
    ig = m.ig_caption(post, dict(state, user=state.get("user") or {"username": ""}), cfg)
    return fb, ig


def fb_link(object_id):
    return "https://www.facebook.com/{}".format(object_id)


def post_facebook(item, state, cfg):
    spec, (message, _) = item["spec"], captions(item, state, cfg)
    if spec["type"] == "reel":
        video = os.path.join(item["dir"], spec["files"][0])
        start = m.graph("POST", "{}/video_reels".format(m.page()),
                        data={"upload_phase": "start"})
        m.rupload("video-upload", start["video_id"], video)
        m.graph("POST", "{}/video_reels".format(m.page()), data={
            "upload_phase": "finish", "video_id": start["video_id"],
            "video_state": "PUBLISHED", "description": message})
        return "https://www.facebook.com/reel/{}".format(start["video_id"])
    ids = [m.fb_photo(j) for j in image_jpegs(item, cfg)]
    data = {"message": message}
    for i, pid in enumerate(ids):
        data["attached_media[{}]".format(i)] = json.dumps({"media_fbid": pid})
    return fb_link(m.graph("POST", "{}/feed".format(m.page()), data=data)["id"])


def ig_reel(item, caption, cfg):
    spec = item["spec"]
    video = os.path.join(item["dir"], spec["files"][0])
    data = {"media_type": "REELS", "upload_type": "resumable",
            "caption": caption, "share_to_feed": "true"}
    strategy = cfg.get("queue_trial_reels") or "SS_PERFORMANCE"
    if spec.get("trial") or cfg.get("queue_trial_reels"):
        try:  # shown to non-followers first; not every account may use it
            container = m.graph("POST", "{}/media".format(m.ig()), data=dict(
                data, trial_params=json.dumps({"graduation_strategy": strategy})))
        except RuntimeError as e:
            if m.is_meta_blocked(e) or "trial" not in str(e).lower():
                raise
            print("  instagram: trial reel refused ({}); posting a normal reel".format(e))
            container = m.graph("POST", "{}/media".format(m.ig()), data=data)
    else:
        container = m.graph("POST", "{}/media".format(m.ig()), data=data)
    m.rupload("ig-api-upload", container["id"], video)
    return container


def post_instagram(item, state, cfg):
    spec, (_, caption) = item["spec"], captions(item, state, cfg)
    if spec["type"] == "reel":
        container = ig_reel(item, caption, cfg)
    else:
        urls = [m.host_image(j) for j in image_jpegs(item, cfg)]
        alts = spec.get("alt") or [m.alt_text(spec["caption"])] * len(urls)
        container = m.ig_images_container(urls, caption, [m.alt_text(a) for a in alts])
    m.wait_until_ready(container["id"])
    media_id = (m.publish_container(container["id"]) or {}).get("id", container["id"])
    try:
        return m.graph("GET", media_id, params={"fields": "permalink"}).get(
            "permalink") or "instagram media {}".format(media_id)
    except RuntimeError:
        return "instagram media {}".format(media_id)


PUBLISHERS = {"facebook": post_facebook, "instagram": post_instagram}


# ---------------------------------------------------------------- the run

def record(state, slug):
    q = state.setdefault("queue", {})
    return q.setdefault(slug, {"status": "pending", "done": {}, "attempts": 0,
                               "errors": []})


def note(rec, status, message=None):
    rec["status"] = status
    rec["updated"] = m.now_utc().isoformat(timespec="seconds")
    if message:
        rec["errors"] = (rec.get("errors", []) + [message])[-5:]


def posted_today(state, cfg):
    today = now_ist(cfg).date().isoformat()
    return sum(1 for r in (state.get("queue") or {}).values()
               if r.get("status") == "posted" and (r.get("posted_ist") or "")[:10] == today)


def run(state, cfg, queue_dir=None):
    """Publish due queue items. Returns the number of failures worth an
    email (an item that has used up its attempts)."""
    if cfg.get("queue_paused"):
        print("Queue paused (queue_paused in config.json).")
        return 0
    items = load_items(queue_dir)
    if not items:
        return 0

    def due_order(item):  # earliest publish_at first; unreadable ones last
        try:
            return (0, parse_time(item["spec"].get("publish_at"), cfg), item["slug"])
        except (TypeError, ValueError, AttributeError):
            return (1, m.now_utc(), item["slug"])
    items.sort(key=due_order)
    now = now_ist(cfg)
    late = timedelta(hours=cfg.get("queue_max_late_hours", 48))
    per_run = cfg.get("queue_max_per_run", 1)
    per_day = cfg.get("queue_max_per_day", 4)
    published = failures = 0
    for item in items:
        slug, rec = item["slug"], record(state, item["slug"])
        if rec["status"] in ("posted", "failed", "expired"):
            continue
        if rec["status"] in ("refused", "invalid") and rec.get("hash") == item["hash"]:
            continue  # unchanged since it was turned down; edit it to try again
        problems = validate(item, cfg)
        if problems:
            note(rec, "invalid", "; ".join(problems))
            rec["hash"] = item["hash"]
            print("Queue {}: INVALID: {}".format(slug, "; ".join(problems)))
            m.save_state(state)
            continue
        spec = item["spec"]
        reasons = check_guard(spec["caption"], cfg)
        if reasons:
            note(rec, "refused", "content guard: " + "; ".join(reasons))
            rec["hash"] = item["hash"]
            print("Queue {}: REFUSED by the content guard: {}".format(slug, "; ".join(reasons)))
            m.save_state(state)
            continue
        if rec["status"] in ("refused", "invalid"):
            note(rec, "pending")  # fixed since: it may go out now
        when = parse_time(spec["publish_at"], cfg)
        if when > now:
            continue
        if now - when > late and not rec["done"]:
            note(rec, "expired", "more than {} hours late; not posted".format(
                int(late.total_seconds() // 3600)))
            print("Queue {}: expired (was due {})".format(slug, spec["publish_at"]))
            m.save_state(state)
            continue
        if published >= per_run or posted_today(state, cfg) >= per_day:
            print("Queue {}: due, waiting (limit per run or per day reached)".format(slug))
            continue
        print("Queue {}: publishing {} ({})".format(slug, spec["type"], spec["publish_at"]))
        failed = blocked = deferred = False
        for name in spec.get("platforms", list(PLATFORM_NAMES)):
            if rec["done"].get(name):
                continue  # never posted twice
            if name == "instagram" and not m.DRY_RUN:
                try:
                    if m.ig_posts_left() <= IG_RESERVE:
                        print("  instagram: near the daily API limit; trying next run")
                        deferred = True
                        continue
                except Exception as e:  # noqa: BLE001 - the publish will tell
                    print("  instagram: could not read the daily limit ({})".format(e))
            try:
                rec["done"][name] = PUBLISHERS[name](item, state, cfg)
                print("  {}: posted {}".format(name, rec["done"][name]))
            except Exception as e:  # noqa: BLE001
                print("  {}: FAILED: {}".format(name, e))
                if m.is_meta_blocked(e):
                    blocked = True
                    break
                traceback.print_exc()
                note(rec, rec["status"], "{}: {}".format(name, str(e)[:300]))
                failed = True
            m.save_state(state)  # after every platform, so a crash never double-posts
        if blocked:
            m.save_state(state)
            print("  Meta is refusing the token; the queue waits.")
            break
        wanted = spec.get("platforms", list(PLATFORM_NAMES))
        if all(rec["done"].get(n) for n in wanted):
            note(rec, "posted")
            rec["posted_ist"] = now_ist(cfg).isoformat(timespec="minutes")
            published += 1
        elif failed:
            rec["attempts"] += 1
            if rec["attempts"] >= MAX_ATTEMPTS:
                note(rec, "failed", "gave up after {} attempts".format(MAX_ATTEMPTS))
                failures += 1
        elif deferred:
            published += 1  # one item a run; it continues next run
        m.save_state(state)
    return failures


def check(queue_dir=None):
    """Offline check of every queue item: format and content guard."""
    cfg = m.load_json(m.CONFIG_PATH, {})
    items = load_items(queue_dir)
    if not items:
        print("Queue is empty.")
        return 0
    bad = 0
    for item in items:
        problems = validate(item, cfg)
        if not problems:
            problems = ["content guard: " + r for r in check_guard(item["spec"]["caption"], cfg)]
        if problems:
            bad += 1
            print("NOT OK  {}: {}".format(item["slug"], "; ".join(problems)))
        else:
            print("ok      {}: {} due {} to {}".format(
                item["slug"], item["spec"]["type"], item["spec"]["publish_at"],
                ", ".join(item["spec"].get("platforms", PLATFORM_NAMES))))
    print("Note: the guard reads captions only, never the images or video.")
    return 1 if bad else 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        sys.exit(check())
    sys.exit(__doc__)
