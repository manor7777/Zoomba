// @ts-check
// ---------------------------------------------------------------------------------------
//  RAGDOLL PUNCH  -  behavior script
//
//  * Every hit on any living entity (players included) becomes a ragdoll: the knock-back
//    is boosted, and a whole-body fall animation is played in the direction the hit came
//    from.  Head hits whip the head back, leg hits sweep the legs, torso hits just fold.
//  * The Super Punch Stick (ragdollpunch:super_punch_stick) is the dramatic version: freeze-frame
//    hit-stop, huge launch, tumbling flight, wall slams, crash landing with bounces and a
//    live cinematic camera for the puncher (and the victim, if it is a player).
//
//  Tweak at runtime with   /scriptevent ragdollpunch:set <key> <value>
//      enabled on|off    cutscene on|off    strength 0.2..4    mirror on|off
//      superdamage 0..40    slam on|off
//  Try it on yourself with /scriptevent ragdollpunch:test hit|super
// ---------------------------------------------------------------------------------------
import { world, system, EasingType, InputPermissionCategory } from "@minecraft/server";

const STICK_ID = "ragdollpunch:super_punch_stick";

const cfg = {
  enabled: true,
  cutscene: true,
  strength: 1.0,
  mirror: false, // flip left/right falls if they ever look mirrored on your build
  superDamage: 0, // bonus damage is always non-lethal; 0 = pure knock-around
  moon: false, // giant moon prop in the cutscene - opt in with /scriptevent ragdollpunch:set moon on
  flail: true, // legs/arms flail while anything falls
  slam: false, // wall slams hurt (never lethal) during a super punch
};

const HIT_TICKS = 58; // how long a normal ragdoll lasts
const HOLD_TICKS = 6; // super punch freeze-frame
const SUPER_H = 0.6; // super punch horizontal launch
const SUPER_V = 5.0; // straight up toward the moon // super punch vertical launch
const CRASH_TICKS = 88;

const SKIP_TYPES = new Set(["ragdollpunch:moon", "minecraft:armor_stand", "minecraft:ender_dragon", "minecraft:wither"]);
// things that fly on their own: no air-flail for them
const FLYERS = new Set(["minecraft:bat", "minecraft:bee", "minecraft:parrot", "minecraft:phantom", "minecraft:ghast", "minecraft:happy_ghast", "minecraft:blaze", "minecraft:vex", "minecraft:allay", "minecraft:breeze", "minecraft:copper_golem"]);
const CAUSES = new Set(["entityAttack", "projectile", "entityExplosion", "blockExplosion", "maceSmash", "sonicBoom"]);

/** @typedef {{x:number,y:number,z:number}} V3 */
/** @typedef {{x:number,z:number}} V2 */

/**
 * @typedef {Object} State
 * @property {import("@minecraft/server").Entity} entity
 * @property {"hit"|"super"} kind
 * @property {"hold"|"fly"|"crash"|"lying"} phase
 * @property {number} start
 * @property {number} end
 * @property {number} ignoreUntil
 * @property {V2} d  direction of travel (unit, horizontal)
 * @property {string} dirName  back|fwd|left|right (relative to the victim)
 * @property {V3} anchor
 * @property {number} flyStart
 * @property {number} crashStart
 * @property {number} lastSpeedH
 * @property {number} lastVy
 * @property {boolean} air
 * @property {number} bounces
 * @property {import("@minecraft/server").Entity|undefined} attacker
 */

/** @type {Map<string, State>} */
const states = new Map();

// ------------------------------------------------------------------------- helpers ----
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const f2 = (n) => Math.round(n * 100) / 100;

/** @param {V3} a @param {V3} b @returns {V2|null} */
function horizDir(a, b) {
  const dx = b.x - a.x;
  const dz = b.z - a.z;
  const l = Math.hypot(dx, dz);
  return l < 1e-4 ? null : { x: dx / l, z: dz / l };
}

function randomDir() {
  const a = Math.random() * Math.PI * 2;
  return { x: Math.cos(a), z: Math.sin(a) };
}

/** @param {any} e */
function alive(e) {
  try {
    if (!e || !e.isValid) return false;
    const hp = e.getComponent("minecraft:health");
    return !hp || hp.currentValue > 0;
  } catch {
    return false;
  }
}

/** @param {any} p */
function isPlayer(p) {
  return !!p && p.typeId === "minecraft:player";
}

/** Item currently in a player's main hand. @param {any} player */
function heldItemId(player) {
  try {
    const inv = player.getComponent("minecraft:inventory");
    return inv?.container?.getItem(player.selectedSlotIndex)?.typeId;
  } catch {
    return undefined;
  }
}

/**
 * Knock-back that works on mobs and players and across API revisions.
 * @param {any} e @param {V2} d @param {number} h @param {number} v
 */
function knock(e, d, h, v) {
  if (!isPlayer(e)) {
    // impulse ignores knock-back resistance, so iron golems, wardens etc. fly too
    try {
      e.applyImpulse({ x: d.x * h, y: v, z: d.z * h });
      return;
    } catch {}
  }
  try {
    e.applyKnockback({ x: d.x * h, z: d.z * h }, v);
  } catch {
    try {
      e.applyKnockback(d.x, d.z, h, v);
    } catch {}
  }
}

/** Damage that can never kill. @param {any} e @param {number} amount @param {any} opts */
function softDamage(e, amount, opts) {
  try {
    const hp = e.getComponent("minecraft:health");
    const safe = Math.min(amount, (hp ? hp.currentValue : 2) - 1);
    if (safe > 0) e.applyDamage(safe, opts);
  } catch {}
}

/** @param {any} e @param {number} ticks */
function stun(e, ticks) {
  try {
    e.addEffect("slowness", ticks, { amplifier: 6, showParticles: false });
  } catch {}
}

let lastPlayErr = -999;
/** @param {any} e @param {string} anim */
function play(e, anim) {
  try {
    e.playAnimation(anim, { blendOutTime: 0.12 });
  } catch (err1) {
    try {
      e.runCommand(`playanimation @s ${anim} none 0.12`);
    } catch (err2) {
      if (system.currentTick - lastPlayErr > 100) {
        lastPlayErr = system.currentTick;
        world.sendMessage(`§c[RagdollPunch] could not play ${anim} on ${e.typeId}: ${err1} / ${err2}`);
      }
    }
  }
}

/** @param {any} dim @param {V3} loc @param {string} name */
function particle(dim, loc, name) {
  try {
    dim.spawnParticle(name, loc);
  } catch {}
}

/** @param {any} dim @param {V3} loc @param {string} id @param {number} vol @param {number} pitch */
function sound(dim, loc, id, vol = 1, pitch = 1) {
  try {
    dim.playSound(id, loc, { volume: vol, pitch });
  } catch {}
}

/** @param {any} dim @param {V3} loc @param {number} strength */
function shake(dim, loc, strength) {
  try {
    for (const p of dim.getPlayers({ location: loc, maxDistance: 24 })) {
      try {
        p.runCommand(`camerashake add @s ${strength} 0.45 positional`);
      } catch {}
    }
  } catch {}
}

/** Animation id for this entity (players use the root-bone channel). */
function aid(/** @type {any} */ e, /** @type {string} */ style, /** @type {string} */ dir) {
  return `animation.ragdollpunch.${isPlayer(e) ? "p_" : ""}${style}_${dir}`;
}

/** Which way does the body fall, relative to where the victim is looking? */
function pickDir(/** @type {any} */ e, /** @type {V2} */ d) {
  const yaw = (e.getRotation().y * Math.PI) / 180;
  const fx = -Math.sin(yaw);
  const fz = Math.cos(yaw);
  const fwd = d.x * fx + d.z * fz; // >0: flying the way it looks -> falls on its face
  const left = d.x * fz - d.z * fx; // >0: flying toward its left
  if (isPlayer(e)) return fwd < 0 ? "back" : "fwd"; // players tip through the skeleton's root bone: back/forward only
  if (Math.abs(fwd) * 1.15 >= Math.abs(left)) return fwd < 0 ? "back" : "fwd";
  const goesLeft = left > 0;
  return goesLeft !== cfg.mirror ? "left" : "right";
}

/** Where on the body was it hit? Returns eye height and relative height (1 = eye level). */
function hitZone(/** @type {any} */ victim, /** @type {any} */ attacker, /** @type {any} */ proj) {
  const base = victim.location.y;
  const eye = Math.max(0.3, victim.getHeadLocation().y - base);
  let y = eye * 0.6;
  try {
    if (proj && proj.isValid) {
      y = proj.location.y - base;
    } else if (attacker) {
      y = attacker.getHeadLocation().y - base;
      const hits = attacker.getEntitiesFromViewDirection({ maxDistance: 8 });
      const h = hits.find((/** @type {any} */ x) => x.entity.id === victim.id);
      if (h) {
        const hd = attacker.getHeadLocation();
        const vd = attacker.getViewDirection();
        y = hd.y + vd.y * h.distance - base;
      }
    }
  } catch {}
  const rel = y / eye;
  return rel >= 0.85 ? "head" : rel < 0.42 ? "legs" : "body";
}

// --------------------------------------------------------------------- hit handling ----
world.afterEvents.entityHurt.subscribe((ev) => {
  try {
    onHurt(ev);
  } catch (err) {
    console.warn("[RagdollPunch] hurt handler: " + err);
  }
});

function onHurt(/** @type {import("@minecraft/server").EntityHurtAfterEvent} */ ev) {
  if (!cfg.enabled) return;
  const victim = ev.hurtEntity;
  if (!victim || !victim.isValid || SKIP_TYPES.has(victim.typeId)) return;
  const src = ev.damageSource;
  if (!CAUSES.has(src.cause)) return;
  const now = system.currentTick;
  const cur = states.get(victim.id);
  if (cur && (now < cur.ignoreUntil || cur.kind === "super" || now - cur.start < 8)) return;
  if (!alive(victim)) return; // killing blows keep the vanilla death animation

  const attacker = src.damagingEntity;
  const proj = src.damagingProjectile;

  /** @type {V2|null} */
  let d = null;
  if (proj && proj.isValid) {
    const pv = proj.getVelocity();
    const l = Math.hypot(pv.x, pv.z);
    if (l > 0.05) d = { x: pv.x / l, z: pv.z / l };
  }
  if (!d && attacker && attacker.isValid) d = horizDir(attacker.location, victim.location);
  if (!d) d = randomDir();

  const superPunch = isPlayer(attacker) && src.cause === "entityAttack" && heldItemId(attacker) === STICK_ID;
  if (superPunch) startSuper(victim, attacker, d);
  else startHit(victim, attacker, proj, d, ev.damage);
}

/**
 * @param {any} victim @param {any} attacker @param {any} proj @param {V2} d @param {number} damage
 */
function startHit(victim, attacker, proj, d, damage) {
  const now = system.currentTick;
  const zone = hitZone(victim, attacker, proj);
  const dirName = pickDir(victim, d);
  const P = { head: [0.95, 0.4], body: [0.75, 0.3], legs: [0.55, 0.55] }[zone];
  const mult = clamp(0.8 + damage * 0.05, 0.8, 1.7) * cfg.strength;
  /** @type {State} */
  const st = baseState(victim, "hit", d, dirName, attacker);
  st.phase = "lying";
  st.end = now + HIT_TICKS;
  st.ignoreUntil = now + 1;
  states.set(victim.id, st);
  system.run(() => {
    if (!alive(victim)) return;
    knock(victim, d, P[0] * mult, P[1] * mult);
    play(victim, aid(victim, `hit_${zone}`, dirName));
    stun(victim, HIT_TICKS - 2);
  });
}

/** @returns {State} */
function baseState(/** @type {any} */ victim, /** @type {"hit"|"super"} */ kind, /** @type {V2} */ d, /** @type {string} */ dirName, /** @type {any} */ attacker) {
  const now = system.currentTick;
  return {
    entity: victim,
    kind,
    phase: "hold",
    start: now,
    end: now + 200,
    ignoreUntil: 0,
    d,
    dirName,
    anchor: { ...victim.location },
    flyStart: 0,
    crashStart: 0,
    lastSpeedH: 0,
    lastVy: 0,
    air: false,
    bounces: 2,
    attacker,
  };
}

// -------------------------------------------------------------------- super punch -----
/** @param {any} victim @param {any} attacker @param {V2} d */
function startSuper(victim, attacker, d) {
  const now = system.currentTick;
  const dirName = pickDir(victim, d);
  const st = baseState(victim, "super", d, dirName, attacker);
  st.phase = "hold";
  st.ignoreUntil = now + 3;
  states.set(victim.id, st);

  const dim = victim.dimension;
  const eye = Math.max(0.3, victim.getHeadLocation().y - victim.location.y);
  const mid = { x: victim.location.x, y: victim.location.y + eye * 0.6, z: victim.location.z };
  particle(dim, mid, "minecraft:huge_explosion_emitter");
  particle(dim, mid, "minecraft:critical_hit_emitter");
  sound(dim, mid, "random.explode", 0.9, 1.5);
  sound(dim, mid, "mace.heavy_smash_ground", 1, 1);
  sound(dim, mid, "random.anvil_land", 0.6, 0.7);
  shake(dim, mid, 0.55);

  if (cfg.cutscene) {
    if (isPlayer(attacker)) startCutscene(attacker, victim, d, mid);
    if (isPlayer(victim) && victim.id !== attacker.id) startCutscene(victim, victim, d, mid);
  }
  if (cfg.superDamage > 0) {
    softDamage(victim, cfg.superDamage, { cause: /** @type {any} */ ("entityAttack"), damagingEntity: attacker });
  }
}

/** @param {string} id @param {State} st */
function endState(id, st) {
  states.delete(id);
}

function launch(/** @type {State} */ st) {
  const e = st.entity;
  st.phase = "fly";
  st.flyStart = system.currentTick;
  st.air = false;
  knock(e, st.d, SUPER_H * cfg.strength, SUPER_V * Math.sqrt(cfg.strength));
  stun(e, 600);
  try {
    e.addEffect("resistance", 600, { amplifier: 4, showParticles: false });
  } catch {}
  play(e, aid(e, "super_fly", st.dirName));
  sound(e.dimension, e.location, "mob.enderdragon.flap", 0.8, 1.6);
}

function crash(/** @type {State} */ st, /** @type {number} */ now) {
  const e = st.entity;
  st.phase = "crash";
  st.crashStart = now;
  st.end = now + CRASH_TICKS;
  st.air = false;
  st.bounces = 2;
  play(e, aid(e, "super_crash", st.dirName));
  const impact = clamp(-st.lastVy, 0.2, 1.6);
  const bounceV = clamp(impact * 0.5, 0.18, 0.75);
  const skid = clamp(st.lastSpeedH * 0.5, 0.15, 0.8);
  knock(e, st.d, skid, bounceV);
  groundImpact(e, 1.0 + impact);
  stun(e, CRASH_TICKS + 4);
  try {
    e.addEffect("resistance", CRASH_TICKS + 20, { amplifier: 4, showParticles: false });
  } catch {}
}

function groundImpact(/** @type {any} */ e, /** @type {number} */ power) {
  const dim = e.dimension;
  const loc = e.location;
  particle(dim, loc, "minecraft:large_explosion");
  particle(dim, { x: loc.x, y: loc.y + 0.2, z: loc.z }, "minecraft:critical_hit_emitter");
  sound(dim, loc, "mace.smash_ground", clamp(power * 0.6, 0.4, 1.2), 0.9);
  sound(dim, loc, "random.anvil_land", clamp(power * 0.4, 0.3, 0.8), 0.6);
  shake(dim, loc, clamp(power * 0.3, 0.2, 0.7));
}

function wallSlam(/** @type {State} */ st, /** @type {number} */ speedLost) {
  const e = st.entity;
  const loc = e.location;
  const dim = e.dimension;
  const mid = { x: loc.x, y: loc.y + 0.9, z: loc.z };
  particle(dim, mid, "minecraft:large_explosion");
  sound(dim, mid, "mace.heavy_smash_ground", 1, 1.15);
  shake(dim, mid, 0.6);
  // rebound off the wall
  knock(e, { x: -st.d.x, z: -st.d.z }, 0.3, 0.2);
  if (cfg.slam) {
    st.ignoreUntil = system.currentTick + 3;
    softDamage(e, clamp(speedLost * 5, 1, 6), { cause: /** @type {any} */ ("contact") });
  }
}

/** Is there a block within `dist` blocks straight below the entity? */
function groundWithin(/** @type {any} */ e, /** @type {number} */ dist) {
  try {
    const hit = e.dimension.getBlockFromRay(e.location, { x: 0, y: -1, z: 0 }, { maxDistance: dist, includeLiquidBlocks: true });
    return !!hit;
  } catch {
    return false;
  }
}

function stepState(/** @type {number} */ now, /** @type {State} */ st) {
  const e = st.entity;

  if (st.kind === "hit") {
    if (!e.isOnGround) st.air = true;
    else if (st.air && now - st.start > 4) {
      st.air = false;
      particle(e.dimension, e.location, "minecraft:critical_hit_emitter");
      sound(e.dimension, e.location, "random.anvil_land", 0.25, 1.6);
    }
    if (now >= st.end) endState(e.id, st);
    return;
  }

  // ------ super punch state machine
  if (st.phase === "hold") {
    try {
      e.clearVelocity();
    } catch {}
    if (now - st.start >= HOLD_TICKS) launch(st);
    return;
  }

  const v = e.getVelocity();
  const speedH = Math.hypot(v.x, v.z);

  if (st.phase === "fly") {
    const t = now - st.flyStart;
    if (t % 2 === 0) particle(e.dimension, { x: e.location.x, y: e.location.y + 0.8, z: e.location.z }, "minecraft:critical_hit_emitter");
    if (t > 2 && st.lastSpeedH > 0.55 && speedH < st.lastSpeedH * 0.4) wallSlam(st, st.lastSpeedH - speedH);
    const nearGround = t > 12 && v.y < -0.1 && groundWithin(e, 2.2);
    if ((e.isOnGround && t > 10) || nearGround || t > 560) crash(st, now);
  } else if (st.phase === "crash") {
    if (!e.isOnGround) st.air = true;
    else if (st.air && st.bounces > 0 && st.lastVy < -0.25 && now - st.crashStart > 3) {
      st.bounces--;
      st.air = false;
      knock(e, st.d, 0.12, clamp(-st.lastVy * 0.4, 0.12, 0.4));
      groundImpact(e, 0.6);
    }
    if (now >= st.end) endState(e.id, st);
  }
  st.lastSpeedH = speedH;
  st.lastVy = v.y;
}

system.runInterval(() => {
  const now = system.currentTick;
  for (const [id, st] of states) {
    if (!alive(st.entity)) {
      states.delete(id);
      continue;
    }
    try {
      stepState(now, st);
    } catch (err) {
      console.warn("[RagdollPunch] tick: " + err);
      states.delete(id);
    }
  }
  stepCutscenes(now);
  checkAirborne();
  if (now % 3 === 0) scanFalling();
}, 1);

// ---------------------------------------------------------------- air flail (any fall) ----
// Anything that is falling - jumped off a cliff, punched off a ledge, launched - pedals its
// legs and windmills its arms until it lands.  We start the loop when a fall is detected and
// play an "air_stop" frame on touchdown.
/** @type {Map<string, any>} */
const airborne = new Map();

function checkAirborne() {
  for (const [id, e] of airborne) {
    if (!e.isValid) {
      airborne.delete(id);
    } else if (states.has(id)) {
      airborne.delete(id); // a ragdoll animation has taken over
    } else if (e.isOnGround || e.isInWater || e.isClimbing) {
      airborne.delete(id);
      play(e, "animation.ragdollpunch.air_stop");
    }
  }
}

function scanFalling() {
  if (!cfg.enabled || !cfg.flail) return;
  for (const player of world.getAllPlayers()) {
    let near;
    try {
      near = player.dimension.getEntities({ location: player.location, maxDistance: 48 });
    } catch {
      continue;
    }
    for (const e of near) {
      try {
        if (!e.isValid || airborne.has(e.id) || states.has(e.id)) continue;
        if (SKIP_TYPES.has(e.typeId) || FLYERS.has(e.typeId)) continue;
        if (e.isOnGround || e.isInWater || e.isClimbing) continue;
        if (isPlayer(e) && /** @type {any} */ (e).isGliding) continue;
        if (!e.getComponent("minecraft:health")) continue;
        if (e.getVelocity().y > -0.35) continue;
        airborne.set(e.id, e);
        play(e, "animation.ragdollpunch.air_flail");
      } catch {}
    }
  }
}

// ------------------------------------------------------------------------ cutscene ----
/**
 * @typedef {Object} Cut
 * @property {any} player
 * @property {any} victim
 * @property {V2} d
 * @property {number} start
 * @property {V3} impact
 * @property {V3|null} land
 * @property {number} landAt
 * @property {number} lastCam
 * @property {any} moon
 * @property {number} moonFails
 */
/** @type {Map<string, Cut>} */
const cuts = new Map();

const lerpOpts = (/** @type {number} */ t, type = EasingType.InOutSine) => ({ easeTime: t, easeType: type });

let lastCamErr = -999;
function cam(/** @type {any} */ player, /** @type {V3} */ pos, /** @type {V3} */ face, /** @type {number} */ ease, type = EasingType.InOutSine) {
  try {
    const opts = { location: pos, facingLocation: face };
    if (ease > 0) /** @type {any} */ (opts).easeOptions = lerpOpts(ease, type);
    player.camera.setCamera("minecraft:free", opts);
  } catch (err) {
    if (system.currentTick - lastCamErr > 100) {
      lastCamErr = system.currentTick;
      world.sendMessage(`§c[RagdollPunch] camera API failed (${err}); trying /camera command`);
    }
    try {
      const e = ease > 0 ? `ease ${ease} linear ` : "";
      player.runCommand(`camera @s set minecraft:free ${e}pos ${f2(pos.x)} ${f2(pos.y)} ${f2(pos.z)} facing ${f2(face.x)} ${f2(face.y)} ${f2(face.z)}`);
    } catch {}
  }
}

function setInput(/** @type {any} */ player, /** @type {boolean} */ on) {
  try {
    player.inputPermissions.setPermissionCategory(InputPermissionCategory.Movement, on);
  } catch {}
}

// ---- the moon prop: a giant moon disc parked behind the flying body, facing the camera
function removeMoon(/** @type {Cut} */ c) {
  try {
    if (c.moon && c.moon.isValid) c.moon.remove();
  } catch {}
  c.moon = null;
}

function updateMoon(/** @type {Cut} */ c, /** @type {V3} */ camPos, /** @type {V3} */ tgt) {
  if (c.moonFails > 5) return;
  const dx = tgt.x - camPos.x;
  const dy = tgt.y - camPos.y;
  const dz = tgt.z - camPos.z;
  const l = Math.hypot(dx, dy, dz) || 1;
  const mp = { x: tgt.x + (dx / l) * 45, y: Math.min(tgt.y + (dy / l) * 45 + 8, 315), z: tgt.z + (dz / l) * 45 };
  try {
    if (!c.moon || !c.moon.isValid) c.moon = c.victim.dimension.spawnEntity("ragdollpunch:moon", mp);
    c.moon.teleport(mp, { facingLocation: camPos });
  } catch {
    c.moonFails++;
  }
}

function startCutscene(/** @type {any} */ player, /** @type {any} */ victim, /** @type {V2} */ d, /** @type {V3} */ impact) {
  const old = cuts.get(player.id);
  if (!old) setInput(player, false);
  const side = { x: -d.z, z: d.x };
  const pos = { x: impact.x + side.x * 3.4, y: impact.y + 0.35, z: impact.z + side.z * 3.4 };
  cam(player, pos, impact, 0.08, EasingType.OutCubic); // quick push-in on the contact point
  cuts.set(player.id, { player, victim, d, start: system.currentTick, impact, land: null, landAt: 0, lastCam: 0, moon: null, moonFails: 0 });
}

function finishCutscene(/** @type {string} */ id) {
  const c = cuts.get(id);
  if (!c) return;
  cuts.delete(id);
  removeMoon(c);
  const p = c.player;
  system.runTimeout(() => {
    try {
      p.camera.clear();
    } catch {}
    setInput(p, true);
  }, 1);
}

function stepCutscenes(/** @type {number} */ now) {
  for (const [id, c] of cuts) {
    const p = c.player;
    if (!p.isValid) {
      removeMoon(c);
      cuts.delete(id);
      continue;
    }
    const t = now - c.start;
    const st = c.victim.isValid ? states.get(c.victim.id) : undefined;
    const vloc = c.victim.isValid ? c.victim.location : c.land ?? c.impact;
    const side = { x: -c.d.z, z: c.d.x };

    if (t > 170 || (!st && t > HOLD_TICKS + 4 && !c.land)) {
      finishCutscene(id);
      continue;
    }
    if (t < HOLD_TICKS) continue; // freeze-frame close-up

    if (st && st.phase === "fly") {
      // chase cam: behind-and-beside the flying body, looking at it
      if (now - c.lastCam >= 2) {
        c.lastCam = now;
        const tgt = { x: vloc.x, y: vloc.y + 1, z: vloc.z };
        const far = 7 + clamp((tgt.y - c.impact.y) * 0.12, 0, 30);
        const pos = { x: tgt.x - c.d.x * far + side.x * 3.2, y: tgt.y - Math.min(far * 0.5, 12) + 1.6, z: tgt.z - c.d.z * far + side.z * 3.2 };
        cam(p, pos, tgt, t === HOLD_TICKS ? 0.18 : 0.3, EasingType.Linear);
        if (cfg.moon && tgt.y - c.impact.y > 30) updateMoon(c, pos, tgt);
      }
    } else if (st && st.phase === "crash") {
      if (!c.land) {
        c.land = { ...vloc };
        c.landAt = now;
        const pos = { x: vloc.x + side.x * 4.5 - c.d.x * 1.5, y: vloc.y + 0.7, z: vloc.z + side.z * 4.5 - c.d.z * 1.5 };
        cam(p, pos, { x: vloc.x, y: vloc.y + 0.4, z: vloc.z }, 0.18, EasingType.OutQuad); // low-angle landing shot
      }
      if (now - c.landAt > 34) finishCutscene(id);
    } else if (!st && c.land) {
      finishCutscene(id);
    }
  }
}

// restore anything a crash/reload could have left behind
function resetPlayer(/** @type {any} */ p) {
  setInput(p, true);
  try {
    if (!cuts.has(p.id)) p.camera.clear();
  } catch {}
}
world.afterEvents.playerSpawn.subscribe((ev) => resetPlayer(ev.player));
system.run(() => {
  for (const p of world.getAllPlayers()) resetPlayer(p);
  // clear any moon left behind by a crash / reload
  for (const id of ["overworld", "nether", "the_end"]) {
    try {
      for (const m of world.getDimension(id).getEntities({ type: "ragdollpunch:moon" })) m.remove();
    } catch {}
  }
});

// ------------------------------------------------------------------- chat commands ----
const onoff = (/** @type {string} */ s) => ["on", "true", "1", "yes"].includes(s.toLowerCase());

system.afterEvents.scriptEventReceive.subscribe((ev) => {
  const say = (/** @type {string} */ m) => {
    const src = /** @type {any} */ (ev.sourceEntity);
    if (src && src.sendMessage) src.sendMessage("§6[RagdollPunch]§r " + m);
    else world.sendMessage("§6[RagdollPunch]§r " + m);
  };
  const [a, b] = ev.message.trim().split(/\s+/);

  if (ev.id === "ragdollpunch:set") {
    switch ((a ?? "").toLowerCase()) {
      case "enabled": cfg.enabled = onoff(b ?? ""); break;
      case "cutscene": cfg.cutscene = onoff(b ?? ""); break;
      case "mirror": cfg.mirror = onoff(b ?? ""); break;
      case "slam": cfg.slam = onoff(b ?? ""); break;
      case "flail": cfg.flail = onoff(b ?? ""); break;
      case "moon": cfg.moon = onoff(b ?? ""); break;
      case "strength": cfg.strength = clamp(parseFloat(b ?? "1") || 1, 0.2, 4); break;
      case "superdamage": cfg.superDamage = clamp(parseFloat(b ?? "6") || 0, 0, 40); break;
      default:
        say("keys: enabled, cutscene, mirror, slam, flail, moon, strength, superdamage");
        return;
    }
    say(`enabled=${cfg.enabled} cutscene=${cfg.cutscene} mirror=${cfg.mirror} slam=${cfg.slam} strength=${f2(cfg.strength)} superdamage=${cfg.superDamage}`);
  } else if (ev.id === "ragdollpunch:test") {
    const src = /** @type {any} */ (ev.sourceEntity);
    if (!src || !src.isValid) return say("run this as a player/entity: /execute as @s run scriptevent ragdollpunch:test hit");
    const yaw = (src.getRotation().y * Math.PI) / 180;
    const d = { x: Math.sin(yaw), z: -Math.cos(yaw) }; // as if punched from the front
    if (a === "anim") {
      play(src, aid(src, "hit_body", (isPlayer(src) && b !== "fwd") ? "back" : (b ?? "back")));
      return say("played hit_body_" + (b ?? "back") + " on you");
    }
    if (a === "super") startSuper(src, src, d);
    else startHit(src, undefined, undefined, d, 4);
  }
}, { namespaces: ["ragdollpunch"] });

console.warn("[RagdollPunch] ragdoll script loaded");
