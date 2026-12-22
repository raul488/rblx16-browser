#!/usr/bin/env python3
"""Writes web/content/fonts/CompositR15*.mesh and checks every R15 package.

Stock R15 meshes are UV mapped to the 585x559 clothing template, package meshes
to Roblox's compositing canvases (torso 388x272, limbs 264x284 pixels). For each
flat side of each body part this fits UV against vertex position, on the stock
mesh and on every untextured package mesh in web/catalog/item/*-r15, and writes
quads that copy the template face onto the median canvas face, so
MaterialGenerator.cpp can dress any package limb. Relink after running.

Meshes come from web/asset-cache, else from a running web/serve.py (--server).
Prints totals and the limbs that fail a check. A limb whose UVs miss a face
just shows body colour there.
"""
import argparse
import glob
import math
import os
import re
import struct
import sys
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from statistics import median

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # python -I leaves it out
import fetch_catalog as fc  # noqa: E402

FONTS = os.path.join(fc.ROOT, "web", "content", "fonts")
STOCK_MESHES = os.path.join(fc.ROOT, "web", "content", "meshes")
TEMPLATE = (585, 559)
CANVASES = {"Torso": (388, 272), "LeftArm": (264, 284), "RightArm": (264, 284),
            "LeftLeg": (264, 284), "RightLeg": (264, 284)}
PARTS = {"Torso": ("UpperTorso", "LowerTorso")}
JOINTS = {"UpperTorso": ("Waist", "Neck", "LeftShoulder", "RightShoulder"),
          "LowerTorso": ("Root", "Waist", "LeftHip", "RightHip")}
for side in ("Left", "Right"):
    for limb, names, joints in (("Arm", ("UpperArm", "LowerArm", "Hand"), ("Shoulder", "Elbow", "Wrist")),
                                ("Leg", ("UpperLeg", "LowerLeg", "Foot"), ("Hip", "Knee", "Ankle"))):
        PARTS[side + limb] = tuple(side + n for n in names)
        for i, name in enumerate(names):
            JOINTS[side + name] = tuple(side + j for j in joints[i:i + 2])
CANVAS_OF = {part: canvas for canvas, parts in PARTS.items() for part in parts}
# Sides of the part's box as (axis, direction). Joint caps (Y) first, so the
# outer faces are drawn over them.
SIDES = [(1, 1), (1, -1), (0, 1), (0, -1), (2, 1), (2, -1)]
FRONT = (2, -1)
CELL = 2  # canvas and template pixels per grid cell


def read_mesh(data):
    """Vertices (position, normal, uv) and triangles of a 1.x or 2.00 mesh."""
    if data.startswith(b"version 2.00"):
        start = data.index(b"\n") + 1
        header, stride, face = struct.unpack_from("<HBB", data, start)
        count, triangles = struct.unpack_from("<II", data, start + 4)
        first = start + header
        assert stride >= 32 and face >= 12 and first + count * stride + triangles * face <= len(data)
        vertices = [struct.unpack_from("<8f", data, first + i * stride) for i in range(count)]
        first += count * stride
        faces = [struct.unpack_from("<III", data, first + i * face) for i in range(triangles)]
    else:
        assert data.startswith((b"version 1.00", b"version 1.01")), data[:12]
        values = [[float(x) for x in g.split(b",")]
                  for g in re.findall(rb"\[([^\]]*)\]", data.split(b"\n", 2)[2])]
        flip = data.startswith(b"version 1.00")
        vertices = [(*values[i], *values[i + 1], values[i + 2][0],
                     1 - values[i + 2][1] if flip else values[i + 2][1])
                    for i in range(0, len(values), 3)]
        faces = [(i, i + 1, i + 2) for i in range(0, len(vertices), 3)]
    assert faces and all(i < len(vertices) for f in faces for i in f)
    assert all(math.isfinite(x) for v in vertices for x in v)
    return vertices, faces


def det3(m):
    return (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
            - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
            + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))


def affine(rows, values):
    """Least squares c with c[0] + c[1]*a + c[2]*b = value, rows being (1, a, b)."""
    m = [[sum(r[i] * r[j] for r in rows) for j in range(3)] for i in range(3)]
    d = det3(m)
    if abs(d) < 1e-6:
        return None
    y = [sum(r[i] * v for r, v in zip(rows, values)) for i in range(3)]
    return [det3([[y[i] if k == j else m[i][k] for k in range(3)] for i in range(3)]) / d for j in range(3)]


def side_of(vertices, face):
    """(axis, direction) the triangle mostly faces."""
    n = [sum(vertices[i][3 + a] for i in face) for a in range(3)]
    axis = max(range(3), key=lambda a: abs(n[a]))
    return axis, 1 if n[axis] > 0 else -1


def cells(points):
    """Grid cells whose centre is inside the triangle."""
    (ax, ay), (bx, by), (cx, cy) = ((x / CELL - 0.5, y / CELL - 0.5) for x, y in points)
    det = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
    if abs(det) < 1e-9:
        return
    for y in range(math.ceil(min(ay, by, cy)), math.floor(max(ay, by, cy)) + 1):
        for x in range(math.ceil(min(ax, bx, cx)), math.floor(max(ax, bx, cx)) + 1):
            s = ((by - cy) * (x - cx) + (cx - bx) * (y - cy)) / det
            t = ((cy - ay) * (x - cx) + (ax - cx) * (y - cy)) / det
            if s >= -1e-6 and t >= -1e-6 and s + t <= 1 + 1e-6:
                yield x, y


def rectangles(meshes, size):
    """Where each (part, side) lies on a canvas, from the meshes of its parts.

    meshes: {part: [mesh]}. A cell goes to the (part, side) most meshes put
    there; each result is the box of its largest connected area.
    """
    votes = {}
    for part, group in meshes.items():
        for vertices, faces in group:
            seen = {}
            for f in faces:
                points = [(vertices[i][6] * size[0], vertices[i][7] * size[1]) for i in f]
                seen.setdefault((part, side_of(vertices, f)), set()).update(cells(points))
            for key, covered in seen.items():
                for cell in covered:
                    here = votes.setdefault(cell, Counter())
                    here[key] += 1 / len(group)  # share of the part's meshes
    won = {}
    for cell, here in votes.items():
        # Joint caps (Y) lose ties: stock ones overlap the side they join.
        key, share = max(here.items(), key=lambda kv: (kv[1], kv[0][1][0] != 1))
        if share >= 0.25:
            won.setdefault(key, set()).add(cell)
    result = {}
    for key, rest in won.items():
        largest = []
        while rest:
            stack, area = [rest.pop()], []
            while stack:
                x, y = stack.pop()
                area.append((x, y))
                for near in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                    if near in rest:
                        rest.remove(near)
                        stack.append(near)
            largest = max(largest, area, key=len)
        if len(largest) >= 8:
            result[key] = (min(x for x, _ in largest) * CELL, min(y for _, y in largest) * CELL,
                           (max(x for x, _ in largest) + 1) * CELL, (max(y for _, y in largest) + 1) * CELL)
    return result


def faces_of_template(part, mesh):
    """rectangles() for a stock mesh, whose template faces are separate UV islands.

    A side's box covers the island holding most of its area, so that it includes
    the bevels; joint caps and bevels (Y) in that island are not part of a side.
    """
    vertices, faces = mesh
    uv = [(vertices[i][6] * TEMPLATE[0], vertices[i][7] * TEMPLATE[1]) for i in range(len(vertices))]
    root = {}

    def find(point):
        while root.setdefault(point, point) != point:
            root[point] = point = root[root[point]]
        return point

    keys = [[(round(uv[i][0]), round(uv[i][1])) for i in f] for f in faces]
    for first, *others in keys:
        for other in others:
            root[find(other)] = find(first)
    islands, areas = {}, Counter()
    for f, key in zip(faces, keys):
        island = find(key[0])
        axis, sign = side_of(vertices, f)
        islands.setdefault((island, (axis, sign) if axis == 1 else None), []).extend(uv[i] for i in f)
        (ax, ay), (bx, by), (cx, cy) = (uv[i] for i in f)
        areas[side_of(vertices, f), island] += abs((bx - ax) * (cy - ay) - (cx - ax) * (by - ay))
    result = {}
    for side in SIDES:
        area, island = max(((a, i) for (s, i), a in areas.items() if s == side), default=(0, None))
        if area:
            xs, ys = zip(*islands[island, side if side[0] == 1 else None])
            result[part, side] = (min(xs), min(ys), max(xs), max(ys))
    return result


def orientation(mesh, side, rect, size):
    """Which corner of rect each corner of the mesh box's side lands on, or None."""
    vertices, faces = mesh
    axis = side[0]
    a, b = (i for i in range(3) if i != axis)
    low = [min(v[i] for v in vertices) for i in range(3)]
    span = [max(v[i] for v in vertices) - low[i] or 1 for i in range(3)]
    rows, us, vs, weights = [], [], [], []
    for f in faces:
        if side_of(vertices, f) != side:
            continue
        uv = [(vertices[i][6] * size[0], vertices[i][7] * size[1]) for i in f]
        x, y = sum(p[0] for p in uv) / 3, sum(p[1] for p in uv) / 3
        if rect[0] <= x <= rect[2] and rect[1] <= y <= rect[3]:
            for i, (u, v) in zip(f, uv):
                rows.append((1, (vertices[i][a] - low[a]) / span[a], (vertices[i][b] - low[b]) / span[b]))
                us.append(u)
                vs.append(v)
    if len(rows) < 3:
        return None
    cu, cv = affine(rows, us), affine(rows, vs)
    if not cu or not cv:
        return None
    box = ((0, 0), (1, 0), (1, 1), (0, 1))
    values = [[c[0] + c[1] * s + c[2] * t for s, t in box] for c in (cu, cv)]
    result = tuple((u > sum(values[0]) / 4, v > sum(values[1]) / 4) for u, v in zip(*values))
    return result if len(set(result)) == 4 else None


def corners(rect, turn):
    return [(rect[2] if right else rect[0], rect[3] if low else rect[1]) for right, low in turn]


def uv_off(mesh, size, quads):
    """Share of the mesh's UV area that no quad paints."""
    vertices, faces = mesh
    boxes = [(min(x for x, _ in q) - 2, max(x for x, _ in q) + 2,
              min(y for _, y in q) - 2, max(y for _, y in q) + 2) for q, _ in quads]
    total = outside = 0.0
    for f in faces:
        p = [(vertices[i][6] * size[0], vertices[i][7] * size[1]) for i in f]
        area = abs((p[1][0] - p[0][0]) * (p[2][1] - p[0][1]) - (p[2][0] - p[0][0]) * (p[1][1] - p[0][1]))
        x, y = sum(q[0] for q in p) / 3, sum(q[1] for q in p) / 3
        total += area
        if not any(a <= x <= b and c <= y <= d for a, b, c, d in boxes):
            outside += area
    return outside / total if total else 1.0


def stock_parts():
    """Body part name -> mesh of the stock R15 rig in web/content."""
    with open(os.path.join(FONTS, "characterR15.rbxm"), "rb") as f:
        blob = f.read()
    names, classes, meshes, parents = {}, {}, {}, {}
    for chunk, raw in fc.model_chunks(blob):
        if chunk == b"PRNT":
            count = struct.unpack_from("<I", raw, 1)[0]
            parents = dict(zip(fc.referents(raw[5:], count), fc.referents(raw[5 + 4 * count:], count)))
            continue
        cls, label, rest = fc.class_chunk(raw)
        if chunk == b"INST":
            classes[cls] = fc.referents(rest[5:], struct.unpack_from("<I", rest, 1)[0])
        elif label in ("Name", "MeshId") and rest[0] == 1:
            (names if label == "Name" else meshes).update(
                zip(classes[cls], fc.strings(rest[1:], len(classes[cls]))))
    result = {}
    for ref, url in meshes.items():
        part = names.get(parents.get(ref), b"").decode()
        if part in CANVAS_OF:
            with open(os.path.join(STOCK_MESHES, url.decode().rsplit("/", 1)[1]), "rb") as f:
                result[part] = read_mesh(f.read())
    assert len(result) == len(CANVAS_OF), sorted(result)
    return result


def package_limbs():
    """Every limb of every scraped package: (package, part, mesh id, textured, attachments)."""
    limbs = []
    for path in glob.glob(os.path.join(fc.OUT, fc.ITEM_DIR, "*-r15")):
        package = int(os.path.basename(path)[:-4])
        for part in ET.parse(path).getroot().findall("Item[@class='Part']"):
            mesh = part.find("Item[@class='SpecialMesh']/Properties")
            url = lambda key: fc.url_asset_id((mesh.findtext(f"Content[@name='{key}']/url") or "").encode())
            limbs.append((package, part.findtext("Properties/string[@name='Name']"), url("MeshId"),
                          bool(url("TextureId")),
                          {a.findtext("Properties/string[@name='Name']")
                           for a in part.findall("Item[@class='Attachment']")}))
    return sorted(limbs, key=lambda limb: limb[:2])


def load(asset, server):
    """The mesh file's bytes, or None. Parsed on use: 3000 parsed at once take gigabytes."""
    path = os.path.join(fc.ASSET_CACHE, asset)
    try:
        if not os.path.isfile(path):
            with urllib.request.urlopen(f"{server}/asset/?id={int(asset)}", timeout=60) as response:
                return response.read()  # serve.py has cached it
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def parse(data):
    try:
        return read_mesh(data)
    except Exception as error:  # downloaded data: report it, keep going
        return f"{type(error).__name__}: {error}"[:80]


def quad_mesh(canvas, quads, bleed=1):
    """Vertex: position in the 1024x512 composite (y up), normal, source UV (v down)."""
    vertices, faces = b"", b""
    for n, (target, source) in enumerate(quads):
        corners = [((x / canvas[0]) * 1024, (1 - y / canvas[1]) * 512, u, v)
                   for (x, y), (u, v) in zip(target, source)]
        area = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(corners, corners[1:] + corners[:1]))
        if area < 0:  # counter-clockwise with y up
            corners.reverse()
        cx, cy = (sum(c[i] for c in corners) / 4 for i in (0, 1))
        for x, y, u, v in corners:
            # A pixel of bleed hides the seam that filtering leaves at a face edge.
            x += bleed * 1024 / canvas[0] * (1 if x > cx else -1)
            y += bleed * 512 / canvas[1] * (1 if y > cy else -1)
            vertices += struct.pack("<9f", x, y, 32, 0, 0, 1, min(max(u, 0), 1), min(max(v, 0), 1), 0)
        b = 4 * n
        faces += struct.pack("<6I", b, b + 1, b + 2, b, b + 2, b + 3)
    header = struct.pack("<HBBII", 12, 36, 12, 4 * len(quads), 2 * len(quads))
    return b"version 2.00\n" + header + vertices + faces


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--server", default="http://127.0.0.1:8080", help="a running web/serve.py")
    args = parser.parse_args()

    limbs = package_limbs()
    assets = sorted({limb[2] for limb in limbs if limb[2]})
    with ThreadPoolExecutor(6) as pool:
        data = dict(zip(assets, pool.map(lambda a: load(a, args.server), assets)))
    bare_meshes = {a: parse(data[a]) for a in {limb[2] for limb in limbs if limb[2] and not limb[3]}}
    stock = stock_parts()

    quads, fronts, dropped = {name: [] for name in CANVASES}, [], []
    for name, canvas in CANVASES.items():
        bare = {part: [bare_meshes[a] for a in sorted({limb[2] for limb in limbs if limb[1] == part and not limb[3]})
                       if isinstance(bare_meshes.get(a), tuple)] for part in PARTS[name]}
        targets = rectangles(bare, canvas)
        sources = {}
        for part in PARTS[name]:  # one at a time: stock parts share template space
            sources.update(faces_of_template(part, stock[part]))
        for side in SIDES:  # all parts' caps before any part's sides
            for part in PARTS[name]:
                key = (part, side)
                turns = []
                if key in targets and key in sources:
                    turns = [t for t in (orientation(m, side, targets[key], canvas) for m in bare[part]) if t]
                    turn = orientation(stock[part], side, sources[key], TEMPLATE)
                if not turns or not turn:
                    dropped.append(f"{part} {'+' if side[1] > 0 else '-'}{'XYZ'[side[0]]}")
                    continue
                target = corners(targets[key], Counter(turns).most_common(1)[0][0])
                source = corners(sources[key], turn)
                quads[name].append((target, [(u / TEMPLATE[0], v / TEMPLATE[1]) for u, v in source]))
                if name == "Torso" and side == FRONT:
                    fronts += zip(source, target)

    # The T-shirt covers u .405-.604, v .141-.351 of the template (CompositR15TShirt.mesh);
    # carry that rectangle through the template-to-canvas map of the torso front.
    maps = [affine([(1, s[0], s[1]) for s, _ in fronts], [t[i] for _, t in fronts]) for i in (0, 1)]
    shirt = [(u * TEMPLATE[0], v * TEMPLATE[1]) for u, v in
             ((.405, .141), (.604, .141), (.604, .351), (.405, .351))]
    target = [tuple(c[0] + c[1] * x + c[2] * y for c in maps) for x, y in shirt]
    tshirt = [(target, [(0, 0), (1, 0), (1, 1), (0, 1)])]

    for name, canvas in CANVASES.items():
        with open(os.path.join(FONTS, f"CompositR15{name}.mesh"), "wb") as f:
            f.write(quad_mesh(canvas, quads[name]))
    with open(os.path.join(FONTS, "CompositR15TorsoTShirt.mesh"), "wb") as f:
        f.write(quad_mesh(CANVASES["Torso"], tshirt, bleed=0))

    problems, totals, worst = [], Counter(), Counter()
    for package, part, asset, textured, attachments in limbs:
        kind = "textured" if textured else "untextured"
        totals[kind] += 1
        mesh = parse(data.get(asset) or b"")
        missing = [j for j in JOINTS[part] if j + "RigAttachment" not in attachments]
        if missing:
            problems.append((package, part, "no rig attachment " + ",".join(missing)))
        if not isinstance(mesh, tuple):
            problems.append((package, part, f"mesh {asset or '(none)'} unreadable: {mesh}"))
            continue
        name = CANVAS_OF[part]
        off = uv_off(mesh, CANVASES[name], quads[name])
        worst[kind, min(int(off * 10), 9)] += 1
        # Textured meshes may have their own UVs, so only the totals count them.
        if off > 0.25 and not textured:
            problems.append((package, part, "untextured, over 25% of its UV area is off the layout"))

    packages = {limb[0] for limb in limbs}
    print(f"{len(packages)} packages, {len(limbs)} limbs ({totals['textured']} textured, "
          f"{totals['untextured']} untextured), {len(assets)} meshes")
    print("quads: " + ", ".join(f"{n} {len(q)}" for n, q in quads.items())
          + f"; sides without a shared fit: {', '.join(dropped) or 'none'}")
    for kind in ("untextured", "textured"):
        print(f"{kind} limbs by UV area off the layout, in tenths: "
              + " ".join(str(worst[kind, i]) for i in range(10)))
    print(f"{len(problems)} outliers in {len({p for p, _, _ in problems})} packages")
    grouped = {}
    for package, part, reason in problems:
        grouped.setdefault((package, reason), []).append(part)
    for (package, reason), parts in sorted(grouped.items()):
        print(f"  {package}: {', '.join(parts)}: {reason}")


if __name__ == "__main__":
    main()
