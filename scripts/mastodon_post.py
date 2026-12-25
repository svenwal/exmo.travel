#!/usr/bin/env python3
"""Share the oldest not-yet-shared English blog post on Mastodon (at most one per day).

Run from CI several times a day, because GitHub delays or drops scheduled runs.
Nothing is posted if a blog post was already shared today (UTC). A post is eligible when
  * its file name date is >= FIRST_ELIGIBLE (older posts are never shared),
  * it is live on the site (HTTP 200), and
  * its URL does not yet appear in the account's recent public statuses.
Format: title, summary, link, plus summary image and featured image.

Env: MASTODON_TOKEN (needs write:statuses, write:media), MASTODON_INSTANCE,
MASTODON_ACCT, SITE. Use --dry-run to only print the planned post.
"""
import glob, json, mimetypes, os, re, sys, time, uuid
import urllib.error, urllib.parse, urllib.request

FIRST_ELIGIBLE = "2026-11-20"
SITE = os.environ.get("SITE", "https://exmo.travel").rstrip("/")
INSTANCE = os.environ.get("MASTODON_INSTANCE", "https://mastodon.cloud").rstrip("/")
ACCT = os.environ.get("MASTODON_ACCT", "exmotravel")
LIMIT, LINK_LEN = 500, 23
UA = "exmo-travel-mastodon-poster/1.0"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def http(url, data=None, headers=None, method=None):
    h = {"User-Agent": UA}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    return urllib.request.urlopen(req, timeout=60)


def parse_post(path):
    text = open(path, encoding="utf-8").read()
    _, fm, body = text.split("---\n", 2)
    meta, lines, i = {}, fm.split("\n"), 0
    while i < len(lines):
        m = re.match(r"(\w+):\s*(.*)$", lines[i])
        i += 1
        if not m:
            continue
        k, v = m.groups()
        if v.strip() == "|":
            block = []
            while i < len(lines) and (lines[i].startswith("    ") or not lines[i].strip()):
                block.append(lines[i][4:])
                i += 1
            meta[k] = "\n".join(block).strip("\n")
        else:
            meta[k] = v.strip().strip('"')
    return meta, body


def image_alt(body, src, fallback):
    for m in re.finditer(r"\{\{<\s*figure(.*?)>\}\}", body, re.S):
        fig = m.group(1)
        if f'src="{src}"' in fig:
            a = re.search(r'alt="([^"]*)"', fig)
            if a:
                return a.group(1)
    return fallback


def build(path):
    name = os.path.basename(path)[:-3]
    meta, body = parse_post(path)
    summary = meta["summary"]
    paras = summary.split("\n\n")
    text = paras[0].strip().replace("...", "…")
    img = re.search(r"!\[([^\]]*)\]\(([^)]+)\)", summary)
    poster = (img.group(2), img.group(1)) if img else None
    feat = meta["featured_image"]
    images = []
    if poster:
        images.append(poster)
    images.append((feat, image_alt(body, feat, meta["title"])))
    url = f"{SITE}/en/post/{name}/"
    room = LIMIT - LINK_LEN - len(meta["title"]) - 4
    if len(text) > room:
        text = text[: room - 1].rsplit(" ", 1)[0].rstrip(".,;:… ") + "…"
    return name, url, f'{meta["title"]}\n\n{text}\n\n{url}', images


def live(url):
    try:
        return http(url, method="HEAD").status == 200
    except urllib.error.URLError:
        return False


def recent_statuses():
    acc = json.load(http(f"{INSTANCE}/api/v1/accounts/lookup?acct={ACCT}"))
    sts = json.load(http(f"{INSTANCE}/api/v1/accounts/{acc['id']}/statuses?limit=40&exclude_replies=true"))
    return sts


def shared_today(statuses):
    today = time.strftime("%Y-%m-%d", time.gmtime())
    return any(s["created_at"].startswith(today) and f"{SITE}/en/post/" in s["content"] for s in statuses)


def multipart(fields, fname, fdata, ctype):
    b = uuid.uuid4().hex
    out = b""
    for k, v in fields.items():
        out += f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    out += (f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="{fname}"\r\n'
            f"Content-Type: {ctype}\r\n\r\n").encode() + fdata + f"\r\n--{b}--\r\n".encode()
    return out, f"multipart/form-data; boundary={b}"


def upload(src, alt, token):
    path = os.path.join(ROOT, "static", src.lstrip("/"))
    ctype = mimetypes.guess_type(path)[0] or "image/jpeg"
    data, ct = multipart({"description": alt[:1500]}, os.path.basename(path), open(path, "rb").read(), ctype)
    r = http(f"{INSTANCE}/api/v2/media", data, {"Authorization": f"Bearer {token}", "Content-Type": ct})
    media = json.load(r)
    if r.status == 202:  # still processing
        for _ in range(30):
            time.sleep(2)
            try:
                if http(f"{INSTANCE}/api/v1/media/{media['id']}", headers={"Authorization": f"Bearer {token}"}).status == 200:
                    break
            except urllib.error.HTTPError:
                pass
    return media["id"]


def main():
    dry = "--dry-run" in sys.argv
    token = os.environ.get("MASTODON_TOKEN")
    if not dry and not token:
        sys.exit("MASTODON_TOKEN missing")
    statuses = recent_statuses()
    if shared_today(statuses):
        print("a post was already shared today - stopping")
        if not dry:
            return
    files = sorted(glob.glob(os.path.join(ROOT, "content/en/post/*.md")))
    for f in files:
        name = os.path.basename(f)[:-3]
        if name[:10] < FIRST_ELIGIBLE:
            continue
        name, url, status, images = build(f)
        if any(url in s["content"] for s in statuses):
            print("already shared:", name)
            continue
        if not live(url):
            print("not live yet:", name, "- stopping")
            return
        print(f"=== {name}\n{status}\n[{len(status) - len(url) + LINK_LEN} chars counted]")
        for src, alt in images:
            print(f"  image {src}\n    alt: {alt}")
        if dry:
            return
        ids = [upload(src, alt, token) for src, alt in images]
        body = urllib.parse.urlencode(
            [("status", status), ("visibility", "public"), ("language", "en")] + [("media_ids[]", i) for i in ids]
        ).encode()
        r = http(f"{INSTANCE}/api/v1/statuses", body,
                 {"Authorization": f"Bearer {token}", "Idempotency-Key": name})
        print("posted:", json.load(r)["url"])
        return
    print("nothing to share")


if __name__ == "__main__":
    main()
