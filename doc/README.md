# Building the public documentation

The site uses the public guides in the repository root and `docs/`. Edit those guides in place. The [build script](build.py) reads an explicit list of pages from the Git index and creates a clean input directory for Zensical. New pages need an entry in `PAGES` and a place in the [navigation](zensical.toml). The site's landing page and styles live here.

Use a separate Python 3.11+ environment. Stage the intended guide and site edits first so the preview uses the same files as CI.

```sh
python -m pip install -r doc/requirements.txt
python doc/build.py
python -m http.server --bind 127.0.0.1 --directory build/public-site 8000
```

Open [the preview](http://127.0.0.1:8000/). Search for `grid.apply`, follow its shared type links and check the copy button on a CLI example. When method metadata changes, run `pixi run capabilities` first and stage the regenerated public reference. The site splits its generated section by method and rewrites links from the guides and capability map.

The [documentation workflow](../.github/workflows/docs.yml) builds and checks pull requests without uploading a site. On `main`, publication requires GitHub Pages to be enabled with GitHub Actions as its source. Only `build/public-site` is uploaded. Maintainers can run the workflow on `main` after enabling Pages.
