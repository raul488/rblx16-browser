# Commands

```sh
# Case-insensitive include mirror (only when headers change)
python3 port/tools/gen_ci_includes.py

# Engine objects
python3 port/build/build.py --project all --jobs 2
python3 port/build/build_network.py --jobs 2
python3 port/build/build_gfx.py --jobs 2
python3 port/build/build_g3d.py --jobs 2
python3 port/build/build_bullet.py --jobs 2
python3 port/build/build_extras.py --force

# Shader packs (needs the Linux ShaderCompiler; set SHADER_COMPILER if moved)
python3 port/build/build_shaders.py

# Link, preload web/content and web/shaders, write web/places/manifest.json
python3 port/build/link.py

# Serve with the COOP/COEP headers the threaded engine needs
python3 web/serve.py 8080

# Optional: avatar catalog (web/catalog)
python3 port/tools/fetch_catalog.py
python3 port/tools/fetch_catalog.py --types package   # one type, keeps the rest
python3 port/tools/test_fetch_catalog.py              # self-check

# R15 rig, Animate script (September 2016 animations), meshes and animations
# in web/content (relink after)
python3 port/tools/fetch_r15.py

# Clothing meshes for R15 package limbs (web/content/fonts; relink after) and a
# check of every scraped package. Meshes missing from web/asset-cache come from a
# running web/serve.py (--server, default http://127.0.0.1:8080).
python3 -I port/tools/gen_r15_composit.py

# Self-check for the R15 body-scaling maths
g++ -std=c++11 port/tools/test_body_scale.cpp -o /tmp/test_body_scale && /tmp/test_body_scale

# Optional: pack the meshes/textures the catalog and places need (web/assets)
python3 port/tools/pack_assets.py

# Optional: assets that need a Roblox session
export ROBLOSECURITY='...'   # or save it on the menu / in asset-cookie.txt
export ASSET_PLACE_ID=1818   # optional, for place-scoped assets
python3 web/serve.py 8080
```

Open `http://127.0.0.1:8080/`, pick a bundled place (or drop a `.rbxl` into
`web/places/` and press Refresh), press Play.
