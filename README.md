# Blender to SVG

Exports what the Blender camera sees as a layered SVG with gradient lighting,
and syncs it into an Illustrator document.

- `blender_svg_export/` – the Blender add-on (4.2 or newer)
- `illustrator/Blender_Sync.jsx` – the Illustrator sync script

## Install

**Blender:** zip the *contents* of `blender_svg_export/`, then use
Edit › Preferences › Get Extensions › ⌄ › Install from Disk and pick the zip.

**Illustrator:** run `Blender_Sync.jsx` with File › Scripts › Other Script…, or
put it in Illustrator's `Presets/en_US/Scripts` folder and restart (on Windows,
under `C:\Program Files\Adobe\Adobe Illustrator …`).

## Updates

In Blender, turn on Preferences › System › Network › **Allow Online Access**.

Then **Update from GitHub** (in the SVG Export tab or the add-on preferences)
downloads the latest version; restart Blender to finish. Blender also checks at
startup and shows "An update is available" in the tab. The newest
`Blender_Sync.jsx` is saved next to your exported SVG.

Updates come from `main`, or whichever branch is named in the preferences. A
token is only needed if the repository is made private again.

## Use

1. In Blender, press **N** in the 3D view and open the **SVG Export** tab.
2. Choose a file and the **Lighting**. The panel lists what will be written:

   | Lighting | Writes (for `camera_view.svg`) | Shows |
   | --- | --- | --- |
   | Direct | `camera_view.svg` | Only light straight from the lamps |
   | Bounced | `camera_view_bounced.svg` | Also light reflected between surfaces |
   | Both | the two files above | |

3. In Illustrator, run **Blender Sync** and choose a file. The direct version
   goes on the `Blender` layer and the bounced one on `Blender Bounced`; syncing
   one hides the other.
4. After changing the scene, do both again. The script replaces its own group
   (`BL-Sync`). Put your own artwork on other layers: edits made inside
   `BL-Sync` are lost on the next sync.

Bounced renders a small image first with the scene's own render engine, so
Blender pauses while it works and you get as much bounce as your rendered view
shows. Your render settings are put back afterwards.

Keep the Illustrator document in **RGB** while working.

## What you get in Illustrator

| Group | Contents |
| --- | --- |
| `BL-Shapes` | Every visible flat surface in its unlit colour, plus the background |
| `BL-Light-<name>` | One group per light, set to Screen. Hide it to turn the light off |
| `BL-Spot-…` (inside a spotlight) | A clipping group: the falloff gradient, with the cone edge gradient set to Multiply above it |
| `BL-Light-Bounced`, `BL-Light-Bounced_detail` | Bounced version only, set to Screen. Lower their opacity for less bounce |

Shadows are cut out of the light shapes, with hard edges.

## What is reproduced

| Scene feature | In the SVG |
| --- | --- |
| Point, spot and sun lights | Gradients; strength, colour, cone and blend are read from the light |
| Diffuse, Emission and Principled materials | Base colour and emission |
| View transform (AgX, Standard…) and exposure | Applied to all colours |
| Perspective and orthographic cameras, lens shift | Yes |
| Text, curves, modifiers, instances | Yes, as their evaluated meshes |

## What is not (yet)

- Soft shadows, specular highlights and reflections
- Bounced light is approximated with a few gradients per surface (one flat or
  simple fill on small facets), so fine contact shading is softened
- Area lights, image textures, world textures
- Volumetric beams and fog, depth of field, motion blur, bloom, grain,
  compositor effects
- Smooth shading: curved models come out faceted, as many small paths
- Contact shading from the world light is averaged to one value per surface

Objects hidden in the viewport (the eye icon) are not exported.

## For the closest match

- Use **Diffuse** for lit shapes and **Emission** for flat, unlit colour.
  Principled works, but its highlights are dropped.
- Set each light's **Radius** to 0, since shadows export with hard edges.
- Keep the world dark or flat.
- In EEVEE, turn on **Raytracing** (Render properties), or there is no bounced
  light to copy. EEVEE's softer bounce also converts more faithfully than
  Cycles', which can show faint rings across large walls.

## Test

`tests/run_test.py` exports two scenes (a small stage, and a monkey head in a
corner) both ways, renders them with Cycles, draws each SVG in headless
Chromium and fails if a picture differs too much.
It needs `bpy`, `numpy`, `pillow` and Node's `playwright`.

```bash
python tests/run_test.py /tmp/svg-test
```

`tests/test_updater.py` checks the updater against a local stand-in for GitHub.

On both scenes, either way, the mean difference from the render is a few levels
out of 255.
The Illustrator script has not yet been checked inside Illustrator.
