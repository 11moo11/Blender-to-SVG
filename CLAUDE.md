# Blender to SVG

## Releasing

The owner's standing instruction: **always put changes on `main`** as well as the
working branch, after testing them. The add-on's "Update from GitHub" button
downloads from `main`.

With any change to the add-on or the Illustrator script, raise the version in
both `blender_svg_export/blender_manifest.toml` and `bl_info` in `__init__.py`.

The repository is public: keep tokens, personal details and client artwork out
of it.

## Testing

Keep it quick: the owner finds long test runs waste time. Check what the change
touches, on the newest Blender only. Run the full suite, or an older Blender,
only for changes to the core export or when asked.

- `python tests/run_test.py <folder>` compares an export with a Blender render.
- `python tests/test_updater.py` checks the updater.

Both need `bpy`. The Illustrator script cannot be run outside Illustrator.
