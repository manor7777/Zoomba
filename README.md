# Tiny Tonics (Minecraft Bedrock add-on)

- **Potion of Youth** (`tonics:baby_potion`): half size, **40 HP (20 hearts)** (topped up on drinking), slower walk speed (0.08 vs 0.1),
  higher jump (hidden Jump Boost II), a nappy over the hips, crawl on all fours, crouch to sit.
  Hands you a **Baby Bottle**, a **Rattle** and a **Sour Sweet** once per conversion (drinking Youth again while a baby gives nothing extra).
- **Potion of Growth** (`tonics:growth_potion`): back to normal size/health/speed, clears all status effects,
  stops crying, and removes all baby items (Bottle, Rattle, Sour Sweet, Pacifier, including a worn pacifier).
- **Baby Bottle** (`tonics:baby_bottle`): drinkable snack that returns itself. **Rattle** (`tonics:rattle`): right-click to shake.
- **Crying:** a baby randomly starts crying (about once every 4 minutes on average) and then **keeps crying until a pacifier is worn**.
  Once soothed, the random timer is live again whenever no pacifier is in. **Sour Sweet** (`tonics:sour_sweet`) starts a cry instantly.
  **Pacifier** (`tonics:pacifier`) is a head-slot wearable: while it's in, no crying at all. Dying resets you to calm.

Recipes (crafting table, shapeless): Youth = glass bottle + sugar + golden carrot; Growth = glass bottle + bone meal + golden apple;
Sour Sweet = sugar + sweet berries; Pacifier = slime ball + honeycomb. Or `/give @s tonics:<name>`.

Build: `python3 build.py --bump` -> `dist/Tiny_Tonics_v<version>.mcaddon` (open it on the iPad to import).
The version lives in `VERSION`; the build script stamps it into both manifests, the visible pack names and the filename.
Pack UUIDs never change, so a higher version is an upgrade of the same pack, not a new one.

Where things live:
- Baby/normal stats and the synced `tonics:baby` flag: `Tiny_Tonics_BP/entities/player.json` (groups `tonics:baby` / `tonics:normal`).
- Crying odds/length, jump height, which items are given/removed: constants at the top of `Tiny_Tonics_BP/scripts/main.js`.
- Poses (tweak numbers here if crawl/sit looks off): `Tiny_Tonics_RP/animations/tonics.animation.json`.
- Nappy: `Tiny_Tonics_RP/models/entity/tonics_diaper.geo.json` + `textures/entity/tonics_diaper.png`.

Both `player.json` and `player.entity.json` are Mojang's vanilla definitions (bedrock-samples, subject to the Minecraft EULA) plus Tiny Tonics additions.
- Pacifier look: `Tiny_Tonics_RP/attachables/pacifier.json` + `models/entity/tonics_pacifier.geo.json`; tear drop: `particles/tonics_tear.particle.json`.
