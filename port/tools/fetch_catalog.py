#!/usr/bin/env python3
"""Build the offline avatar catalog in web/catalog/ from the Roblox website.

    python3 port/tools/fetch_catalog.py            # everything, 2016 and older
    python3 port/tools/fetch_catalog.py --types face --limit 20

Collects classic Shirts, T-Shirts, Pants, head Hats, classic Faces and classic
Heads made by armitroner, the ROBLOX account, a list of 2016-era administrators
and the prolific pre-2016 clothing designers, keeps only items first created in
2016 or earlier, adds the classic R6 packages (character bundles), and writes:

    web/catalog/files/<type>/<id>.<png|rbxm|rbxmx>   template / hat model
    web/catalog/thumbs/<id>.png                      catalog thumbnail
    web/catalog/manifest.json                        what the page and the client read

Roblox only serves user-uploaded assets to a logged-in session, so pass
--cookie, set ROBLOX_COOKIE, or keep the cookie the page already saves in
asset-cookie.txt next to web/. Roblox's own items download without one.

Faces and heads are no longer listed by catalog search (they were retired in
2026), so their ids come from synpixel/roblox-classic-faces; each one is still
dated and downloaded from Roblox, with the archive PNG as a face fallback.
"""
import argparse
import gzip
import html
import itertools
import json
import os
import re
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import threading
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT = os.path.join(ROOT, "web", "catalog")
FACE_ARCHIVE = ("https://raw.githubusercontent.com/synpixel/roblox-classic-faces/"
                "main/classic-faces.json")
FACE_ARCHIVE_PNG = ("https://raw.githubusercontent.com/synpixel/roblox-classic-faces/"
                    "main/classic-faces/{id}.png")
HEAD_ARCHIVE = ("https://raw.githubusercontent.com/synpixel/roblox-classic-faces/"
                "main/classic-heads.json")
# Roblox's own placeholder head ("This is a test item! Do not buy it."): no
# thumbnail, and it is just the default head shape.
HEAD_TEST_ITEM = 91367257
CUTOFF = "2016-12-31"

# 2016-era Roblox administrators. Edit freely; ids must be user ids.
CREATORS = {
    1: "Roblox",
    610948: "armitroner",
    156: "builderman",
    261: "Shedletsky",
    504316: "BrightEyes",
    861865: "Kiseki",
    29341155: "JacksSmirkingRevenge",
    13268404: "Sorcus",
    909739228: "erev6",
    1726: "knightmare",
}

# Classic-clothing designers who were already prolific before 2017. Clothing
# only, so their hats/hair do not flood the other tabs; names are the ones the
# clothes were sold under, not today's username (commented where they differ).
CLOTHING_CREATORS = {
    916: "Matt Dusek",            # 2006 account; Smiley Flower t-shirt
    469797: "VendettaTheGreat",   # 2008 Golden Shirt of Bling Bling
    119813: "Plad",               # 2008 armour shirts
    723341: "Keletho",            # 2009 skate jackets
    441825: "GPR3",
    926275: "1UK",
    3928497: "Shaddic",
    3487360: "ibloxu20",
}

# type -> (catalog Category, Subcategory) queried per creator
CATEGORIES = {
    "shirt": (3, 56),
    "tshirt": (3, 55),
    "pants": (3, 57),
    "hat": (11, 54),        # head
    "hair": (18, 20),   # Body > Hair
    "face": None,           # classic faces come from the archive below
    "head": None,           # classic heads come from the archive below
    "shoulder": (11, 23),
    "back": (11, 25),
    "package": None,        # character bundles, see package_items()
}

# types stored as engine models (rbxmx/rbxm) rather than a texture
MODEL_TYPES = {"head", "hat", "hair", "shoulder", "back", "package"}

# classic clothing asset types -> manifest type
CLOTHING_ASSET_TYPES = {2: "tshirt", 11: "shirt", 12: "pants"}

# Every package made up to 2016 was given a bundle id in this range when Roblox
# turned packages into bundles; 84 and 312 are already newer.
PACKAGE_IDS = range(85, 312)
# body part asset type -> CharacterMesh.BodyPart
BODY_PARTS = {27: 1, 29: 2, 28: 3, 30: 4, 31: 5}
# Classic heads that bundle details no longer list: Headless Horseman.
PACKAGE_HEADS = {201: 134082579}

# Items are stored as catalog/item/<id> with no extension, so any static host
# can serve them at the URL the engine asks for.
ITEM_DIR = "item"

ASSET_CACHE = os.path.join(ROOT, "web", "asset-cache")
UA = {"User-Agent": "Mozilla/5.0 (rblx2016-catalog)"}
COOKIE = None
_last = {}
_last_lock = threading.Lock()


def headers():
    return {**UA, "Cookie": f".ROBLOSECURITY={COOKIE}"} if COOKIE else dict(UA)


def throttle(url):
    """catalog.roblox.com allows 12 requests/minute per IP; the rest are roomy.

    Slots are reserved under the lock so the download pool can share one host
    budget instead of sleeping in lockstep.
    """
    host = urllib.parse.urlsplit(url).netloc
    gap = 5.5 if host == "catalog.roblox.com" else 0.12
    with _last_lock:
        now = time.monotonic()
        wait = _last.get(host, 0) + gap - now
        _last[host] = max(now, _last.get(host, 0) + gap)
    if wait > 0:
        time.sleep(wait)


def fetch(url, tries=5):
    for attempt in range(1, tries + 1):
        throttle(url)
        try:
            req = urllib.request.Request(url, headers=headers())
            with urllib.request.urlopen(req, timeout=90) as r:
                data = r.read()
                for _ in range(3):
                    if data[:2] != b"\x1f\x8b":
                        break
                    try:
                        unzipped = gzip.decompress(data)
                    except OSError:
                        break
                    if len(unzipped) < 16 or unzipped == data:
                        break
                    data = unzipped
                return data
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise RuntimeError(
                    f"{e.code} for {url[:70]} - Roblox only serves user-uploaded "
                    "assets to a logged-in session; pass --cookie")
            if e.code == 404 or attempt == tries:
                raise
            delay = float(e.headers.get("retry-after") or 60) if e.code == 429 else 2 ** attempt
            print(f"  {e.code} on {url[:60]}... waiting {delay:.0f}s", file=sys.stderr)
            time.sleep(delay)
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
            if attempt == tries:
                raise
            time.sleep(2 ** attempt)


def get_json(url):
    return json.loads(fetch(url))


def cached_json(url, key):
    """Details lookups are the slow part of a rerun; keep them in the catalog dir."""
    path = os.path.join(OUT, ".cache", key + ".json")
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except ValueError:
            pass
    data = get_json(url)
    cache_write(path, data)
    return data


def cache_write(path, data):
    """A stopped scrape must not leave a half-written cache behind."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def search(creator, category, subcategory=None):
    """Yield every catalog item of one category for one creator."""
    cursor = None
    while True:
        url = ("https://catalog.roblox.com/v1/search/items/details"
               f"?Category={category}")
        if subcategory is not None:
            url += f"&Subcategory={subcategory}"
        url += (f"&CreatorTargetId={creator}&CreatorType=User&Limit=30"
                "&IncludeNotForSale=true")
        if cursor:
            url += "&Cursor=" + urllib.parse.quote(cursor)
        page = get_json(url)
        for item in page.get("data", []):
            if item.get("itemType") == "Asset":
                yield item
        cursor = page.get("nextPageCursor")
        if not cursor:
            return


def template_image(asset_id):
    """Classic clothing/face assets wrap the actual texture; return the image."""
    data = fetch(f"https://assetdelivery.roblox.com/v1/asset?id={asset_id}")
    if data[:4] in (b"\x89PNG", b"\xff\xd8\xff\xe0", b"\xff\xd8\xff\xe1"):
        return data
    # 2007 decals store the URL XML-escaped ("&amp;id="), so unescape first.
    text = html.unescape(data.decode("utf-8", "replace"))
    m = re.search(r"roblox\.com/asset/[^<\s]*?[?&]id=(\d+)", text) or re.search(
        r"rbxassetid://(\d+)", text)
    if not m or m.group(1) == str(asset_id):
        return data  # a plain decal XML is still usable by the client
    return fetch(f"https://assetdelivery.roblox.com/v1/asset?id={m.group(1)}")


def normalize_model_urls(data):
    """Some 2007-era models store "id= 12345" with a space; the engine can't parse it."""
    if data[:8] != b"<roblox ":
        return data
    text = data.decode("utf-8", "replace")
    fixed = re.sub(r"(id=)\s+(\d)", r"\1\2", text)
    return fixed.encode("utf-8") if fixed != text else data


def is_image(data):
    return data[:4] == b"\x89PNG" or data[:3] == b"\xff\xd8\xff"


def download(url, path, skip_existing=True):
    if skip_existing and os.path.isfile(path) and os.path.getsize(path) > 0:
        return True
    data = fetch(url)
    if not data:
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return True


def creator_items(types):
    """Collect catalog-listed items (clothing + hats) for every creator."""
    items = []
    for cid, cname in {**CREATORS, **CLOTHING_CREATORS}.items():
        clothing = [k for k in types if k in CLOTHING_ASSET_TYPES.values()]
        if clothing:
            items += clothing_items(cid, cname, clothing)
        if cid in CLOTHING_CREATORS:
            continue
        for kind in types:
            if kind in CLOTHING_ASSET_TYPES.values():
                continue
            if kind not in CATEGORIES or CATEGORIES[kind] is None:
                continue
            cache = os.path.join(OUT, ".cache", f"list-{cid}-{kind}.json")
            if os.path.isfile(cache):
                with open(cache, encoding="utf-8") as f:
                    cached = json.load(f)
                items.extend(cached)
                print(f"  {cname:22} {kind:7} {len(cached)} (cached)")
                continue
            category, subcategory = CATEGORIES[kind]
            found = 0
            this = []
            for item in search(cid, category, subcategory):
                created = (item.get("itemCreatedUtc") or "")[:10]
                if created and created > CUTOFF:
                    continue
                this.append({
                    "id": item["id"],
                    "type": kind,
                    "name": item.get("name") or "",
                    "creator": cname,
                    "created": created,
                })
                found += 1
            os.makedirs(os.path.dirname(cache), exist_ok=True)
            with open(cache, "w", encoding="utf-8") as f:
                json.dump(this, f)
            items.extend(this)
            print(f"  {cname:22} {kind:7} {found}")
    return items


def clothing_items(cid, cname, kinds):
    """One Category=3 sweep per creator, split by assetType.

    Three per-subcategory searches cost three times the rate-limited catalog
    pages for the same clothes.
    """
    cached = {}
    for kind in kinds:
        path = os.path.join(OUT, ".cache", f"list-{cid}-{kind}.json")
        if not os.path.isfile(path):
            break
        with open(path, encoding="utf-8") as f:
            cached[kind] = json.load(f)
    if len(cached) == len(kinds):
        items = []
        for kind in kinds:
            items += cached[kind]
            print(f"  {cname:22} {kind:7} {len(cached[kind])} (cached)")
        return items

    found = {kind: [] for kind in kinds}
    for item in search(cid, 3):
        kind = CLOTHING_ASSET_TYPES.get(item.get("assetType"))
        if kind not in found:
            continue
        created = (item.get("itemCreatedUtc") or "")[:10]
        if created and created > CUTOFF:
            continue
        found[kind].append({
            "id": item["id"],
            "type": kind,
            "name": item.get("name") or "",
            "creator": cname,
            "created": created,
        })
    items = []
    for kind in kinds:
        path = os.path.join(OUT, ".cache", f"list-{cid}-{kind}.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(found[kind], f)
        items += found[kind]
        print(f"  {cname:22} {kind:7} {len(found[kind])}")
    return items


# Classic head/hair pieces that only show up through a name search. Keep as a
# fallback for items the collectibles sweep still misses.
LEGACY_NAMES = [
    "Dominus", "Ice Crown", "Sparkle Time", "Valkyrie", "Clockwork",
    "Sparkle Time Fedora", "Bighead", "Shaggy", "Wisp", "Federation",
    "Domino Crown", "Hooded", "Antlers", "Halo", "Teapot", "Bluesteel",
    "Red Valk", "Bacon Hair", "Pal Hair", "Roblox Cap", "Bucket", "Crown",
]
# 42 is a 3D face accessory (a model), not the 2D face decal type.
ACCESSORY_TYPES = {8: "hat", 41: "hair", 42: "hat", 43: "back",
                   44: "shoulder", 45: "back", 46: "back", 47: "back"}

# Category=11 only returns the ordinary listings; limiteds and other
# collectibles live behind SalesTypeFilter=2, and IncludeNotForSale keeps the
# ones no longer purchasable.
SWEEPS = {
    "collectibles": "&SalesTypeFilter=2",
}


def accessory_sweep(name, extra):
    """Walk one Roblox accessory listing.

    30 items a page at 12 requests a minute, so the result and cursor are
    cached and the walk resumes after a stop; delete the cache to start over.
    """
    cache = os.path.join(OUT, ".cache", f"accessories-{name}.json")
    found, cursor, pages = [], None, 0
    if os.path.isfile(cache):
        try:
            with open(cache, encoding="utf-8") as f:
                state = json.load(f)
            found, cursor, pages = state["items"], state["cursor"], state["pages"]
            print(f"  {name} sweep: {len(found)} kept, page {pages} (cached)")
        except (ValueError, KeyError):
            found, cursor, pages = [], None, 0
    while cursor is not None or pages == 0:
        url = ("https://catalog.roblox.com/v1/search/items/details"
               "?Category=11&CreatorTargetId=1&CreatorType=User&Limit=30"
               "&IncludeNotForSale=true" + extra)
        if cursor:
            url += "&Cursor=" + urllib.parse.quote(cursor)
        page_data = get_json(url)
        for item in page_data.get("data", []):
            kind = ACCESSORY_TYPES.get(item.get("assetType"))
            created = (item.get("itemCreatedUtc") or "")[:10]
            if kind and (not created or created <= CUTOFF):
                found.append({"id": item["id"], "type": kind,
                              "name": item.get("name") or "",
                              "creator": "Roblox", "created": created})
        cursor = page_data.get("nextPageCursor")
        pages += 1
        cache_write(cache, {"items": found, "cursor": cursor, "pages": pages})
        if pages % 20 == 0:
            print(f"  {name} page {pages}: {len(found)} kept")
        if pages >= 1200:
            print(f"  {name} sweep hit the page cap", file=sys.stderr)
            break
    print(f"  {name} sweep: {len(found)} kept over {pages} pages")
    return found


def extra_accessories():
    """Add the accessory listings the per-creator category searches miss."""
    found = []
    for name, extra in SWEEPS.items():
        found += accessory_sweep(name, extra)

    for name in LEGACY_NAMES:
        # The plain listing and the collectibles listing rank differently:
        # Dominus Empyreus is only in the first, The Ice Crown only in the
        # second. Cache per name so a rerun costs one sweep, not 44 searches.
        cache = os.path.join(OUT, ".cache", "name-"
                             + re.sub(r"[^a-z0-9]+", "-", name.lower()) + ".json")
        if os.path.isfile(cache):
            try:
                with open(cache, encoding="utf-8") as f:
                    found += json.load(f)
                continue
            except ValueError:
                pass
        items = []
        for extra in ("", "&SalesTypeFilter=2"):
            try:
                page_data = get_json(
                    "https://catalog.roblox.com/v1/search/items/details"
                    "?Keyword=" + urllib.parse.quote(name)
                    + "&Category=11&CreatorTargetId=1&CreatorType=User"
                    "&Limit=30&IncludeNotForSale=true" + extra)
            except Exception as exc:
                print(f"  search {name} failed: {exc}", file=sys.stderr)
                continue
            for item in page_data.get("data", []):
                kind = ACCESSORY_TYPES.get(item.get("assetType"))
                created = (item.get("itemCreatedUtc") or "")[:10]
                if kind and created and created <= CUTOFF:
                    items.append({"id": item["id"], "type": kind,
                                  "name": item.get("name") or "",
                                  "creator": "Roblox", "created": created})
        cache_write(cache, items)
        found += items
    return found


def archive_items(url, kind, asset_type):
    """Retired catalog types: ids from the community archive, dated on economy."""
    archive = get_json(url)
    print(f"  archive: {len(archive)} classic {kind}s")
    items = []
    for entry in archive:
        aid = entry.get("id")
        if not aid:
            continue
        try:
            details = cached_json(f"https://economy.roblox.com/v2/assets/{aid}/details",
                                  f"asset-{aid}")
        except Exception as e:
            print(f"  {kind} {aid} details failed: {e}", file=sys.stderr)
            continue
        if details.get("AssetTypeId") != asset_type:
            continue
        created = (details.get("Created") or "")[:10]
        if created and created > CUTOFF:
            continue
        items.append({
            "id": aid,
            "type": kind,
            "name": details.get("Name") or entry.get("name") or "",
            "creator": (details.get("Creator") or {}).get("Name") or "Roblox",
            "created": created,
        })
    print(f"  {kind}s  2016 and older: {len(items)}")
    return items


def face_items():
    """Classic faces: ids from the community archive, dated and fetched from Roblox."""
    return archive_items(FACE_ARCHIVE, "face", 18)


def head_items():
    """Classic heads (asset type 17), minus Roblox's placeholder/test head."""
    return [it for it in archive_items(HEAD_ARCHIVE, "head", 17)
            if it["id"] != HEAD_TEST_ITEM]


def lz4_block(data):
    """Decompress one LZ4 block (rbxm chunks); the stdlib has no LZ4."""
    out, i = bytearray(), 0

    def length(n, i):
        if n == 15:
            while True:
                n += data[i]
                i += 1
                if data[i - 1] != 255:
                    break
        return n, i

    while i < len(data):
        token = data[i]
        n, i = length(token >> 4, i + 1)
        out += data[i:i + n]
        i += n
        if i >= len(data):
            break
        offset = data[i] | data[i + 1] << 8
        n, i = length(token & 15, i + 2)
        for _ in range(n + 4):
            out.append(out[-offset])
    return bytes(out)


def model_chunks(blob):
    """(name, body) of the chunks of a binary model that describe its instances."""
    if blob[:8] != b"<roblox!":
        raise ValueError("not a binary model")
    pos = 32
    while pos + 16 <= len(blob):
        name = blob[pos:pos + 4]
        packed, size = struct.unpack_from("<II", blob, pos + 4)
        raw = blob[pos + 16:pos + 16 + (packed or size)]
        pos += 16 + (packed or size)
        if name in (b"INST", b"PROP", b"PRNT"):
            yield name, lz4_block(raw) if packed else raw


def class_chunk(raw):
    """Class id, class or property name and payload of an INST/PROP chunk."""
    cls, n = struct.unpack_from("<II", raw)
    return cls, raw[8:8 + n].decode(), raw[8 + n:]


def column(data, count, width=4):
    """rbxm stores numbers big-endian with their bytes interleaved."""
    return [int.from_bytes(data[k:count * width:count], "big") for k in range(count)]


def zigzag(v):
    return (v >> 1) ^ -(v & 1)


def referents(data, count):
    return list(itertools.accumulate(map(zigzag, column(data, count))))


def strings(data, count):
    values, pos = [], 0
    for _ in range(count):
        n = struct.unpack_from("<I", data, pos)[0]
        values.append(data[pos + 4:pos + 4 + n])
        pos += 4 + n
    return values


def vector3s(data, count):
    def floats(values):  # the sign bit is stored last
        return [struct.unpack(">f", ((v >> 1 | v << 31) & 0xFFFFFFFF).to_bytes(4, "big"))[0]
                for v in values]
    return list(zip(*(floats(column(data[i * 4 * count:], count)) for i in range(3))))


def cframes(data, count):
    """(x, y, z, R00..R22) each; axis-aligned rotations are stored as one byte."""
    def axis(n):
        return [(-1.0 if n >= 3 else 1.0) if i == n % 3 else 0.0 for i in range(3)]
    rotations, pos = [], 0
    for _ in range(count):
        code, pos = data[pos], pos + 1
        if code:
            x, y = axis((code - 1) // 6), axis((code - 1) % 6)
            z = [x[1] * y[2] - x[2] * y[1], x[2] * y[0] - x[0] * y[2], x[0] * y[1] - x[1] * y[0]]
            rotations.append([c[row] for row in range(3) for c in (x, y, z)])
        else:
            rotations.append(list(struct.unpack_from("<9f", data, pos)))
            pos += 36
    return [(*p, *r) for p, r in zip(vector3s(data[pos:], count), rotations)]


def character_meshes(blob):
    """CharacterMesh properties of a binary body-part model.

    Roblox re-saved these with 64-bit ids (type 0x1b). The 2016 reader skips
    that type and sees 0, which is why the models cannot be used directly.
    """
    fields = ("BodyPart", "MeshId", "BaseTextureId", "OverlayTextureId")
    counts, props = {}, {}
    for name, raw in model_chunks(blob):
        if name == b"PRNT":
            continue
        cls, label, rest = class_chunk(raw)
        if name == b"INST":
            if label == "CharacterMesh":
                counts[cls] = struct.unpack_from("<I", rest, 1)[0]
        elif cls in counts and label in fields:
            count, kind, rest = counts[cls], rest[0], rest[1:]
            width = {0x03: 4, 0x12: 4, 0x1b: 8}[kind]  # int32, enum, int64
            values = column(rest, count, width)
            if kind != 0x12:
                values = [zigzag(v) for v in values]
            props.setdefault(cls, {})[label] = values
    return [{f: props[cls].get(f, [0] * n)[k] for f in fields}
            for cls, n in counts.items() if cls in props for k in range(n)]


# A body part model holds the same R15 limb several times; the first wins.
R15_FOLDERS = (b"R15", b"R15Fixed", b"R15ArtistIntent")


def url_asset_id(url):
    m = re.search(rb"(?:[?&]id=|rbxassetid://)\s*(\d+)", url or b"")
    return m.group(1).decode() if m else ""  # a string: new ids exceed 2^32


def r15_parts(blob):
    """The R15 MeshParts of a body-part model, as Part + SpecialMesh data."""
    objects, classes = {}, {}
    decoders = {0x01: strings, 0x0e: vector3s, 0x10: cframes}
    for name, raw in model_chunks(blob):
        if name == b"PRNT":
            count = struct.unpack_from("<I", raw, 1)[0]
            for child, parent in zip(referents(raw[5:], count), referents(raw[5 + 4 * count:], count)):
                if child in objects:
                    objects[child]["parent"] = parent
            continue
        cls, label, rest = class_chunk(raw)
        if name == b"INST":
            if label in ("Folder", "MeshPart", "Attachment"):
                count = struct.unpack_from("<I", rest, 1)[0]
                classes[cls] = [objects.setdefault(ref, {"class": label})
                                for ref in referents(rest[5:], count)]
        elif cls in classes and rest[0] in decoders:
            for obj, value in zip(classes[cls], decoders[rest[0]](rest[1:], len(classes[cls]))):
                obj[label] = value

    for folder in R15_FOLDERS:
        folders = {ref for ref, o in objects.items()
                   if o["class"] == "Folder" and o.get("Name") == folder}
        meshes = [(ref, o) for ref, o in objects.items()
                  if o["class"] == "MeshPart" and o.get("parent") in folders]
        if meshes:
            break
    else:
        return []

    parts = []
    for ref, o in meshes:
        mesh = url_asset_id(o.get("MeshId") or o.get("MeshID"))
        if not mesh:
            continue
        size = o["size"]
        parts.append({
            "name": o["Name"].decode(), "mesh": mesh,
            "texture": url_asset_id(o.get("TextureID")), "size": size,
            "scale": tuple(s / i if i else 1.0 for s, i in zip(size, o.get("InitialSize", size))),
            "attachments": [(a["Name"].decode(), a["CFrame"]) for a in objects.values()
                            if a["class"] == "Attachment" and a.get("parent") == ref],
        })
    return parts


def r15_model(parts):
    """R15 limbs as an XML model the 2016 reader accepts; main.cpp swaps them in."""
    def vector(name, v):
        return f'<Vector3 name="{name}"><X>{v[0]:.9g}</X><Y>{v[1]:.9g}</Y><Z>{v[2]:.9g}</Z></Vector3>'

    def content(name, asset):
        value = f"<url>rbxassetid://{asset}</url>" if asset else "<null></null>"
        return f'<Content name="{name}">{value}</Content>'

    def item(cls, ref, name, props, children=""):
        return (f'<Item class="{cls}" referent="{ref}"><Properties>'
                f'<string name="Name">{html.escape(name)}</string>{props}</Properties>{children}</Item>')

    tags = ("X", "Y", "Z", "R00", "R01", "R02", "R10", "R11", "R12", "R20", "R21", "R22")
    items = []
    for n, p in enumerate(parts):
        children = item("SpecialMesh", f"M{n}", "Mesh",
                        '<token name="MeshType">5</token>' + content("MeshId", p["mesh"])
                        + content("TextureId", p["texture"]) + vector("Scale", p["scale"]))
        for k, (name, frame) in enumerate(p["attachments"]):
            values = "".join(f"<{t}>{v:.9g}</{t}>" for t, v in zip(tags, frame))
            children += item("Attachment", f"A{n}_{k}", name,
                             f'<CoordinateFrame name="CFrame">{values}</CoordinateFrame>')
        items.append(item("Part", f"P{n}", p["name"],
                          '<token name="formFactorRaw">3</token>' + vector("size", p["size"]), children))
    return f'<roblox version="4">{"".join(items)}</roblox>'.encode()


def package_model(meshes):
    """The body parts as an XML model with the 32-bit ids the engine reads."""
    items = "".join(
        f'<Item class="CharacterMesh" referent="RBX{n}"><Properties>'
        f'<token name="BodyPart">{m["BodyPart"]}</token>'
        + "".join(f'<int name="{key}">{m[key]}</int>'
                  for key in ("BaseTextureId", "MeshId", "OverlayTextureId"))
        + '<string name="Name">CharacterMesh</string></Properties></Item>'
        for n, m in enumerate(meshes))
    return f'<roblox version="4">{items}</roblox>'.encode()


def asset_item(aid, kind):
    details = cached_json(f"https://economy.roblox.com/v2/assets/{aid}/details", f"asset-{aid}")
    return {"id": aid, "type": kind, "name": details.get("Name") or "",
            "creator": (details.get("Creator") or {}).get("Name") or "Roblox",
            "created": (details.get("Created") or "")[:10]}


def asset_head(aid):
    """First bytes of an asset, b"" if unavailable; checked, never kept."""
    try:
        path = os.path.join(ASSET_CACHE, aid)
        if os.path.isfile(path):
            with open(path, "rb") as f:
                return f.read(16)
        return fetch(f"https://assetdelivery.roblox.com/v1/asset?id={aid}")[:16]
    except Exception:
        return b""


def package_items(ids=PACKAGE_IDS):
    """Classic packages plus the hats, hair and clothes that came with them."""
    ids, bundles = list(ids), []
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        bundles += cached_json("https://catalog.roblox.com/v1/bundles/details?bundleIds="
                               + ",".join(map(str, chunk)), f"bundles-{chunk[0]}-{chunk[-1]}")

    def body(bundle):
        meshes, limbs = [], []
        for part in bundle["items"]:
            if part.get("assetType") not in BODY_PARTS:
                continue
            try:
                blob = fetch(f"https://assetdelivery.roblox.com/v1/asset?id={part['id']}")
                meshes += character_meshes(blob)
                limbs += r15_parts(blob)
            except Exception as e:
                print(f"  package {bundle['id']} part {part['id']} failed: {e}", file=sys.stderr)
        return meshes, limbs

    with ThreadPoolExecutor(max_workers=6) as pool:
        bodies = list(pool.map(body, bundles))
    refs = {str(m[key]) for meshes, _ in bodies for m in meshes
            for key in ("MeshId", "BaseTextureId", "OverlayTextureId") if m[key]}
    refs |= {p[key] for _, limbs in bodies for p in limbs for key in ("mesh", "texture") if p[key]}
    # Only checked, never kept: /asset fetches and caches them when worn.
    with ThreadPoolExecutor(max_workers=6) as pool:
        heads = dict(zip(refs, pool.map(asset_head, refs)))
    missing = {ref for ref, head in heads.items() if not head}
    print(f"  package meshes/textures: {len(refs)}, unavailable: {sorted(missing)}")

    wearable = {**ACCESSORY_TYPES, **CLOTHING_ASSET_TYPES}
    items = []
    r15 = {"full": 0, "partial": 0, "none": 0}
    for bundle, (meshes, parts) in zip(bundles, bodies):
        bid = bundle["id"]
        meshes = [m for m in meshes if m["MeshId"] and str(m["MeshId"]) not in missing]
        for m in meshes:
            for key in ("BaseTextureId", "OverlayTextureId"):
                if str(m[key]) in missing:
                    m[key] = 0
        limbs = [p["id"] for p in bundle["items"] if p.get("assetType") in BODY_PARTS]
        extras = [(p["id"], wearable[p["assetType"]]) for p in bundle["items"]
                  if p.get("assetType") in wearable]
        if bid in PACKAGE_HEADS:
            extras.append((PACKAGE_HEADS[bid], "head"))
        if limbs and not meshes:
            print(f"  package {bid} {bundle['name']}: no readable body, skipped", file=sys.stderr)
            continue
        extras = [it for it in (asset_item(*e) for e in extras) if it["created"] <= CUTOFF]
        created = asset_item(limbs[0], "")["created"] if limbs else extras[0]["created"]
        if created > CUTOFF:
            continue
        path = os.path.join(OUT, ITEM_DIR, str(bid))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(package_model(meshes))
        # The 2016 mesh reader stops at 2.00; a limb it cannot read stays stock.
        usable = {p["name"]: {**p, "texture": "" if p["texture"] in missing else p["texture"]}
                  for p in parts if heads[p["mesh"]].startswith((b"version 1.", b"version 2.00"))}
        if usable:
            with open(path + "-r15", "wb") as f:
                f.write(r15_model(usable.values()))
        if limbs:
            r15["full" if len(usable) == 14 else "partial" if usable else "none"] += 1
        items.append({"id": bid, "type": "package", "name": bundle["name"].strip(),
                      "creator": "Roblox", "created": created,
                      "wears": [it["id"] for it in extras]})
        items += extras
    print(f"  packages: {sum(it['type'] == 'package' for it in items)}, R15 bodies: {r15}")
    return items


def thumbnails(items):
    """Batch the 150x150 catalog thumbnails; they are public CDN URLs."""
    packages = [it["id"] for it in items if it["type"] == "package"]
    thumbnail_batch(packages, "bundles/thumbnails?bundleIds=")
    thumbnail_batch([it["id"] for it in items if it["type"] != "package"], "assets?assetIds=")


def thumbnail_batch(ids, endpoint):
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        data = get_json("https://thumbnails.roblox.com/v1/" + endpoint
                        + ",".join(map(str, chunk))
                        + "&size=150x150&format=Png&isCircular=false").get("data", [])
        by_id = {d.get("targetId"): d.get("imageUrl") for d in data}
        for aid in chunk:
            url = by_id.get(aid)
            if not url:
                continue
            try:
                download(url, os.path.join(OUT, "thumbs", f"{aid}.png"))
            except Exception as e:
                print(f"  thumbnail {aid} failed: {e}", file=sys.stderr)


ASSET_REF = re.compile(
    rb"(?:roblox\.com/asset(?:/[^\s<\"]*?)?[?&]id=|rbxassetid://)(\d{1,20})")
PACKAGE_REF = re.compile(rb'<int name="(?:Mesh|BaseTexture|OverlayTexture)Id">([1-9]\d*)<')


def hat_assets(items):
    """Mesh/texture assets the hat and head models point at, so they work offline."""
    return model_refs(items, MODEL_TYPES - {"package"}, ASSET_REF)


def model_refs(items, types, pattern):
    ids = set()
    for it in items:
        if it["type"] not in types:
            continue
        try:
            with open(os.path.join(OUT, it["file"]), "rb") as f:
                blob = f.read()
        except OSError:
            continue
        ids.update(m.decode() for m in pattern.findall(blob))
    return sorted(ids)


def package_refs(items):
    """Meshes/textures of package bodies, R6 and R15: fetched when worn, not packed."""
    r15 = [{**it, "file": it["file"] + "-r15"} for it in items if it["type"] == "package"]
    return set(model_refs(items, {"package"}, PACKAGE_REF)) | set(model_refs(r15, {"package"}, ASSET_REF))


def prefetch_assets(ids):
    """Copy model meshes/textures into web/asset-cache, decompressed."""
    def fetch_one(asset_id):
        path = os.path.join(ASSET_CACHE, asset_id)
        if os.path.isfile(path) and os.path.getsize(path) > 0:
            return asset_id, "cached"
        try:
            data = fetch(f"https://assetdelivery.roblox.com/v1/asset?id={asset_id}")
        except Exception as e:
            return asset_id, f"failed: {e}"
        os.makedirs(ASSET_CACHE, exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return asset_id, "ok"

    counts = {"ok": 0, "cached": 0, "failed": 0}
    failures = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for asset_id, status in pool.map(fetch_one, ids):
            if status.startswith("failed"):
                counts["failed"] += 1
                failures.append(asset_id)
                print(f"  asset {asset_id} {status}", file=sys.stderr)
            else:
                counts[status] += 1
    print(f"  model assets: {counts['ok']} fetched, {counts['cached']} cached, "
          f"{counts['failed']} unavailable")
    return failures


def main():
    sys.stdout.reconfigure(line_buffering=True)
    global OUT, COOKIE
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cookie", help=".ROBLOSECURITY value (or ROBLOX_COOKIE env)")
    ap.add_argument("--out", default=OUT, help=f"output folder (default: {OUT})")
    ap.add_argument("--types", default="shirt,tshirt,pants,hat,hair,shoulder,back,face,head,package")
    ap.add_argument("--limit", type=int, default=0, help="debug: stop after N items per type")
    args = ap.parse_args()

    OUT = os.path.abspath(args.out)
    COOKIE = (args.cookie or os.environ.get("ROBLOX_COOKIE") or "").replace(
        ".ROBLOSECURITY=", "").strip() or None
    if not COOKIE:
        for path in (os.path.join(ROOT, "asset-cookie.txt"),
                     os.path.join(ROOT, "asset-cookie")):
            if os.path.isfile(path):
                COOKIE = open(path, encoding="utf-8", errors="ignore").read().strip() or None
                if COOKIE:
                    break
    print(f"cookie: {'yes' if COOKIE else 'no (user-uploaded assets will 401)'}")

    types = [t.strip().lower() for t in args.types.split(",") if t.strip()]
    unknown = [t for t in types if t not in CATEGORIES]
    if unknown:
        sys.exit(f"unknown types: {', '.join(unknown)}")

    items = []
    print("catalog listings:")
    items += creator_items([t for t in types if t in CATEGORIES])
    if "hat" in types:
        print("accessories sweep:")
        items += extra_accessories()
    if "face" in types:
        print("classic faces:")
        items += face_items()
    if "head" in types:
        print("classic heads:")
        items += head_items()
    if "package" in types:
        print("classic packages:")
        items += package_items()

    # one entry per id; a face and a clothing item can never share an id
    seen = {}
    for it in items:
        seen.setdefault(it["id"], it)
    items = sorted(seen.values(), key=lambda i: (i["type"], i["created"], i["name"]))
    if args.limit:
        by_type = {}
        limited = []
        for it in items:
            n = by_type.get(it["type"], 0)
            if n < args.limit:
                by_type[it["type"]] = n + 1
                limited.append(it)
        items = limited
    print(f"{len(items)} items to save")

    def save_item(index_item):
        n, it = index_item
        aid, kind = it["id"], it["type"]
        rel = f"{ITEM_DIR}/{aid}"
        try:
            path = os.path.join(OUT, rel)
            if kind in MODEL_TYPES:
                if not os.path.isfile(path) or os.path.getsize(path) == 0:
                    data = normalize_model_urls(
                        fetch(f"https://assetdelivery.roblox.com/v1/asset?id={aid}"))
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    with open(path, "wb") as f:
                        f.write(data)
            else:
                path = os.path.join(OUT, rel)
                keep = os.path.isfile(path) and os.path.getsize(path) > 0
                if not keep:
                    try:
                        data = template_image(aid)
                    except Exception:
                        if kind != "face":
                            raise
                        data = fetch(FACE_ARCHIVE_PNG.format(id=aid))
                    if not is_image(data):
                        raise ValueError("asset did not yield an image")
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    with open(path, "wb") as f:
                        f.write(data)
            return n, it, rel, None
        except Exception as e:
            return n, it, None, str(e)

    manifest = []
    ok = failed = 0
    total = len(items)
    with ThreadPoolExecutor(max_workers=6) as pool:
        for n, it, rel, error in pool.map(save_item, enumerate(items, 1)):
            if error:
                failed += 1
                print(f"[{n}/{total}] {it['type']:6} {it['id']:>12} FAILED: {error}", file=sys.stderr)
                continue
            ok += 1
            print(f"[{n}/{total}] {it['type']:6} {it['id']:>12} {it['created']} {it['name'][:40]}")
            manifest.append({**it, "file": rel, "thumb": f"thumbs/{it['id']}.png"})

    # A partial run (--types/--limit) must not drop the rest of the catalog.
    try:
        with open(os.path.join(OUT, "manifest.json"), encoding="utf-8") as f:
            previous = json.load(f)["items"]
    except (OSError, ValueError, KeyError):
        previous = []
    have = {it["id"] for it in manifest}
    manifest += [it for it in previous if it["id"] not in have and it["type"] not in types]
    manifest.sort(key=lambda i: (i["type"], i["created"], i["name"]))
    have = {it["id"] for it in manifest}

    # Hand-made items (web/catalog/local-items.json) survive a rescrape.
    local = os.path.join(OUT, "local-items.json")
    if os.path.isfile(local):
        with open(local, encoding="utf-8") as f:
            for entry in json.load(f).get("items", []):
                if entry["id"] not in have and entry.get("file") and os.path.isfile(os.path.join(OUT, entry["file"])):
                    manifest.append(entry)

    # Manifest first: a thumbnail hiccup must not cost us the catalog.
    with open(os.path.join(OUT, "manifest.json"), "w") as f:
        json.dump({"items": manifest}, f, indent=1)
    print(f"saved {ok}, failed {failed} -> {os.path.join(OUT, 'manifest.json')}")

    print("thumbnails:")
    thumbnails(manifest)

    print("model meshes/textures:")
    prefetch_assets(hat_assets(manifest))
    print("done")


if __name__ == "__main__":
    main()
