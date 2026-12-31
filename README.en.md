<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/branding/zjcs-auto-logo-dark.webp" />
    <source media="(prefers-color-scheme: light)" srcset="assets/branding/zjcs-auto-logo.webp" />
    <img src="assets/branding/zjcs-auto-logo.webp" alt="ZJCS Auto logo" width="132" decoding="async" />
  </picture>
</p>

<p align="center"><strong>English</strong> | <a href="./README.md">中文</a></p>

<h1 align="center">ZJCS Auto (<code>zjcs-auto</code>)</h1>

<p align="center"><strong>Native Apple Silicon zero-Token world exploration, Star-Sea cruise clearing, and safe daily automation for <em>Legend of Wand &amp; Sword</em> (杖剑传说).</strong></p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/branding/zjcs-auto-overview-dark.webp" />
    <source media="(prefers-color-scheme: light)" srcset="assets/branding/zjcs-auto-overview.webp" />
    <img src="assets/branding/zjcs-auto-overview.webp" alt="ZJCS Auto zero-Token exploration architecture" width="100%" decoding="async" loading="lazy" />
  </picture>
</p>

## Key Capabilities

- **Zero-Token Real-World Exploration Engine ([`world_explorer.py`](world_explorer.py))**
  - Pure local OpenCV + MaaFramework OCR state machine with zero cloud LLM vision token cost.
  - **Minimap Reachable-Corridor BFS & Multi-Biome Adaptation**: Adapts across grassland, water, level-suppressed gray realms, and Star-Sea biomes while decaying revisited corridors and rejecting false-positive tree POIs.
  - **Automated Story, Picture-Book & Puzzle Progression**: Advances dialogue bubbles, multi-choice prompts, multi-page picture books, spotlight guides, and common statue puzzles automatically.
  - **Locked-Border Backoff & Quest Crosshair Radar**: Blacklists level-locked neighboring zone borders to finish unlocked connected regions first, reading the bottom-left quest radar to sweep remaining 3%–8% targets.
  - **Stamina Anti-Glitch & Pipe Anti-Ping-Pong**: Multi-frame stamina drop verification prevents HUD occlusion false stops, with separate surface/underground pipe cooldowns.
- **One-Command Star-Sea Cruise (`--star-cruise`)**: Sweeps fast-clearable suppressed realms, voyage logs, gifts, and 100/100 milestone chests before entering live map exploration through the spatial rift.
- **Zero-Gem Non-Destructive Progression ([`auto_upgrade.py`](auto_upgrade.py))**: Gold-only shop purchases and orange-gear-protected upgrades with hard blocks against premium currency or cash packs.
- **Unattended Campaign Runner (`--campaign`)**: Chains safe zero-cost daily XP collection with multi-wave world exploration and stops cleanly on true combat walls, lock boundaries, or real low stamina.
- **Optional LAN 8B GUI-VLM Stuck Rescue ([`local_vlm_rescue.py`](local_vlm_rescue.py))**: Hybrid fast-path design that calls an optional LAN OpenAI-compatible 8B mobile GUI VLM (such as `GUI-Owl-1.5-8B-Instruct`) only on 4 bounded stuck states, with deterministic spend/tap safety gates and automatic fail-open fallback when offline.

## Setup & Upstream Assets

> This repository tracks lightweight Python orchestration and pipelines only; image templates and OCR model weights come from upstream `MaaZjcs` releases and stay untracked.

1. Download a portable release (e.g., `v1.05`) from [long098sdo/MaaZjcs Releases](https://github.com/long098sdo/MaaZjcs/releases) and copy `resource/base/image/` and `resource/base/model/` into `maazjcs/resource/base/`.
2. Create a `720x1280` Android Virtual Device (`zjcs-720p-api35` / `emulator-5554`), install `com.leiting.zjcs`, and sign in.
3. Install Python dependencies with `uv`:
   ```zsh
   uv sync
   ```

## Quick Start

```zsh
# 1. Boot the 720p Apple Silicon AVD and inspect live HUD stats
./start_avd.sh
uv run python zjcs_cli.py --status
uv run python zjcs_cli.py --read-stats --go-home

# 2. Sweep Star-Sea cruise realms + rewards, or run real-world BFS exploration
uv run python zjcs_cli.py --star-cruise
uv run python zjcs_cli.py --world --world-steps 90 --world-minutes 8

# 3. Recommended: unattended zero-Token campaign (+ optional LAN 8B VLM stuck rescue)
uv run python zjcs_cli.py --campaign
uv run python zjcs_cli.py --campaign --campaign-skip-daily --campaign-waves 4 --local-vlm-rescue

# 4. Zero-spend safe daily routine (no gems, no gacha, no gear dismantle)
uv run python zjcs_cli.py --preset safe-daily --continue-on-error --timeout 180
```

## Safety Redlines

1. **Zero Real-Money Purchases**: Every automation branch and modal interceptor strictly blocks top-ups, passes, and cash bundles.
2. **Explicit `--allow-spend` Gate**: Resource-consuming tasks (`Store`, `Material`, `Equipment`, etc.) are blocked unless `--allow-spend` is passed explicitly.
3. **Legendary Gear Protection**: `Equipment` injects `pipeline_override` to skip `ChooseOrangeEquipment` so orange/legendary items are never dismantled.
4. **Gacha Protection**: Banner pulls default to `0` to preserve gems and tickets.

See [`docs/PLAYBOOK.md`](docs/PLAYBOOK.md) ([`docs/README.md`](docs/README.md) index & [`docs/ITERATION_HISTORY.md`](docs/ITERATION_HISTORY.md) milestone log) for the operational playbook and upstream [long098sdo/MaaZjcs](https://github.com/long098sdo/MaaZjcs) (MIT) & [MaaFramework](https://github.com/MaaXYZ/MaaFramework) credits.
