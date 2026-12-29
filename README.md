# Blender to SVG

Exports what the Blender camera sees as a layered SVG with gradient lighting,
and syncs it into an Illustrator document.

- `blender_svg_export/` – the Blender add-on (4.2 or newer)
- `illustrator/Blender_Sync.jsx` – the Illustrator sync script

## Install

**Blender:** zip the *contents* of `blender_svg_export/`, then use
Edit › Preferences › Get Extensions › ⌄ › Install from Disk and pick the zip.

**Illustrator:** put `Blender_Sync.jsx` in
`Applications/Adobe Illustrator …/Presets/en_US/Scripts` and restart, or run it
once with File › Scripts › Other Script…

## Use

1. In Blender, press **N** in the 3D view, open the **SVG Export** tab, choose a
   file and press **Export Camera View**.
2. In Illustrator, run **Blender Sync** and choose the same file.
3. After changing the scene, do both again. The script replaces its own group
   (`BL-Sync`, on the `Blender` layer). Put your own artwork on other layers:
   edits made inside `BL-Sync` are lost on the next sync.

Keep the Illustrator document in **RGB** while working.

## What you get in Illustrator

| Group | Contents |
| --- | --- |
| `BL-Shapes` | Every visible flat surface in its unlit colour, plus the background |
| `BL-Light-<name>` | One group per light, set to Screen. Hide it to turn the light off |
| `BL-Spot-…` (inside a spotlight) | A clipping group: the falloff gradient, with the cone edge gradient set to Multiply above it |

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

- Soft shadows, bounced light, specular highlights and reflections
- Area lights, image textures, world textures
- Volumetric beams and fog, depth of field, motion blur, bloom, grain,
  compositor effects
- Smooth shading: curved models come out faceted and make heavy files
- Contact shading from the world light is averaged to one value per surface

Objects hidden in the viewport (the eye icon) are not exported.

## For the closest match

- Use **Diffuse** for lit shapes and **Emission** for flat, unlit colour.
  Principled works, but its highlights are dropped.
- Set each light's **Radius** to 0, since shadows export with hard edges.
- Keep the world dark or flat.

## Test

`tests/run_test.py` builds a small stage, exports it, renders it with Cycles
(direct light only) and draws the SVG in headless Chromium to compare them.
It needs `bpy`, `numpy`, `pillow` and Node's `playwright`.

```bash
python tests/run_test.py /tmp/svg-test
```

On the test scene the mean difference from the render is about 2 out of 255
(Blender 4.5 LTS and 5.3). The Illustrator script has not yet been run inside
Illustrator.
