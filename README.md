# wan2gp-vault (Media Vault)

A fast SQLite FTS5-indexed gallery plugin for [Wan2GP / WanGP-2](https://github.com/deepbeepmeep/Wan2GP) built as a native **Plugin Web App** (`/vault/`).

## Features

- **Fast browsing & search:** Incremental background scanner, SQLite + FTS5 full-text search across prompts, negative/alt prompts, seeds, models, LoRAs, tags, notes, and filenames, plus persistent WebP disk thumbnails.
- **Full media support:** Images (`.jpg`, `.jpeg`, `.png`, `.webp`), video (`.mp4`, `.mov`, `.mkv`, `.webm`, `.avi`), and audio (`.wav`, `.mp3`, `.flac`, `.ogg`, `.m4a`, `.aac`), including WanGP's embedded `.wav` RIFF `json` chunks and sidecar `.json` files.
- **Resizable uncropped Inspector:** Draggable splitter (saved in `localStorage`, double-click resets to `500px`), contain-fit previews, persistent volume/mute, persistent **Loop On/Off** toggle, **autoplay on clip advance**, and `‹ 1f` / `1f ›` frame stepping.
- **On-demand hover preview:** Muted `1.5×` looping `<video>` overlay after a 120 ms dwell with a thin progress bar; torn down immediately on `mouseleave`.
- **Frame extraction:** Save full-resolution PNG frames next to the source video (auto-indexed, non-overwriting), copy to clipboard, or download directly via `ffmpeg`.
- **Selective reuse in WanGP:** One-click **Send All to Generator**, **Prompt Only**, or **Send Selected Fields** (Prompt, Alt/Negative, Seed, Model, LoRAs + Multipliers, Size/Length/FPS, Steps/CFG/Temp, Custom Settings).
- **Safe curation & cleanup:** Inline rename (`F2`) moving matching sidecar `.json` files, Windows Recycle Bin delete (`SHFileOperationW`), hover-reveal multi-select checkboxes (`Shift`-range + frozen Inspector), A/B compare diff modal, ratings, pins, tags, notes, and custom external folders + workspaces toggle.

## Installation

Zero extra Python packages are required beyond WanGP-2's built-in dependencies (`fastapi`, `starlette`, `pydantic`, `Pillow`, `mutagen`, `ffmpeg`, `sqlite3`, `gradio`).

### From WanGP UI (recommended)
1. Open **Apps & PlugIn Manager** (`Alt+P`) in WanGP-2.
2. Under **Install from URL**, paste:
   ```text
   https://github.com/Pavlo4242/wan2gp-vault
   ```
3. Click **Download and Install from URL**, then restart WanGP-2.

### Manual copy
1. Copy this folder to `<WanGP>/app/plugins/wan2gp-vault/` (skip `.vault_cache/` and `__pycache__/`).
2. Enable **Media Vault** under **Apps & PlugIn Manager → Available Locally**, then restart WanGP-2.

## Keyboard Shortcuts

| Key | Action |
| --- | --- |
| `/` | Focus search |
| `↑` `↓` `←` `→` | Previous / next item (autoplays media) |
| `Space` | Play / pause video |
| `C` | Copy prompt |
| `S` | Copy seed |
| `Enter` | Send all settings to generator |
| `F2` | Rename current file |
| `1`–`5` | Set star rating (press again to clear) |
| `Del` | Move selected (or active) file(s) to Recycle Bin |
| `Esc` | Close modal or clear multi-selection |
