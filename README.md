# Kawaii Monitor ✿

An anime-styled system monitor for CachyOS (and any Arch-based distro), built with Python, PySide6 (Qt 6) and psutil.

It shows:

- **CPU**: usage ring, per-thread bars, temperature, clock speed, load average, 60-second history
- **GPU**: usage, temperature, VRAM, power draw. NVIDIA uses `nvidia-smi`; AMD (amdgpu) and Intel use sysfs.
- **Main drive** (`/`) and **secondary drive**: how full each is, read and write speed, history
- **Memory**: RAM in use, available and cached memory, swap (marked as zram, which CachyOS uses by default), the app using the most memory, and a RAM/swap history graph
- **Network**: download and upload speed, interface, IP, data used this session, 90-second graph
- **Mascot panel**: host, kernel and uptime, plus a mascot who reacts to what your PC is doing (heat, heavy load, downloads, full disks). Click her for encouragement.

## Install

```bash
cd kawaii-monitor
chmod +x install.sh
./install.sh
```

The installer adds the pacman packages `pyside6`, `python-psutil`, `pciutils` and `qt6-imageformats` (for the smooth-edged WebP dance), copies the app to `~/.local/share/kawaii-monitor`, and creates a `kawaii-monitor` command and an app-menu entry.

To try it without installing: `sudo pacman -S pyside6 python-psutil`, then `python3 kawaii_monitor.py`.

To uninstall: `./install.sh --uninstall`

## Configure

On first launch the app creates `~/.config/kawaii-monitor/config.json`. You can also open it with right-click → *Open config file*.

| Key | Meaning |
|---|---|
| `mascot_name` | Name shown on the mascot card (default "Mimi") |
| `mascot_image` | Path to your own PNG. Leave empty to use the bundled one. |
| `main_mount` | Mount point of the main drive (default `/`) |
| `secondary_mount` | For example `/mnt/games` or `/run/media/you/Data`. Leave empty to auto-detect the largest mount on a different physical disk. |
| `network_interface` | For example `enp5s0` or `wlan0`. Leave empty to follow the default route. |
| `mascot_folder` | Optional folder of mood images (see *Animated mascot* below) |
| `dance` | `"always"` (default), `"active"` (only while gaming, busy, downloading or clicked) or `"off"`. Also toggled from the right-click menu. |
| `mascot_effects` | Particle effects such as Zzz, music notes and hearts (`true` / `false`) |
| `refresh_ms` | Update interval (default 1000) |
| `theme` | `"light"` (white & pink, default) or `"dark"` (night sky) |
| `petals` | Falling sakura petals in the background (`true` / `false`) |
| `always_on_top` | Keep the window above others |
| `temp_warn_c` / `temp_hot_c` | Temperatures (°C) at which the gauges turn orange or red and the mascot panics |

The right-click menu also toggles *Always on top* and *Sakura petals* while the app is running.

## Mascot image tips

The bundled `assets/mascot.png` is a head-and-shoulders crop of the original picture with a transparent background. The panel is small and roughly square, so a bust reads much better there than a full-body shot.

To use a different picture:

1. **Crop to a bust portrait**, head and shoulders, about 4:3 or square. Full-body art gets very small in the panel.
2. **Remove the background** so the pink glow behind the mascot shows through. GIMP: *Layer → Transparency → Add Alpha Channel*, then *Fuzzy Select* the background and delete it. Krita and remove.bg work as well. Save as **PNG**.
3. **Fade the bottom edge** with a soft eraser or a transparency gradient so the crop doesn't end in a hard line.
4. **Size**: around 400–800 px wide is plenty.
5. Set `"mascot_image": "/path/to/your.png"` in the config, or replace `~/.local/share/kawaii-monitor/assets/mascot.png`.

## Writing her dialogue

Everything she says lives in `~/.config/kawaii-monitor/dialog.json`, which is created the first time you launch the app. Right-click the app and choose **Edit dialogue** to open it. After saving, choose **Reload dialogue** to apply your changes without restarting.

Each category is a list of lines, and she picks one at random. To add a line, put it in quotes and separate it from the others with commas:

```json
"click": [
  "Hehe, that tickles!",
  "It's {time}. Have you eaten yet?",
  "{name} is cheering for you!"
],
```

| Category | When she says it |
|---|---|
| `greeting` | when the app starts |
| `idle` | normal use (a new line every ~12 seconds) |
| `sleepy` | PC idle for a while (when dancing isn't set to "always") |
| `click` | you click her |
| `annoyed_first`, `annoyed` | the 4th quick click, then the ones after it |
| `angry_first`, `sulking` | the 7th quick click, then clicks while she sulks |
| `calming_down`, `forgive` | while she cools off |
| `cpu_hot`, `gpu_hot`, `cpu_warm` | temperature warnings |
| `drive_full`, `memory_full` | storage and memory warnings |
| `swapping` | memory above 80% and swap more than half full |
| `gaming`, `cpu_busy`, `downloading`, `uploading`, `disk_writing` | heavy activity |

**Placeholders** that fill in automatically: `{name}`, `{cpu}`, `{cpu_temp}`, `{gpu}`, `{gpu_temp}`, `{mem}`, `{swap}`, `{top_app}`, `{uptime}`, `{time}`, `{host}`. Drive and network lines can also use `{drive}`, `{percent}` and `{speed}`. A misspelled placeholder appears as you typed it, so it's easy to spot.

If you delete a category or leave it empty, she uses her built-in lines for it. If the file has a mistake that stops it loading, such as a missing comma or quotation mark, she uses all her built-in lines and prints the error in the terminal. To start over, delete `dialog.json` and a fresh copy is created on the next launch.

## Animated mascot

The bundled mascot is a dancing chibi. While she dances, the app plays `assets/dance.webp` (or `dance.gif` if WebP support isn't installed). When she stops, for an alert, worry or with dancing turned off, she cross-fades to a still pose (`assets/still.png`) and uses the code-driven motions and effects below. The dance speeds up a little when your CPU is busy.

**Using your own dance animation:** set `"mascot_dance": "/path/to/dance.gif"` (GIF or WebP, transparent background). If you also set your own `mascot_image`, use a still frame from the same animation so the cross-fade lines up. If the particle effects appear in the wrong place, set `"mascot_head_box": [0.25, 0.0, 0.75, 0.42]`. Those numbers are fractions of the image: left, top, right and bottom of her head.

**Switching back to the earlier mascot:** set `"mascot_image": "~/.local/share/kawaii-monitor/assets/mascot_full.png"` for full-body (code-driven dance) or `.../assets/mascot.png` for the head-and-shoulders version.

The mascot is animated by code: she breathes, sways and bobs. She hops when you click her, and she shakes when there's an alert. Particle effects appear depending on her mood:

| Mood | When | Effect |
|---|---|---|
| `happy` | normal use | an occasional sparkle |
| `sleepy` | PC idle for 30+ seconds | floating "Z"s, slow sway |
| `gaming` | GPU above 90% | music notes, bouncing |
| `busy` | CPU above 85%, heavy disk writes | sweat drops |
| `excited` | big downloads or uploads | sparkles, bouncing |
| `worried` | CPU getting warm | sweat drops |
| `panic` | overheating, a drive almost full, memory almost full | pulsing red "!", fast sweat drops, shaking |
| `love` | you click her | hearts and a hop |
| `annoyed` | too many clicks | anger mark, trembling, steam puffs |
| `angry` | way too many clicks | turns her back, red glow, lots of steam |

### Don't poke her too much

Clicking her a few times makes her happy. If you keep clicking quickly, she gets **annoyed** from the 4th click: she stops dancing, an anger mark appears, she trembles and puffs steam. From the 7th click she gets **angry**: she turns her back on you, steams and sulks, and further clicks only get "Hmph." She calms down by herself once you stop, in roughly 15–25 seconds depending on how much you annoyed her, and then forgives you. Alerts about your system still take priority over her sulking.

### Mood images (optional)

You can give her a different picture for each mood. Make a folder, put images in it named after the moods, and set `"mascot_folder": "~/Pictures/mimi"` in the config:

```
~/Pictures/mimi/
  happy.png
  sleepy.png
  gaming.gif      <- animated GIF or WebP works too
  worried.png
  panic.png
  love.png
  annoyed.png
  angry.png
```

Every image is optional. A missing mood uses the closest one available: `panic` falls back to `worried`, `gaming` to `excited` and then `happy`, `love` to `happy`. If nothing fits, it uses the main mascot image. When her mood changes, the old image cross-fades into the new one.

To make the switches look smooth, keep **the same framing, size and pose** in every image and change only the expression or small details. Animated **WebP** needs the `qt6-imageformats` package (`sudo pacman -S qt6-imageformats`). GIF works without it.

## Troubleshooting

- **No CPU temperature**: AMD uses `k10temp` and Intel uses `coretemp`; both load automatically on most systems. Run `sensors` (package `lm_sensors`) to check.
- **No NVIDIA stats**: make sure `nvidia-smi` works in a terminal (package `nvidia-utils`).
- **Intel GPU usage**: older Intel iGPUs don't report how busy they are, so the app estimates load from the current clock compared with the maximum clock.
- **Secondary drive says "not found"**: the drive isn't mounted, or auto-detect picked the wrong one. Set `secondary_mount` in the config.
- **Wayland window icon**: the app-menu entry provides it. Launch from the menu rather than the terminal.
- **"Top app" seems too high**: it adds up every process an app runs (a browser can run dozens), and some of that memory is shared between them, so treat it as an estimate.
- `python3 sensors.py` prints raw readings in the terminal, which helps with debugging.
