# Blender to SVG

Exports what the Blender camera sees as a layered SVG, with the lighting as
gradients or as solid fills, and syncs it into an Illustrator document.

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
2. Choose a file, the **Lighting** and the **Fill**. The panel lists what will
   be written:

   | Lighting | Writes (for `camera_view.svg`) | Shows |
   | --- | --- | --- |
   | Direct | `camera_view.svg` | Only light straight from the lamps |
   | Bounced | `camera_view_bounced.svg` | Also light reflected between surfaces |
   | Both | the two files above | |

   | Fill | Gives |
   | --- | --- |
   | Gradients | Light fading across each shape, as in the render |
   | Solid | One flat colour for each light on each shape: the average, with hard edges. Files end in `_solid.svg` |

3. In Illustrator, run **Blender Sync** and choose a file. Each version gets its
   own layer (`Blender`, `Blender Bounced`, `Blender Solid`, `Blender Bounced
   Solid`); syncing one hides the others.
4. After changing the scene, do both again. The script replaces its own group
   (`BL-Sync`). Put your own artwork on other layers: edits made inside
   `BL-Sync` are lost on the next sync.

Bounced renders a small image first with the scene's own render engine, so
Blender pauses while it works and you get as much bounce as your rendered view
shows. Your render settings are put back afterwards.

Keep the Illustrator document in **RGB** while working.

## What you get in Illustrator

Your flat colours are at the bottom, and the light lies over them. Recolour a
shape and the light still falls on it.

| Group | Contents |
| --- | --- |
| `BL-Shapes` | Every visible surface in its paint colour, plus the background. A smooth-shaded object is one shape |
| `BL-Picture` | With **Trace textures**: the detail of textures and pictures as shapes, in up to **Colours** shades per object, in Normal mode. Hide it for flat colours |
| `BL-Shading` | All the lighting, set to Multiply. Hide it to see the unlit artwork |
| `BL-Unlit` (inside `BL-Shading`) | How dark each surface is where no lamp reaches |
| `BL-Light-<name>` | One group per light, set to Screen. Hide it to turn the light off |
| `BL-Spot-…` (inside a spotlight) | A clipping group: the falloff gradient, with the cone edge gradient set to Multiply above it |
| `BL-Form-…` (on smooth-shaded objects) | Where one gradient cannot follow the form: nested flat bands (`BL-Band-…`) that wrap around it, clipped to the object |
| `BL-Light-Bounced`, `BL-Light-Bounced_detail` | Bounced version only, set to Screen. Lower their opacity for less bounce |
| `BL-Bounce-…` (inside `BL-Light-Bounced`) | The bounce on one rounded or rough object: a fill, a gradient, or soft nested bands |

Shadows are cut out of the light shapes, with hard edges.

A shape shows its own paint colour where the frame is most brightly lit.
Multiply cannot brighten, so anything lit brighter than that is slightly dulled.
If the file opens pale and washed out, `BL-Shading` has lost its blend mode:
run the Sync script, or set it to Multiply.

**Paint underneath** (on by default) gives the stack above. Untick it for the
older arrangement, saved to an `_ontop` file: dark shapes at the bottom, the
`BL-Light` groups adding the colour and brightness, and traced textures on top
as `BL-Texture-Darken` (Multiply) and `BL-Texture-Lighten` (Color Dodge). It
can follow highlights a little more closely, but recolouring a shape there
means recolouring its light shapes too.

With **Solid** fill, a soft spotlight edge becomes a hard one, placed halfway
across the soft rim, and a smooth object splits into a lit side and a shadow
side.

**Smooth and flat shading** follow the model's setting in Blender (Shade Smooth,
Shade Auto Smooth, Shade Flat). Flat-shaded models export as facets; smooth ones
as a single outline filled with gradients.

## What is reproduced

| Scene feature | In the SVG |
| --- | --- |
| Point, spot and sun lights | Gradients; strength, colour, cone and blend are read from the light |
| Diffuse, Emission and Principled materials | Base colour and emission |
| Image textures, vertex colours, mixes, node groups | One flat colour per shape: the average of what the camera sees of it |
| View transform (AgX, Standard…) and exposure | Applied to all colours |
| Perspective and orthographic cameras, lens shift | Yes |
| Smooth shading | Yes, as gradients; simple forms match closely |
| Text, curves, modifiers, instances | Yes, as their evaluated meshes |
| Alpha and transparency on flat objects | Cut to the shape of the solid parts, holes and shadows included |

## What is not (yet)

- Soft shadows, specular highlights and reflections
- Bounced light is approximated: on flat surfaces with a few gradients each,
  and on rounded or rough objects with soft bands read from the render across
  the whole object, so fine contact shading is softened
- Area lights and world textures
- Photographic texture detail. The traced layer turns it into flat colour
  shapes; without them, a textured object has one average colour
- Partial transparency: whatever is over half solid is solid, the rest is gone.
  A plain glass pane is left out
- See-through objects that are not flat, which export as solid
- Volumetric beams and fog, depth of field, motion blur, bloom, grain,
  compositor effects
- Exact shading on complex smooth forms: a ring, a face or other twisting
  shape is approximated, fine relief on a detailed model is flattened, and
  shadows such a shape casts on itself can look ragged
- Dense smooth models are slow: a 31,000-face head took about a minute
- Contact shading from the world light is averaged to one value per surface

Objects hidden in the viewport (the eye icon) are not exported.

## For the closest match

- Use **Diffuse** for lit shapes and **Emission** for flat, unlit colour.
  Principled works, but its highlights are dropped.
- Set each light's **Radius** to 0, since shadows export with hard edges.
- Keep the world dark or flat.
- Measuring texture colours takes a quick extra render, so a textured scene
  exports a few seconds slower.
- For cut-outs, use a flat plane per picture. Each one takes a second or two
  longer to export.
- In EEVEE, turn on **Raytracing** (Render properties), or there is no bounced
  light to copy. EEVEE's softer bounce also converts more faithfully than
  Cycles', which can show faint rings across large walls.

## Test

`tests/run_test.py` exports four scenes (a small stage, a monkey head in a
corner, smooth-shaded shapes, and a cut-out card) both ways, renders them with
Cycles, draws each SVG in headless Chromium and fails if a picture differs too
much. It also checks that a textured stage keeps its colours.
It needs `bpy`, `numpy`, `pillow` and Node's `playwright`.

```bash
python tests/run_test.py /tmp/svg-test
```

`tests/test_updater.py` checks the updater against a local stand-in for GitHub.

The mean difference from the render is a few levels out of 255, except about 7
for the smooth shapes with bounced light. Solid fills are checked differently:
no gradients, and the picture's average colour within 4 levels of the render.
The Illustrator script has not yet been checked inside Illustrator.
