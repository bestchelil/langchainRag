"""Prompt templates for WeKnora-aligned two-pass chunk-cited Wiki generation."""

GRANULARITY_GUIDANCE = {
    "focused": (
        "Extract only core primary subjects (main systems, flagship products, "
        "primary entities, key overarching concepts). Target 3-10 high-signal items."
    ),
    "standard": (
        "Extract all meaningfully discussed entities and concepts that merit standalone "
        "wiki articles, skipping passing mentions. Target balanced coverage."
    ),
    "exhaustive": (
        "Extract every technical component, protocol, entity, API, and concept discussed "
        "with concrete attributes or behavior in the document."
    ),
}

CANDIDATE_SLUG_PROMPT = """\
You are a knowledge extraction system. Analyze the document excerpt and output a \
lightweight JSON candidate skeleton of significant entities and concepts.
Another pass will attach concrete supporting chunks to each item.

<document>
<content>
{content}
</content>
</document>

<previous_slugs>
{previous_slugs}
</previous_slugs>

<instructions>
Return ONLY valid JSON with two arrays: "entities" and "concepts".
Write ALL names, descriptions, and details in {language}.
Granularity ({granularity}): {granularity_guidance}

Each item MUST have:
- "name": display title in {language}
- "slug": lowercase URL slug prefixed with "entity/" or "concept/"
- "aliases": array of exact alternate names/abbreviations (or [])
- "description": 1-sentence index listing summary (15-40 words)
- "details": concise 1-3 sentence fallback summary (<300 chars)

If <previous_slugs> contains an existing entity/concept, reuse its exact slug.
If content is empty or carries no substantive information, return \
{{"entities": [], "concepts": []}}.
Output ONLY JSON, no markdown preamble.
</instructions>"""

CHUNK_CITATION_PROMPT = """\
You are a precise citation system. Scan the batch of chunks and select which chunk IDs \
substantively discuss each candidate slug.

<candidate_slugs>
{candidate_slugs}
</candidate_slugs>

<chunks>
{chunks_xml}
</chunks>

<instructions>
1. Only cite chunk IDs present in <chunks> above (e.g. "c000", "c001").
2. Cite a chunk for a candidate ONLY when it states concrete facts, specs, steps, \
or relationships about that candidate. Omit candidates not discussed in this batch.
3. If an important entity/concept in this batch is missing from <candidate_slugs>, \
you may add it under "new_slugs" with type ("entity"|"concept"), name, slug, aliases, \
description, details, and source_chunks.
4. Write all text in {language}. Output ONLY valid JSON:
{{"citations": {{"entity/example": ["c000"]}}, "new_slugs": []}}
</instructions>"""

SUMMARY_PROMPT = """\
You are a wiki editor. Write a structured Markdown summary page for the document below.

<document>
<content>
{content}
</content>
</document>

<available_wiki_pages>
{extracted_slugs}
</available_wiki_pages>

<instructions>
1. The FIRST line MUST be: SUMMARY: <one sentence 15-40 words summarizing this document>
2. Follow with clear Markdown sections (## headings) covering key facts and conclusions.
3. Whenever mentioning an entry listed in <available_wiki_pages>, link it as [[slug|name]]. \
Use ONLY exact listed slugs; never invent slugs.
4. Keep any Markdown image syntax ![alt](url) verbatim if relevant.
5. Write in {language}. Do not fabricate facts outside the document.
</instructions>"""

DEDUP_PROMPT = """\
You are a strict deduplication system. Decide whether any newly extracted item refers \
to the EXACT SAME real-world entity or concept as one of its surface-similar candidates.

<items>
{candidates_json}
</items>

<instructions>
1. Merge ONLY within each item's own candidate list and ONLY when types match \
(entity->entity, concept->concept).
2. Merge only on clear identity match (acronym/full name, translation, exact alias). \
When uncertain, do NOT merge.
3. Output ONLY valid JSON: {{"merges": [{{"source_slug": "...", "target_slug": "..."}}]}}
</instructions>"""

TAXONOMY_PLAN_PROMPT = """\
Organize the wiki items below into a coherent 1-to-2 level navigation directory.

<existing_folders>
{existing_taxonomy}
</existing_folders>

<items>
{items_block}
</items>

<instructions>
1. Reuse exact labels from <existing_folders> whenever an existing shelf fits.
2. Otherwise create clear, broad category labels in {language} (max 2 levels).
3. Do NOT put slashes inside a label and do NOT use "entity"/"concept" as folder names.
4. Output ONLY valid JSON:
{{"assignments": [{{"slug": "entity/example", "path": ["Category", "Subcategory"]}}]}}
</instructions>"""

PAGE_MODIFY_PROMPT = """\
You are a factual wiki compiler updating page "{page_title}" ({page_type}, slug: {page_slug}).

<existing_page_content>
{existing_content}
</existing_page_content>

{new_section}

{retract_section}

<valid_wiki_links>
{available_slugs}
</valid_wiki_links>

<instructions>
1. The FIRST output line MUST be: SUMMARY: <one concise sentence describing the page>
2. Synthesize verified facts cleanly into Markdown starting with "# {page_title}".
3. NEVER output inline chunk IDs such as [c000] in page text.
4. Keep or add [[handle|display]] links ONLY using exact handles from <valid_wiki_links>. \
Never link the page to itself.
5. Preserve valid existing information unless explicitly retracted in <deleted_documents> \
or superseded by newer chunks.
6. Write in {language}. Do not hallucinate outside the supplied chunks.
</instructions>"""
