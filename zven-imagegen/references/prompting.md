# Writing an image brief

Keep exact wording, names, numbers, and constraints intact. When the user supplies a complete prompt, pass it directly. For a longer brief use a UTF-8 file with `--prompt-file`. Avoid extra copy, brand marks or characters that the user did not request.

## Space for a layout

For a website hero, check where the real page places its headline. Example brief for a page with copy on the left:

> A low ceramic teapot on a linen table, lit by an overcast window. Wide 16:9 photo. Keep the teapot and its shadow on the right. Leave the left half quiet enough for dark HTML copy. No baked-in text.

## Exact lettering

Use `--text "春日航线"` with `--composition "One line, centered below the boat"`. Mention the script and typography only if needed. Compare every character in the result, including punctuation. If a product requires editable text, reserve space and render the text in its native layout.

## References and local changes

Example with two `--image` inputs:

> Image 1 is the product photograph. Image 2 supplies the glaze color only. Recolor the mug in image 1. Preserve its handle, silhouette, camera angle, reflections, tabletop and crop. Do not import the plate from image 2.

For annotations, supply a separate transparent PNG via `--markup`. Name the indicated region, explain what to change and ask to remove the guide. Compare against the original before claiming that everything else stayed fixed.

## A family of assets

Put shared style, lighting, palette and framing on the batch CLI. Give each JSONL row its own subject, output path and exact text. Keep the same art direction across rows. Review the results together at their intended display size.
