#!/usr/bin/env python3
"""Build the offline R15 rig, Animate script, meshes and animations.

    python3 port/tools/fetch_r15.py

The vendored characterR15.rbxm and humanoidAnimateR15.rbxm were damaged by an
LF -> CRLF conversion. Repaired copies go to web/content/fonts/ with every
asset id pointed at a local file. Downloads must be CDN bodies dated 2016.
Nothing here needs a cookie.
"""
import gzip
import itertools
import math
import os
import re
import struct
import urllib.request

from fetch_catalog import ROOT, UA, lz4_block

SOURCE = os.path.join(ROOT, "roblox-2016-source-code-master", "content", "fonts")
CONTENT = os.path.join(ROOT, "web", "content")
ASSET = "https://assetdelivery.roblox.com/v1/asset?id={}"

# The script repeats these ids, so they are replaced entry by entry, in order.
IN_ORDER = {
    382461081: (507766666, 507766951),  # idle, both weight 1
    382460874: (507766388,),  # idle, weight 9
    382460631: (507777826, 507767714),  # walk, run
}
# Missing or R6-only id in the script -> September 2016 release animation.
REPLACED = {
    "rbxasset://R15031116/jump.xml": 507765000,
    "rbxasset://R15031116/falling.xml": 507767968,
    "rbxasset://R15031116/climb.xml": 507765644,
    **{f"http://www.roblox.com/asset/?id={old}": new for old, new in {
        178130996: 507768133,  # sit
        182393478: 507768375,  # toolnone
        129967390: 522635514,  # toolslash
        129967478: 522638767,  # toollunge
        128777973: 507770239,  # wave
        128853357: 507770453,  # point
        182435998: 507771019, 182491037: 507771955, 182491065: 507772104,  # dance
        182436842: 507776043, 182491248: 507776720, 182491277: 507776879,  # dance2
        182436935: 507777268, 182491368: 507777451, 182491423: 507777623,  # dance3
        129423131: 507770818,  # laugh
        129423030: 507770677,  # cheer
    }.items()},
}
# cheer and toollunge were uploaded again in October 2016.
VERSION_2 = (507770677, 522638767)
# The beta script only ever plays "walk", so "run" is chosen by speed here.
PATCHES = (
    ('function onRunning(speed)\n\tif speed>0.01 then\n\t\tplayAnimation("walk",',
     '-- "run" above half the default WalkSpeed; the beta script never played it.\n'
     'local moveSpeed = 0\n'
     'local function moveAnim() return moveSpeed > 8 and "run" or "walk" end\n\n'
     'function onRunning(speed)\n\tmoveSpeed = speed\n\tif speed>0.01 then\n\t\tplayAnimation(moveAnim(),'),
    ('(pose == "Running") then\n\t\tplayAnimation("walk",', '(pose == "Running") then\n\t\tplayAnimation(moveAnim(),'),
    ('function onSwimming(speed)\n', 'function onSwimming(speed)\n\tmoveSpeed = speed\n'),
)


def repair_chunks(data):
    """Yield (name, raw payload) from a CRLF-damaged binary model.

    Which CR+LF pairs were added is not recorded, so try every choice that
    gives the declared length and require exactly one distinct decoding.
    """
    pos = 32
    while True:
        end = pos + 16
        while len(data[pos:end].replace(b"\r\n", b"\n")) < 16:
            end += 1
        name, packed, size, _ = struct.unpack("<4sIII", data[pos:end].replace(b"\r\n", b"\n"))
        if name == b"END\0":
            yield name, data[end:end + size]
            return
        stored = packed or size
        pos = re.compile(rb"INST|PROP|PRNT|END\0").search(data, end + stored).start()
        payload = data[end:pos]
        extra = len(payload) - stored
        pairs = [m.start() for m in re.finditer(rb"\r\n", payload)]
        assert math.comb(len(pairs), extra) <= 10 ** 6, (name, len(pairs), extra)
        found = set()
        for drop in itertools.combinations(pairs, extra):
            fixed = bytearray(payload)
            for k in reversed(drop):
                del fixed[k]
            try:
                raw = lz4_block(bytes(fixed)) if packed else bytes(fixed)
            except IndexError:
                continue
            if len(raw) == size:
                found.add(raw)
        assert len(found) == 1, (name, len(found))
        yield name, found.pop()


def strings(blob):
    out, i = [], 0
    while i < len(blob):
        n, = struct.unpack_from("<I", blob, i)
        out.append(blob[i + 4:i + 4 + n])
        i += 4 + n
    return out


def repair(filename, prop, rewrite):
    """Write an uncompressed copy, passing each `prop` string through rewrite."""
    with open(os.path.join(SOURCE, filename), "rb") as f:
        data = f.read()
    assert data[8:15] == b"\x89\xff\r\n\x1a\r\n", filename
    data = data[:13] + data[14:]
    out = bytearray(data[:32])
    rewritten = 0
    for name, raw in repair_chunks(data):
        if name == b"PROP":
            head = 8 + struct.unpack_from("<I", raw, 4)[0]
            if raw[8:head] == prop:
                values = [rewrite(v) for v in strings(raw[head + 1:])]
                rewritten += len(values)
                raw = raw[:head + 1] + b"".join(struct.pack("<I", len(v)) + v for v in values)
        out += struct.pack("<4sIII", name, 0, len(raw), 0) + raw
    assert rewritten, (filename, prop)
    path = os.path.join(CONTENT, "fonts", filename)
    with open(path, "wb") as f:
        f.write(out)


def pose_names(path):
    with open(path, "rb") as f:
        data = f.read()
    if data[:8] == b"<roblox ":
        return set(re.findall(rb'<string name="Name">([^<]*)', data))
    names, pos = set(), 32
    while pos < len(data):
        name, packed, size = struct.unpack_from("<4sII", data, pos)
        pos += 16
        raw = lz4_block(data[pos:pos + packed]) if packed else data[pos:pos + size]
        assert len(raw) == size, path
        pos += packed or size
        if name == b"PROP":
            head = 8 + struct.unpack_from("<I", raw, 4)[0]
            if raw[8:head] == b"Name":
                names.update(strings(raw[head + 1:]))
    return names


def download_2016(asset, version, path):
    """Always overwrite, and refuse a body the CDN does not date to 2016."""
    request = urllib.request.Request(f"{ASSET.format(asset)}&version={version}", headers=UA)
    with urllib.request.urlopen(request, timeout=90) as response:
        modified = response.headers["Last-Modified"]
        data = response.read()
    assert modified and " 2016 " in modified, (asset, version, modified)
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def main():
    meshes = []

    def mesh(value):
        asset = int(re.fullmatch(rb"rbxassetid://(\d+)", value).group(1))
        meshes.append(asset)
        return f"rbxasset://meshes/{asset}.mesh".encode()

    def script(source):
        text = source.decode("latin-1")
        for old, new in REPLACED.items():
            assert f'"{old}"' in text, old
            text = text.replace(f'"{old}"', f'"rbxasset://animations/{new}.rbxm"')
        for old, news in IN_ORDER.items():
            quoted = f'"rbxassetid://{old}"'
            assert text.count(quoted) == len(news), old
            for new in news:
                text = text.replace(quoted, f'"rbxasset://animations/{new}.rbxm"', 1)
        for old, new in PATCHES:
            assert text.count(old) == 1, old
            text = text.replace(old, new)
        assert not re.search(r'id = "(?!rbxasset://animations/)[^"]*(asset|R15031116)', text)
        return text.encode("latin-1")

    repair("characterR15.rbxm", b"MeshId", mesh)
    repair("humanoidAnimateR15.rbxm", b"Source", script)

    assert len(set(meshes)) == 15, meshes
    for asset in meshes:
        path = os.path.join(CONTENT, "meshes", f"{asset}.mesh")
        download_2016(asset, 1, path)
        with open(path, "rb") as f:
            assert f.read(12) == b"version 2.00", path

    animations = sorted({*REPLACED.values(), *itertools.chain(*IN_ORDER.values())})
    for asset in animations:
        path = os.path.join(CONTENT, "animations", f"{asset}.rbxm")
        # Later versions carry newer classes.
        download_2016(asset, 2 if asset in VERSION_2 else 1, path)
        assert pose_names(path) & {b"UpperTorso", b"LowerTorso"}, path
    print(f"R15 ok: rig, Animate script, {len(meshes)} meshes, {len(animations)} animations, all dated 2016")


if __name__ == "__main__":
    main()
