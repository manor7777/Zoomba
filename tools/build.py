#!/usr/bin/env python3
"""
Ragdoll Punch - pack builder.

Takes the hand-written packs in ./src, generates everything that has to be
derived from Mojang's vanilla resources, and zips the result into
dist/Ragdoll_Punch.mcaddon (+ one .mcpack per pack).

Generated:
  * animations/ragdollpunch_ragdoll.animation.json   (the ragdoll falls, flips, crashes)
  * entity/*.entity.json                       (vanilla client entities + our animations)
  * models/entity/*.json                       (vanilla geometry + invisible "zr_*" wrapper
                                                bones, so the WHOLE body can tip over)
  * textures/items/super_punch_stick.png, pack icons

Usage:
  python3 tools/build.py --vanilla /path/to/bedrock-samples/resource_pack
  python3 tools/build.py            # shallow-clones Mojang/bedrock-samples into .cache/
"""
import argparse, copy, glob, json, math, os, re, shutil, struct, subprocess, sys, zipfile, zlib

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SRC = os.path.join(ROOT, "src")
BUILD = os.path.join(ROOT, "build")
DIST = os.path.join(ROOT, "dist")
CACHE = os.path.join(ROOT, ".cache")

# Client entities that are not "bodies" (projectiles, vehicles, blocks, bosses with
# multi-part hitboxes...). They are left alone.
SKIP_ENTITY = re.compile(
    r"^(agent|arrow|bed|boat|chest_boat|.*minecart.*|.*fireball.*|snowball|egg|ender_pearl|"
    r"ender_eye|ender_crystal|ender_dragon|experience_bottle|experience_orb|fireworks_rocket|"
    r"fishing_hook|leash_knot|lingering_potion|splash_potion|llama_spit|shulker_bullet|"
    r"thrown_trident|wither_skull.*|.*wind_charge.*|evocation_fang|decorated_pot|skull|"
    r"trial_spawner|tripod_camera|cushion|armor_stand.*|item|falling_block|tnt|lightning_bolt)$"
)

DIRS = ["back", "fwd", "left", "right"]
DIR_BONE = {"back": "zr_back", "fwd": "zr_fwd", "left": "zr_left", "right": "zr_right"}
# rotation axis index + sign that tips the model toward that direction
#   Bedrock bone rot X: + tips the top toward the front (-Z), - toward the back (+Z)
#   Bedrock bone rot Z: + tips the top toward the entity's left (+X), - toward its right
DIR_ROT = {"back": (0, -1), "fwd": (0, +1), "left": (2, +1), "right": (2, -1)}

ANIMS = []  # filled by build_animations: (short_key, long_id)


# --------------------------------------------------------------------------------------
# animation generation
# --------------------------------------------------------------------------------------
def smooth(a, b, t):
    t = max(0.0, min(1.0, (t - a) / (b - a))) if b != a else 1.0
    return t * t * (3 - 2 * t)


def fall_curve(t, T, A, bounce, hold_end, rise_end):
    """0 -> A (accelerating like gravity) -> damped rebound -> hold -> ease back to 0."""
    if t < T:
        return A * (t / T) ** 2
    tau = t - T
    ang = A - bounce * math.exp(-6.5 * tau) * abs(math.sin(15 * tau))
    if t <= hold_end:
        return ang
    return ang * (1 - smooth(hold_end, rise_end, t))


def keyed(fn, length, dt):
    n = int(round(length / dt))
    out = {}
    for i in range(n + 1):
        t = round(i * dt, 3)
        v = fn(t)
        out[("%.3f" % t).rstrip("0").rstrip(".") if t else "0.0"] = [round(x, 2) for x in v]
    return out


ARMS_L = ["leftarm", "leftArm"]
ARMS_R = ["rightarm", "rightArm"]
LEGS_L = ["leftleg", "leftLeg"]
LEGS_R = ["rightleg", "rightLeg"]
QUAD = ["leg0", "leg1", "leg2", "leg3"]
HEAD = ["head"]
TAIL = ["tail"]


SPRAWL_SIGN = 1


def mix(flail, sprawl, e, r):
    return tuple(f * e + sp * r for f, sp in zip(flail, sprawl))


def limb_bones(env, t, whip, rest=lambda t: 0.0):
    """Limp limbs. Early on they flail (env fades 1 -> 0); afterwards they settle into an
    asymmetric sprawl pose (rest fades 1 -> 0 when the body gets back up)."""
    e = env(t)
    r = rest(t) * (1 - e)
    w = 2 * math.pi
    b = {}
    for nm in ARMS_L:
        b[nm] = mix((-70 + 12 * math.sin(w * 2.3 * t), 0, 45 + 14 * math.sin(w * 1.7 * t + 1)), (-120, 0, 24), e, r)
    for nm in ARMS_R:
        b[nm] = mix((-70 + 12 * math.sin(w * 2.1 * t + 2), 0, -45 - 14 * math.sin(w * 1.9 * t)), (-18, 0, -34), e, r)
    for nm in LEGS_L:
        b[nm] = mix((-18 + 8 * math.sin(w * 2.0 * t), 0, 20 + 6 * math.sin(w * 1.5 * t)), (-42, 0, 16), e, r)
    for nm in LEGS_R:
        b[nm] = mix((-12 + 8 * math.sin(w * 2.2 * t + 1), 0, -20 - 6 * math.sin(w * 1.6 * t)), (16, 0, -10), e, r)
    for i, nm in enumerate(QUAD):
        sg = 1 if i % 2 == 0 else -1
        b[nm] = mix((-35 * sg + 10 * math.sin(w * (1.8 + i * 0.2) * t), 0, 18 * sg), (-44 * sg, 0, 16 * sg + 8 * i), e, r)
    for nm in HEAD:
        b[nm] = mix((whip(t), 0, 6 * math.sin(w * 1.4 * t)), (26, 34, -14), 1.0 if e > 0.5 else e, r)
    for nm in TAIL:
        b[nm] = mix((30 * math.sin(w * 2 * t), 25 * math.sin(w * 1.3 * t), 0), (-30, 25, 0), e, r)
    return b


ROOT_LIFT = 2.4  # px: half the body depth, so a body lying on the 'root' bone does not sink into the floor


def tip_bones(d, chan, tip, length, A, T, hold, end):
    """Wrapper channel: rotate the invisible zr_* edge-pivot bone.
    Root channel (players, whose skin geometry we cannot patch): rotate the skeleton's own
    'root' bone about the feet and lift it by half the body depth while it lies down."""
    if chan == "wrap":
        rot = keyed(tip, length, 0.05)
        axis = DIR_ROT[d][0]
        tw = {"back": 26, "fwd": -26, "left": 20, "right": -20}[d]
        twist = {}
        for k, v in rot.items():
            tt = float(k)
            twist[k] = [0, round(tw * min(1.0, abs(v[axis]) / 90.0) * (1 - smooth(hold, end, tt)), 2), 0]
        return {DIR_BONE[d]: {"rotation": rot}, "zr_spin": {"rotation": twist}}
    rot = keyed(tip, length, 0.05)
    axis = DIR_ROT[d][0]
    pos = {}
    for k, v in rot.items():
        pos[k] = [0, round(ROOT_LIFT * min(1.0, abs(v[axis]) / 90.0), 2), 0]
    return {"root": {"rotation": rot, "position": pos}}


def build_hit_anim(style, d, chan="wrap"):
    P = {
        "hit_head": dict(T=0.20, A=90, bounce=7, hold=2.3, end=2.9, whip_amp=-48),
        "hit_body": dict(T=0.30, A=90, bounce=10, hold=2.4, end=3.0, whip_amp=-22),
        "hit_legs": dict(T=0.40, A=90, bounce=14, hold=2.5, end=3.1, whip_amp=+18),
    }[style]
    length = P["end"]
    axis, sign = DIR_ROT[d]

    def env(t):  # limb flail intensity
        return max(0.0, 1.0 - t / 0.9) ** 1.2 * (1 - smooth(P["hold"], P["end"], t) * 0)

    def whip(t):
        k = math.exp(-3.2 * t) * math.sin(11 * t)
        settle = (1 - smooth(P["hold"], P["end"], t))
        return P["whip_amp"] * k + 8 * settle

    def tip(t):
        a = sign * fall_curve(t, P["T"], P["A"], P["bounce"], P["hold"], P["end"])
        r = [0, 0, 0]
        r[axis] = a
        return r

    bones = tip_bones(d, chan, tip, length, P["A"], P["T"], P["hold"], P["end"])
    # per limb keyframes
    samples = {}
    n = int(round(length / 0.05))
    for i in range(n + 1):
        t = round(i * 0.05, 3)
        for nm, v in limb_bones(env, t, whip, lambda x: 1 - smooth(P["hold"], P["end"], x)).items():
            samples.setdefault(nm, {})[("%.3f" % t).rstrip("0").rstrip(".") if t else "0.0"] = [round(x, 2) for x in v]
    for nm, kf in samples.items():
        bones[nm] = {"rotation": kf}
    return {"animation_length": length, "override_previous_animation": True, "bones": bones}


def build_fly_anim(d, chan="wrap"):
    period = 1.8
    axis, sign = DIR_ROT[d]
    w = 2 * math.pi / period
    step = 0.1
    n = int(round(period / step))

    def tumble(t):
        r = [0.0, 0.0, 0.0]
        r[axis] += sign * 720 * (t / period)           # two somersaults per loop
        r[1] += 360 * (t / period)                     # one twist per loop
        other = 2 if axis == 0 else 0
        r[other] += 38 * math.sin(w * t + 0.7)         # wobble
        return [round(x, 2) for x in r]

    bone = "zr_spin" if chan == "wrap" else "root"
    bones = {bone: {"rotation": {("%.1f" % (i * step)): tumble(i * step) for i in range(n + 1)}}}
    samples = {}
    for i in range(n + 1):
        t = round(i * step, 3)
        flail = {}
        for nm in ARMS_L:
            flail[nm] = (-35 + 60 * math.sin(w * t), 0, 30 + 25 * math.sin(w * 2 * t + 1))
        for nm in ARMS_R:
            flail[nm] = (-10 + 55 * math.sin(w * t + 2.2), 0, -30 - 22 * math.sin(w * 2 * t))
        for nm in LEGS_L:
            flail[nm] = (-20 + 40 * math.sin(w * t + 1.3), 0, 14 + 10 * math.sin(w * 2 * t))
        for nm in LEGS_R:
            flail[nm] = (10 + 38 * math.sin(w * t + 3.4), 0, -12 - 10 * math.sin(w * 2 * t + 2))
        for k, nm in enumerate(QUAD):
            sg = 1 if k % 2 == 0 else -1
            flail[nm] = (-30 * sg + 35 * math.sin(w * t + k * 1.1), 0, 12 * sg)
        for nm in HEAD:
            flail[nm] = (22 * math.sin(w * t + 0.4), 30 * math.sin(w * t + 2), 14 * math.sin(w * 2 * t))
        for nm in TAIL:
            flail[nm] = (30 * math.sin(w * t), 20 * math.sin(w * t + 2), 0)
        for nm, v in flail.items():
            samples.setdefault(nm, {})[("%.1f" % t)] = [round(x, 2) for x in v]
    for nm, kf in samples.items():
        bones[nm] = {"rotation": kf}
    return {"loop": True, "animation_length": period, "override_previous_animation": True, "bones": bones}


def build_crash_anim(d, chan="wrap"):
    T, A, bounce, hold, end = 0.14, 90, 34, 3.6, 4.3
    axis, sign = DIR_ROT[d]
    length = end

    def env(t):
        return max(0.0, 1.0 - t / 1.1) ** 1.3

    def whip(t):
        return -55 * math.exp(-2.6 * t) * math.sin(9 * t) + 8 * (1 - smooth(hold, end, t))

    def tip(t):
        # one extra, smaller second bounce on top of the main curve
        a = fall_curve(t, T, A, bounce, hold, end)
        if T + 0.35 < t < hold:
            a -= 9 * math.exp(-9 * (t - T - 0.35)) * abs(math.sin(13 * (t - T - 0.35)))
        r = [0, 0, 0]
        r[axis] = sign * a
        return r

    bones = tip_bones(d, chan, tip, length, A, T, hold, end)
    samples = {}
    for i in range(int(round(length / 0.05)) + 1):
        t = round(i * 0.05, 3)
        for nm, v in limb_bones(env, t, whip, lambda x: 1 - smooth(hold, end, x)).items():
            samples.setdefault(nm, {})[("%.3f" % t).rstrip("0").rstrip(".") if t else "0.0"] = [round(x, 2) for x in v]
    for nm, kf in samples.items():
        bones[nm] = {"rotation": kf}
    return {"animation_length": length, "override_previous_animation": True, "bones": bones}


def build_air_flail():
    """Upright 'running in mid-air' loop for anything that is falling: legs pedal, arms windmill."""
    period = 0.5
    w = 2 * math.pi / period
    step = 0.05
    n = int(round(period / step))
    samples = {}
    for i in range(n + 1):
        t = round(i * step, 3)
        key = "%.2f" % t
        f = {}
        for nm in ARMS_L:
            f[nm] = (-60 + 65 * math.sin(w * t + 3.14), 0, 38 + 14 * math.sin(w * 2 * t))
        for nm in ARMS_R:
            f[nm] = (-60 + 65 * math.sin(w * t), 0, -38 - 14 * math.sin(w * 2 * t + 1))
        for nm in LEGS_L:
            f[nm] = (60 * math.sin(w * t), 0, 12)
        for nm in LEGS_R:
            f[nm] = (60 * math.sin(w * t + 3.14), 0, -12)
        for k, nm in enumerate(QUAD):
            ph = 0 if k % 2 == 0 else 3.14
            if k >= 2:
                ph += 1.6
            f[nm] = (55 * math.sin(w * t + ph), 0, 0)
        for nm in HEAD:
            f[nm] = (12 * math.sin(w * 2 * t), 10 * math.sin(w * t), 0)
        for nm in TAIL:
            f[nm] = (0, 35 * math.sin(w * t), 0)
        for nm, v in f.items():
            samples.setdefault(nm, {})[key] = [round(x, 2) for x in v]
    return {"loop": True, "animation_length": period, "override_previous_animation": True,
            "bones": {nm: {"rotation": kf} for nm, kf in samples.items()}}


def build_animations():
    anims = {}
    ANIMS.clear()
    for style in ("hit_head", "hit_body", "hit_legs"):
        for d in DIRS:
            key = "ragdollpunch_%s_%s" % (style, d)
            long_id = "animation.ragdollpunch.%s_%s" % (style, d)
            anims[long_id] = build_hit_anim(style, d)
            ANIMS.append((key, long_id))
    for d in DIRS:
        for style, fn in (("super_fly", build_fly_anim), ("super_crash", build_crash_anim)):
            key = "ragdollpunch_%s_%s" % (style, d)
            long_id = "animation.ragdollpunch.%s_%s" % (style, d)
            anims[long_id] = fn(d)
            ANIMS.append((key, long_id))
    anims["animation.ragdollpunch.air_flail"] = build_air_flail()
    stop_bones = {}
    for nm in ARMS_L + ARMS_R + LEGS_L + LEGS_R + QUAD + HEAD + TAIL:
        stop_bones[nm] = {"rotation": [0, 0, 0]}
    anims["animation.ragdollpunch.air_stop"] = {"animation_length": 0.1, "override_previous_animation": True, "bones": stop_bones}
    ANIMS.append(("ragdollpunch_air_stop", "animation.ragdollpunch.air_stop"))
    ANIMS.append(("ragdollpunch_air_flail", "animation.ragdollpunch.air_flail"))
    # player ("p_") channel: only fall back / forward, driven through the skeleton's own root bone
    for style in ("hit_head", "hit_body", "hit_legs"):
        for d in ("back", "fwd"):
            anims["animation.ragdollpunch.p_%s_%s" % (style, d)] = build_hit_anim(style, d, "root")
    for d in ("back", "fwd"):
        anims["animation.ragdollpunch.p_super_fly_%s" % d] = build_fly_anim(d, "root")
        anims["animation.ragdollpunch.p_super_crash_%s" % d] = build_crash_anim(d, "root")
    return {"format_version": "1.8.0", "animations": anims}


# --------------------------------------------------------------------------------------
# geometry patching
# --------------------------------------------------------------------------------------
def rot_matrix(rx, ry, rz):
    """Bedrock model rotation (degrees). Verified convention: +X tips the top toward -Z,
    which is a right-handed rotation by the negated angle on every axis."""
    rx, ry, rz = (math.radians(-a) for a in (rx, ry, rz))
    cx, sx, cy, sy, cz, sz = math.cos(rx), math.sin(rx), math.cos(ry), math.sin(ry), math.cos(rz), math.sin(rz)
    Rx = [[1, 0, 0], [0, cx, -sx], [0, sx, cx]]
    Ry = [[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]]
    Rz = [[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]]
    def mm(a, b):
        return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
    return mm(Rz, mm(Ry, Rx))


def rot_about(p, pivot, rot):
    if not rot or not any(rot):
        return p
    M = rot_matrix(*rot)
    r = [p[i] - pivot[i] for i in range(3)]
    return [sum(M[i][k] * r[k] for k in range(3)) + pivot[i] for i in range(3)]


def vec3(v, default=(0, 0, 0)):
    if isinstance(v, (list, tuple)) and len(v) == 3 and all(isinstance(x, (int, float)) for x in v):
        return list(v)
    return list(default)


def geometry_bbox(bones):
    byname = {b.get("name"): b for b in bones}
    lo = [1e9] * 3
    hi = [-1e9] * 3

    def chain(b):
        out = []
        seen = set()
        while b is not None and b.get("name") not in seen:
            seen.add(b.get("name"))
            out.append(b)
            b = byname.get(b.get("parent"))
        return out

    for b in bones:
        cubes = b.get("cubes") or []
        for c in cubes:
            if "origin" not in c or "size" not in c:
                continue
            o, s = vec3(c["origin"]), vec3(c["size"])
            corners = [[o[0] + dx * s[0], o[1] + dy * s[1], o[2] + dz * s[2]] for dx in (0, 1) for dy in (0, 1) for dz in (0, 1)]
            cp = vec3(c.get("pivot"), (0, 0, 0)) if c.get("pivot") else None
            crot = c.get("rotation")
            for p in corners:
                if cp is not None and crot:
                    p = rot_about(p, cp, vec3(crot))
                for bb in chain(b):  # bone rest rotation (bind pose / rotation) up the parent chain
                    rot = bb.get("rotation") or bb.get("bind_pose_rotation")
                    if rot:
                        p = rot_about(p, vec3(bb.get("pivot")), vec3(rot))
                for i in range(3):
                    lo[i] = min(lo[i], p[i])
                    hi[i] = max(hi[i], p[i])
    if lo[0] > hi[0]:
        return [-8, 0, -8, 8, 16, 8]
    lo[1] = max(0.0, min(lo[1], 0.0)) if lo[1] > 0 else lo[1]  # pivot sits on the ground plane
    return [lo[0], 0.0, lo[2], hi[0], hi[1], hi[2]]


def wrapper_bones(bb):
    xmin, _, zmin, xmax, ymax, zmax = bb
    xc, zc, yc = (xmin + xmax) / 2, (zmin + zmax) / 2, ymax / 2
    r = lambda v: round(v, 3)
    return [
        {"name": "zr_back", "pivot": [0, 0, r(zmax)]},
        {"name": "zr_fwd", "parent": "zr_back", "pivot": [0, 0, r(zmin)]},
        {"name": "zr_left", "parent": "zr_fwd", "pivot": [r(xmax), 0, 0]},
        {"name": "zr_right", "parent": "zr_left", "pivot": [r(xmin), 0, 0]},
        {"name": "zr_spin", "parent": "zr_right", "pivot": [r(xc), r(yc), r(zc)]},
    ]


def wrap_geometry_bones(bones):
    """Insert the zr_* chain and re-parent every top-level bone under it."""
    if any(b.get("name") == "zr_spin" for b in bones):
        return bones
    bb = geometry_bbox(bones)
    for b in bones:
        if not b.get("parent"):
            b["parent"] = "zr_spin"
    return wrapper_bones(bb) + bones


def widen_bounds(desc):
    """Lying bodies are wider than standing ones - keep the culling box generous."""
    w, h = desc.get("visible_bounds_width"), desc.get("visible_bounds_height")
    if isinstance(w, (int, float)) and isinstance(h, (int, float)):
        desc["visible_bounds_width"] = max(w, h * 1.3)


def patch_geometry_file(data, wanted_ids):
    """Returns True if anything was patched."""
    changed = False
    if "minecraft:geometry" in data:
        for g in data["minecraft:geometry"]:
            gid = g.get("description", {}).get("identifier")
            if gid in wanted_ids and "bones" in g:
                g["bones"] = wrap_geometry_bones(g["bones"])
                widen_bounds(g["description"])
                changed = True
    for k, g in list(data.items()):
        if isinstance(g, dict) and k.startswith("geometry.") and "bones" in g:
            if k.split(":")[0] in wanted_ids:
                g["bones"] = wrap_geometry_bones(g["bones"])
                widen_bounds(g)
                changed = True
            elif ":" in k:  # derived geometry, e.g. "geometry.a:geometry.b"
                pass
    return changed


# --------------------------------------------------------------------------------------
# resource generation
# --------------------------------------------------------------------------------------
def png(path, w, h, pixels):
    """pixels: list of rows of (r,g,b,a)."""
    raw = b"".join(b"\x00" + b"".join(bytes(p) for p in row) for row in pixels)
    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)) + \
        chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "wb").write(data)


def make_stick_texture(path):
    W = 16
    px = [[(0, 0, 0, 0)] * W for _ in range(W)]
    brown = [(92, 58, 24, 255), (121, 80, 36, 255), (150, 104, 52, 255)]
    # diagonal wooden shaft from bottom-left to the head
    for i in range(2, 14):
        x, y = i, 15 - i
        px[y][x] = brown[1]
        if x + 1 < W:
            px[y][x + 1] = brown[2] if i % 3 else brown[0]
        if y + 1 < W:
            px[y + 1][x] = brown[0]
    # red/yellow hazard wraps
    for i in (5, 8):
        x, y = i, 15 - i
        for dx, dy, c in ((0, 0, (214, 40, 40, 255)), (1, 0, (255, 205, 40, 255)), (0, 1, (255, 205, 40, 255))):
            px[y + dy][x + dx] = c
    # glowing "POW" star at the tip
    star = {(11, 1): 1, (12, 0): 1, (13, 1): 1, (14, 0): 1, (13, 3): 1, (14, 2): 1, (12, 2): 1, (11, 3): 1}
    cx, cy = 12, 2
    for dy in range(-2, 3):
        for dx in range(-2, 3):
            d = abs(dx) + abs(dy)
            if d <= 2 and 0 <= cx + dx < W and 0 <= cy + dy < W:
                px[cy + dy][cx + dx] = [(255, 255, 255, 255), (255, 236, 90, 255), (255, 140, 30, 255)][d]
    png(path, W, W, px)


def make_moon_texture(path):
    """64x64 moon disc (no face): soft grey shading, maria patches, craters, round alpha edge."""
    W = 64
    c = (W - 1) / 2.0
    R = 30.0
    craters = [(22, 24, 6), (41, 20, 4), (34, 40, 7), (18, 42, 3), (46, 36, 3), (28, 14, 3), (44, 47, 4)]
    px = []
    for y in range(W):
        row = []
        for x in range(W):
            d = math.hypot(x - c, y - c)
            if d > R + 1:
                row.append((0, 0, 0, 0))
                continue
            shade = 232 - 34 * (d / R) ** 2
            shade -= 20 * max(0.0, math.sin(x * 0.21 + 1.3) * math.sin(y * 0.17 + 0.4))  # maria
            for cx, cy, cr in craters:
                dd = math.hypot(x - cx, y - cy)
                if dd < cr:
                    shade -= 22 * (1 - dd / cr)
                elif dd < cr + 1.3:
                    shade += 10
            shade = max(90, min(250, shade))
            a = 255 if d <= R else int(255 * max(0.0, (R + 1 - d)))
            row.append((int(shade), int(shade * 0.985), int(shade * 0.95), a))
        px.append(row)
    png(path, W, W, px)


def make_pack_icon(path, accent):
    W = 128
    px = []
    for y in range(W):
        row = []
        for x in range(W):
            t = y / W
            base = (int(24 + 30 * t), int(18 + 14 * t), int(48 + 40 * t), 255)
            row.append(base)
        px.append(row)
    # big burst + diagonal stick
    for y in range(W):
        for x in range(W):
            d = math.hypot(x - 78, y - 46)
            if d < 30:
                k = 1 - d / 30
                px[y][x] = (min(255, int(accent[0] * k + px[y][x][0] * (1 - k))),
                            min(255, int(accent[1] * k + px[y][x][1] * (1 - k))),
                            min(255, int(accent[2] * k + px[y][x][2] * (1 - k))), 255)
            # stick
            if abs((x + y) - 150) < 5 and 20 < x < 110:
                px[y][x] = (150, 104, 52, 255)
    # ragdoll stick figure flying
    def dot(cx, cy, r, c):
        for y in range(max(0, cy - r), min(W, cy + r + 1)):
            for x in range(max(0, cx - r), min(W, cx + r + 1)):
                if (x - cx) ** 2 + (y - cy) ** 2 <= r * r:
                    px[y][x] = c
    def line(x0, y0, x1, y1, c, th=2):
        n = int(max(abs(x1 - x0), abs(y1 - y0)))
        for i in range(n + 1):
            dot(int(x0 + (x1 - x0) * i / n), int(y0 + (y1 - y0) * i / n), th, c)
    c = (240, 240, 245, 255)
    dot(92, 40, 7, c)
    line(86, 48, 70, 72, c)
    line(84, 56, 104, 64, c)
    line(82, 58, 66, 52, c)
    line(70, 72, 84, 92, c)
    line(70, 72, 56, 84, c)
    png(path, W, W, px)


def write_json(path, data, indent=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(data, f, indent=indent, separators=(",", ":") if indent is None else None)


def copytree(src, dst):
    if os.path.isdir(src):
        shutil.copytree(src, dst, dirs_exist_ok=True)


def ensure_vanilla(arg):
    if arg:
        return os.path.abspath(arg)
    repo = os.path.join(CACHE, "bedrock-samples")
    if not os.path.isdir(repo):
        os.makedirs(CACHE, exist_ok=True)
        subprocess.check_call(["git", "clone", "--depth", "1", "--filter=blob:none", "--sparse",
                               "https://github.com/Mojang/bedrock-samples.git", repo])
    subprocess.check_call(["git", "sparse-checkout", "set", "resource_pack/entity", "resource_pack/models/entity"], cwd=repo)
    return os.path.join(repo, "resource_pack")


def build(vanilla):
    if os.path.isdir(BUILD):
        shutil.rmtree(BUILD)
    bp, rp = os.path.join(BUILD, "Ragdoll_Punch_BP"), os.path.join(BUILD, "Ragdoll_Punch_RP")
    copytree(os.path.join(SRC, "BP"), bp)
    copytree(os.path.join(SRC, "RP"), rp)

    # 1. animations
    write_json(os.path.join(rp, "animations", "ragdollpunch_ragdoll.animation.json"), build_animations())

    # 2. client entities
    geo_ids = set()
    n_ent = 0
    for f in sorted(glob.glob(os.path.join(vanilla, "entity", "*.json"))):
        stem = os.path.basename(f).split(".")[0]
        if SKIP_ENTITY.match(stem) or SKIP_ENTITY.match(re.sub(r"_v[0-9]$", "", stem)):
            continue
        try:
            data = json.load(open(f))
        except Exception as e:
            print("  ! skipping %s (%s)" % (os.path.basename(f), e))
            continue
        ce = data.get("minecraft:client_entity")
        if not ce:
            continue
        desc = ce["description"]
        anims = desc.setdefault("animations", {})
        for key, long_id in ANIMS:
            anims[key] = long_id
        if stem.startswith("player"):
            for st_ in ("hit_head", "hit_body", "hit_legs", "super_fly", "super_crash"):
                for d_ in ("back", "fwd"):
                    anims["ragdollpunch_p_%s_%s" % (st_, d_)] = "animation.ragdollpunch.p_%s_%s" % (st_, d_)
        for gid in (desc.get("geometry") or {}).values():
            geo_ids.add(gid)
        write_json(os.path.join(rp, "entity", os.path.basename(f)), data)
        n_ent += 1

    # 3. geometry
    n_geo = 0
    for f in sorted(glob.glob(os.path.join(vanilla, "models", "entity", "*.json"))):
        try:
            data = json.load(open(f))
        except Exception as e:
            print("  ! skipping %s (%s)" % (os.path.basename(f), e))
            continue
        if patch_geometry_file(data, geo_ids):
            write_json(os.path.join(rp, "models", "entity", os.path.basename(f)), data)
            n_geo += 1

    # 4. art
    make_stick_texture(os.path.join(rp, "textures", "items", "super_punch_stick.png"))
    make_moon_texture(os.path.join(rp, "textures", "entity", "ragdollpunch_moon.png"))
    make_pack_icon(os.path.join(rp, "pack_icon.png"), (255, 150, 40))
    make_pack_icon(os.path.join(bp, "pack_icon.png"), (255, 70, 90))
    print("client entities patched: %d   geometry files patched: %d" % (n_ent, n_geo))
    return bp, rp


def zip_dir(zf, folder, arc_root):
    for base, _, files in os.walk(folder):
        for fn in sorted(files):
            full = os.path.join(base, fn)
            zf.write(full, os.path.join(arc_root, os.path.relpath(full, folder)))


def package(bp, rp):
    os.makedirs(DIST, exist_ok=True)
    for old in glob.glob(os.path.join(DIST, "*")):
        os.remove(old)
    addon = os.path.join(DIST, "Ragdoll_Punch.mcaddon")
    with zipfile.ZipFile(addon, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        zip_dir(z, bp, "Ragdoll_Punch_BP")
        zip_dir(z, rp, "Ragdoll_Punch_RP")
    for name, folder in (("Ragdoll_Punch_BP.mcpack", bp), ("Ragdoll_Punch_RP.mcpack", rp)):
        with zipfile.ZipFile(os.path.join(DIST, name), "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
            zip_dir(z, folder, "")
    print("wrote", addon, "(%.1f KB)" % (os.path.getsize(addon) / 1024))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--vanilla", help="path to bedrock-samples/resource_pack")
    a = ap.parse_args()
    v = ensure_vanilla(a.vanilla)
    bp, rp = build(v)
    package(bp, rp)
