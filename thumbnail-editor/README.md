# GD Thumbnail Editor

A browser editor for making Geometry Dash YouTube thumbnails from the game's own sprites: spikes, blocks, orbs, portals, icons, backgrounds, grounds and the Pusab font.

![10x Bigger example](examples/10x-bigger.png)

## No game files in this repo

This repo contains **no Geometry Dash assets**. The editor reads the sprites straight from **your own copy of the game** while it runs in your browser. Nothing is uploaded anywhere. Anyone using it needs Geometry Dash installed.

## How to use

1. Download `index.html` (or clone the repo) and open it in Chrome, Edge or Opera GX.
2. Click **Choose Resources folder** and pick your GD Resources folder:
   `C:\Program Files (x86)\Steam\steamapps\common\Geometry Dash\Resources`
3. If the browser asks to "upload" the files, accept. They only get read inside the page.

**Tip:** Browsers won't remember folders inside Program Files. If you copy the `Resources` folder somewhere like `Documents` and use **"pick the copy here"** on the start screen, the editor can reconnect to it next time.

## What's in it

- **Objects:** every sprite in the game sheets, searchable and grouped by category, with recoloring, detail colors and the real in-game glow.
- **Icons:** cube, ship, ball, UFO, wave, swing and jetpack, with any ID and colors. Big icons are sharpened so they stay crisp when scaled up.
- **Scene:** GD backgrounds and grounds with color, vignette, saturation and contrast.
- **Add:** Pusab text, your own images (or paste with Ctrl+V), light rays, arrows and wave trails.
- **Effects:** outline and glow on anything.
- **Repeat:** make a row of copies in one click (spike rows, block walls).
- **Export:** 1280×720 PNG. Save and open `.gdthumb.json` project files.

## Shortcuts

| Action | Keys |
|---|---|
| Move / scale / rotate | drag · corner handles · top dot (Shift snaps rotation) |
| Duplicate | Ctrl+D, or Alt+drag |
| Select all | Ctrl+A |
| Add to selection | Ctrl+click (canvas or layers) |
| Select a range of layers | Shift+click in the layers list |
| Nudge | Arrow keys (Shift = 10px) |
| Layer down / up | `[` / `]` |
| Flip | H |
| Delete | Delete |
| Undo / redo | Ctrl+Z / Ctrl+Y |
| Save project | Ctrl+S |

## Examples

Open these with **Open project**:

- `examples/10x-bigger.gdthumb.json`
- `examples/10x-bigger-wave.gdthumb.json`

Not supported yet: robot and spider icons, which the game builds from several animated parts.

Fan-made tool. Geometry Dash and its assets belong to RobTop Games.
