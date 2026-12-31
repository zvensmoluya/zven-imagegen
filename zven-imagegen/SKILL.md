---
name: zven-imagegen
description: Generate or edit images with a dedicated OpenAI-compatible Images API endpoint, separate IMAGEGEN_* credentials, or model selection through zven-imagegen. Use for custom proxies, streamed image progress, and JSONL batches on that endpoint.
---

# Zven Imagegen

Run this skill's `scripts/invoke_imagegen.py` with Python 3.10+ from the caller's working directory. Locate the script relative to this file, even when installed in Claude Code. Stay on the configured endpoint throughout the job.

## Choose a model

- Pass `--model` for the user's explicit choice. Accept `flare`, `sunburst` or an exact provider ID. In a batch a row's `model` overrides the CLI. Never change a user's pinned model without their instruction.
- Otherwise choose `--prefer-model flare` for quick drafts and exploration, or `--prefer-model sunburst` for precise edits, typography and complex compositions. Suggestions defer to `IMAGEGEN_MODEL` in the environment or project. The built-in default is GPT Image 2.6 Sunburst.
- Start without a remote lookup. Use `models` offline to check the default and its source. If the user asks what's available or the endpoint rejects the model, check `models --remote`. A listing alone does not establish feature support.
- If the endpoint explicitly rejects an unpinned model before generation, you may try one listed alternative that meets the request. Report the switch. If the model is pinned or the choices are unclear, explain the options instead. Parameter errors, authentication failures, rate limits and timeouts are not reasons to switch models.
- Choose quality separately from complexity. Start with `low` for sketches, `medium` for everyday work or `high` for final assets. Reserve `xhigh` and `max` for demanding work on supported models. For a focused change on 2.6, consider `--complexity low`. Omit 2.6-only flags on older or unknown models.

## Compose and run

1. Identify the deliverable, dimensions, exact copy, and what must remain unchanged. Preserve detailed user prompts. For a short brief add only useful framing, composition and style cues. See [prompt examples](references/prompting.md) for exact text, reference roles and local edits.
2. Use `generate` for text alone. Use `edit` for an existing target **or** a new composition that uses input images. Inspect the inputs, describe each by number and attach only intended files. Put the edit target first. Keep the source and write a new filename.
3. Use `--n` for several variants of one prompt, or `generate-batch` for distinct assets. Prefer `--out` with descriptive names under `output/imagegen/` unless the user names a destination. Use `tmp/imagegen/` for working files. For transparent output request `--background transparent` with PNG or WebP.
4. Check an uncertain plan with `--dry-run`. It needs no API key, network or SDK. For advanced flags and examples see [CLI recipes](references/cli.md).
5. Inspect the finished files. Check text, crop, transparency, reference fidelity and edit boundaries. If refining, change one variable at a time. Report the actual model, paths, meaningful prompt changes and any limitations. Never present a partial preview as a verified final result.

## Example

```bash
python "$HOME/.agents/skills/zven-imagegen/scripts/invoke_imagegen.py" generate --prefer-model flare --prompt "A folded paper boat on a still pond, watercolor" --quality low --out output/imagegen/boat.png
```

## Credentials and retries

- Prefer dedicated `IMAGEGEN_OPENAI_API_KEY` and `IMAGEGEN_OPENAI_BASE_URL`. The wrapper looks upward for `.agentonlyenv`, `.imagegen.env` or `.env.imagegen`. Environment variables win. Codex settings are a fallback pair only if neither dedicated setting is present. Never print credentials or ask for them in chat.
- Streaming is on for raster stills. The helper accepts direct JSON and partial-only responses. An invalid or interrupted stream can trigger **one more billable request** without streaming. Use `--no-retry` to forbid it. Do not repeat completed jobs or silently downgrade a model.
- Only use `--force` for an explicitly requested replacement. Protect reference images, private prompts and edit-state files.
