# Ragdoll Punch — Minecraft Bedrock add-on

Ragdoll physics for **every mob and every player**, plus a **Super Punch Stick** with a live cinematic camera.

**Install:** open `dist/Ragdoll_Punch.mcaddon` on the device running Minecraft (it imports both packs). Create or edit a world and enable **both** packs under Add-ons. No experiments or Beta APIs needed (uses the stable `@minecraft/server 2.0.0` module). Built against vanilla resources for **Bedrock 1.26.60**.

## What it does
- **Any hit ragdolls the victim.** The whole body tips over in the direction the hit came from, relative to where the victim is facing (falls back, forward, left or right).
  - **Head hit:** fast fall, head whips back.
  - **Torso hit:** folds over.
  - **Leg hit:** legs swept, body pops up and over.
  - Hit height comes from the attacker's actual aim (or the arrow's position), not a guess.
  - Knock-back is boosted, limbs flail, victim is stunned while lying down, and there is a thud and dust on landing.
- **Air flail:** anything that falls pedals its legs until it lands (`/scriptevent ragdollpunch:set flail off` to disable).
- **Moon prop (opt-in):** `/scriptevent ragdollpunch:set moon on` puts a giant moon behind the flying body in the cutscene.
- **Super Punch Stick** (`/give @s ragdollpunch:super_punch_stick`, in the Creative inventory under Equipment, or craft it in survival).
  - Freeze-frame hit-stop with a close-up camera and screen shake.
  - Huge launch, tumbling flip while airborne, wall slams (extra damage + rebound), crash landing with two bounces.
  - **Live cutscene:** close-up → chase cam → low-angle landing shot → fade out. The victim also gets it if they are a player.
- Works on players, hostile/passive mobs, villagers, etc. Skipped on purpose: armor stands, dragon, wither (multi-part / boss hitboxes), killing blows (vanilla death animation stays).

### Recipe (crafting table)
```
 G S G      G = gunpowder
   B        S = slime block
   B        B = blaze rod
```

## Commands (op / cheats)
```
/scriptevent ragdollpunch:test hit          ragdoll yourself (no friend needed)
/scriptevent ragdollpunch:test super        super-punch yourself
/scriptevent ragdollpunch:test anim back|fwd|left|right   play just the fall animation on yourself (visual-only test)
/scriptevent ragdollpunch:set enabled off
/scriptevent ragdollpunch:set cutscene off
/scriptevent ragdollpunch:set strength 2    0.2 - 4, scales knock-back
/scriptevent ragdollpunch:set superdamage 0 bonus damage of the stick
/scriptevent ragdollpunch:set slam off      wall slams stop hurting
/scriptevent ragdollpunch:set mirror on     flip left/right falls if they look mirrored
```

## How it works
- `src/BP/scripts/main.js` — physics/state machine (hit zones, knock-back, ground bounce, wall slam, camera director).
- `tools/build.py` — generates the visuals. Minecraft cannot rotate an entity's whole model from script, so the builder:
  1. patches every vanilla client entity to know the 20 ragdoll animations,
  2. patches every referenced vanilla geometry with 5 invisible `zr_*` pivot bones (back/front/left/right edge + spin centre) and parents the model under them, so the full body can tip over a ground edge or flip around its centre,
  3. writes the animations, the stick texture and pack icons, and zips the add-on.
- Rebuild against your own game version: `python3 tools/build.py` (clones Mojang/bedrock-samples) or `--vanilla <bedrock-samples>/resource_pack`.

## Known limits (please read)
- **Not yet tested in a running game** — it was built and checked headlessly (type-checked against the 2.0.0 API, state machine run against a mock). Expect to tune.
- Persona / marketplace skins ship their own geometry, so those players get knock-back, camera and limb flail but not the whole-body tip.
- The patched vanilla files are a snapshot; after a big Minecraft update, rebuild so models are not stale.
- Left/right falls assume Bedrock's +X = entity-left; if you see them mirrored, `/scriptevent ragdollpunch:set mirror on`.
- Visual rig overrides vanilla `entity/` and `models/entity/` files; other resource packs that touch them will conflict depending on pack order.
