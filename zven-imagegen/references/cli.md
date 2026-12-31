# CLI recipes

Here `$IG` is the absolute path to this skill's `scripts/invoke_imagegen.py`. Run from the project directory. Use `--help` on each command for the complete option list. The wrapper prepares the managed Python environment only on live calls.

## Model selection

```bash
python "$IG" models
python "$IG" models --remote
python "$IG" generate --prefer-model flare --prompt "Origami fox" --quality low --dry-run
python "$IG" generate --model sunburst --prompt-file tmp/imagegen/brief.txt --quality high --size 1536x1024 --out output/imagegen/fox.png
```

Precedence is JSONL row `model`, `--model`, process `IMAGEGEN_MODEL`, project `IMAGEGEN_MODEL`, `--prefer-model`, then Sunburst. A suggestion works without modifying the project. A provider-specific ID passes through unchanged. Render settings and model choice are independent.

Use `--prompt` or a UTF-8 `--prompt-file`. Optional `--use-case`, `--scene`, `--subject`, `--style`, `--composition`, `--lighting`, `--palette`, `--materials`, `--text`, `--constraints` and `--negative` build a brief. `--no-augment` sends only the primary prompt. A plain prompt stays plain.

## Editing

```bash
python "$IG" edit --image desk.png --markup circle.png --prompt "Remove only the circled mug and the guide, preserve the desk grain and lighting" --complexity low --out output/imagegen/clean.png
python "$IG" edit --image scene.png --image palette.png --prompt "Use image 2 only for color. Repaint scene 1 in that palette without changing the layout." --out output/imagegen/repainted.png
```

Use a separate transparent PNG layer matching the first image for `--markup` or an alpha mask with `--mask`, never both. Markup indicates intent, a mask designates the editable region. Preserve originals and verify the output. Omit `--input-fidelity` for GPT Image 2.x.

For a sequence with an endpoint that returns encrypted edit state, opt in with `--save-state` on the first generation/edit. Use `edit --image <previous-original-output> --continue-edit --save-state` on later turns. Keep the matching `.state.json` sidecar private. One raster output, up to two input images, no streaming, mask or markup. Keep the same project, organization, region and endpoint. A missing state requires a fresh edit.

## Output

- GPT Image 2.x stills support `auto` or multiples of 16 with 655,360–8,294,400 pixels, aspect ratio at most 3:1 and maximum edge 3840. Common sizes include `1024x1024`, `1536x1024`, `1024x1536` and `3840x2160`.
- `--output-format webp --output-compression 75` sets compression. Use PNG or WebP for transparency. `--downscale-max-dim 960` keeps the full image and adds a `-web` copy. Pillow is installed on demand for markup and resized copies.
- `--preview-dir tmp/imagegen/previews --partial-images 2` requests intermediate stills. Valid inline previews are saved separately. Intermediate events may cost extra. Use `--no-stream` if the endpoint requires it.
- SVG and GIF automatically omit streaming. Request `--output-format svg` with one result. If the endpoint requires a separate author model, use `--svg-model ID` or `IMAGEGEN_SVG_MODEL`. SVG edits take a PNG, JPEG or WebP input.
- For a supported animation request, `--output-format gif --frame-count 6 --frame-duration-ms 180` uses six frames. Choose 2–16 frames and 20–2000 ms per frame. Start with auto size. Access and pixel budgets depend on the endpoint.

## Batch

Use one UTF-8 JSON object per line. Store the input under `tmp/imagegen/`.

```jsonl
{"prompt":"A paper crane","out":"output/imagegen/crane.png"}
{"prompt":"A paper fox","out":"output/imagegen/fox.png","quality":"high"}
```

```bash
python "$IG" generate-batch --input tmp/imagegen/jobs.jsonl --prefer-model flare --style "Paper sculpture" --jobs 2 --resume --dry-run
```

Remove `--dry-run` for a live batch. Use `--jobs` (or `--concurrency`) from 1 to 8. Default 1. Per-row rendering and brief fields use snake_case. Without `out`, files are numbered under `--out-dir` or `output/imagegen/`. `--resume` compares paths and file validity, not prompt history. Use a fresh directory after changing a brief. Partial sets and duplicate destinations stop preflight. `--fail-fast` stops scheduling new jobs after a failure while in-flight calls finish.
