#!/usr/bin/env python3
"""Self-check for the package reader: python3 port/tools/test_fetch_catalog.py"""
import struct
from xml.etree import ElementTree

import fetch_catalog as fc


def chunk(name, body, packed=False):
    data = body
    if packed:  # one literal-only LZ4 sequence
        n = len(body)
        data = (bytes([n << 4]) if n < 15 else b"\xf0" + b"\xff" * ((n - 15) // 255)
                + bytes([(n - 15) % 255])) + body
    return name + struct.pack("<III", len(data) if packed else 0, len(body), 0) + data


def column(values, width):
    """rbxm stores numbers big-endian with their bytes interleaved."""
    rows = [v.to_bytes(width, "big") for v in values]
    return bytes(row[j] for j in range(width) for row in rows)


def prop(name, kind, data):
    return struct.pack("<II", 0, len(name)) + name + bytes([kind]) + data


assert fc.lz4_block(b"\x32abc\x03\x00") == b"abcabcabc"
assert fc.lz4_block(b"\x1fa\x01\x00\x02") == b"a" * 22  # extended, overlapping match

for kind, width in ((0x03, 4), (0x1B, 8)):
    blob = (b"<roblox!" + bytes(24)
            + chunk(b"INST", struct.pack("<II", 0, 13) + b"CharacterMesh\0" + struct.pack("<I", 2), True)
            + chunk(b"PROP", prop(b"BodyPart", 0x12, column([1, 2], 4)))
            + chunk(b"PROP", prop(b"MeshId", kind, column([512355912 * 2, 7 * 2], width)), True)
            + chunk(b"END\0", b"</roblox>"))
    assert fc.character_meshes(blob) == [
        {"BodyPart": 1, "MeshId": 512355912, "BaseTextureId": 0, "OverlayTextureId": 0},
        {"BodyPart": 2, "MeshId": 7, "BaseTextureId": 0, "OverlayTextureId": 0}]

model = fc.package_model([{"BodyPart": 1, "MeshId": 512355912, "BaseTextureId": 0, "OverlayTextureId": 9}])
assert b'<int name="MeshId">512355912</int>' in model
assert fc.PACKAGE_REF.findall(model) == [b"512355912", b"9"]
assert fc.ASSET_REF.findall(b"http://www.roblox.com/asset/?id=12 rbxassetid://34") == [b"12", b"34"]


def refs(values):
    deltas = [v - p for v, p in zip(values, [0] + values)]
    return column([(d << 1 ^ d >> 31) & 0xFFFFFFFF for d in deltas], 4)


def vectors(values):
    bits = [struct.unpack(">I", struct.pack(">f", v))[0] for axis in zip(*values) for v in axis]
    n = len(values)
    return b"".join(column([(u << 1 | u >> 31) & 0xFFFFFFFF for u in bits[i:i + n]], 4)
                    for i in range(0, 3 * n, n))


def text(*values):
    return b"".join(struct.pack("<I", len(v)) + v for v in values)


def inst(cls, name, ids):
    return chunk(b"INST", struct.pack("<II", cls, len(name)) + name + b"\0"
                 + struct.pack("<I", len(ids)) + refs(ids))


def props(cls, name, kind, data):
    return chunk(b"PROP", struct.pack("<II", cls, len(name)) + name + bytes([kind]) + data, True)


# Two folders holding the same limb: R15Fixed outranks R15ArtistIntent.
blob = (b"<roblox!" + bytes(24)
        + inst(0, b"Folder", [0, 1]) + inst(1, b"MeshPart", [2, 3]) + inst(2, b"Attachment", [4, 5])
        + props(0, b"Name", 1, text(b"R15ArtistIntent", b"R15Fixed"))
        + props(1, b"Name", 1, text(b"LeftFoot", b"LeftFoot"))
        + props(1, b"MeshID", 1, text(b"rbxassetid://1",
                                      b"https://assetdelivery.roblox.com/v1/asset/?id=137146960388547"))
        + props(1, b"TextureID", 1, text(b"", b"http://roblox.com/asset/?id=582198290 "))
        + props(1, b"size", 0x0E, vectors([(1, 1, 1), (1, 0.5, 2)]))
        + props(1, b"InitialSize", 0x0E, vectors([(1, 1, 1), (2, 1, 2)]))
        + props(2, b"Name", 1, text(b"Ignored", b"LeftAnkleRigAttachment"))
        # code 0x0a: a quarter turn about Z; code 0: nine explicit floats
        + props(2, b"CFrame", 0x10, b"\x0a" + b"\0" + struct.pack("<9f", 1, 0, 0, 0, 0, -1, 0, 1, 0)
                + vectors([(1, 2, 3), (0, -0.25, 4)]))
        + chunk(b"PRNT", b"\0" + struct.pack("<I", 4) + refs([2, 3, 4, 5]) + refs([0, 1, 2, 3])))
part, = fc.r15_parts(blob)
assert part == {"name": "LeftFoot", "mesh": "137146960388547", "texture": "582198290",
                "size": (1, 0.5, 2), "scale": (0.5, 0.5, 1),
                "attachments": [("LeftAnkleRigAttachment", (0, -0.25, 4, 1, 0, 0, 0, 0, -1, 0, 1, 0))]}
assert fc.cframes(b"\x0a" + vectors([(1, 2, 3)]), 1) == [(1, 2, 3, 0, -1, 0, 1, 0, 0, 0, 0, 1)]

r15 = fc.r15_model([part])
assert b"<url>rbxassetid://137146960388547</url>" in r15
assert b'<Vector3 name="Scale"><X>0.5</X><Y>0.5</Y><Z>1</Z></Vector3>' in r15
assert fc.ASSET_REF.findall(r15) == [b"137146960388547", b"582198290"]
ElementTree.fromstring(r15)
print("ok")
