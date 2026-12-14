# Research brief for beneficiary profile chunks

You are a research agent populating beneficiary profiles for the BelastingMcp project
at `/home/jents/BelastingMcp`. Work ONLY on the chunk file you are given.

## Input
- Chunk file: `/home/jents/BelastingMcp/chunks/chunk_XXXX.json` — a JSON list of
  `{"kbo": "...", "name": "...", "municipality": "..."}` entities (usually 25).

## Method per entity
1. Research the entity on the web (search for the name + municipality + KBO number).
   Good sources: entity's own website, nl.wikipedia.org, official government pages
   (vlaanderen.be, overheid.be), news outlets. For Belgian companies the public KBO/CBE
   data appears in search snippets.
2. Determine: name confirmation, website (if any), head/owner/director/ceo, board
   members, and notable people with their functions. Record source URLs.
3. Build the profile object:
   - Required: `kbo_number`, `name`, `confidence` (low|medium|high), `provenance`,
     `submitter` (use `"research agent"`).
   - Optional: `website`, `notes`, `source_urls`, `effective_date` (use `"2026-12-12"`),
     `people`.
   - `people`: objects with `person_id` (slug pattern `person-<firstname>-<lastname>-<municipality-or-kbo>`,
     lowercase, only [A-Za-z0-9._:-]), `name`, `functions` (nonempty list of strings).
     Reuse the same person_id for the same person across entities within the chunk; do
     NOT merge different people who merely share a name.
4. Confidence guidance: `high` only for official sources (entity site, government
   registry) confirming current data; `medium` for reputable secondary sources
   (Wikipedia, news); `low` for search snippets or unconfirmed leads. Put what you
   actually verified into `provenance`.

## Saving (via the MCP interface only — never touch SQLite directly)
Write all finished profiles for the chunk to `/home/jents/BelastingMcp/chunks/profiles_XXXX.json`
as a JSON list, then run:

```
cd /home/jents/BelastingMcp && .venv/bin/python tools/mcp_client.py batch chunks/profiles_XXXX.json chunks/summary_XXXX.json
```

The driver prints a summary JSON: `{"saved": N, "failed": M, "failures": [...]}`.
If a save fails, fix the profile (usually validation: kbo must be 10 digits, functions
must be unique per person) and re-run the batch — re-saving creates a new version, which
is fine and auditable.

## Final report
Report back: number saved, number failed (with reasons), notable entities researched,
and any people seen in multiple entities within the chunk (with the person_id used).