function record(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function items(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

function text(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function integer(value: unknown, minimum: number): number | null {
  return typeof value === "number" && Number.isInteger(value) && value >= minimum ? value : null;
}

function bbox(value: unknown): string {
  return Array.isArray(value) &&
    value.length === 4 &&
    value.every((n) => typeof n === "number" && Number.isFinite(n))
    ? value.join(", ")
    : "";
}

function edge(value: unknown) {
  const data = record(value);
  const kind = text(data?.kind);
  const source = text(data?.source_id);
  const target = text(data?.target_id);
  return kind && source && target
    ? { kind, source, target, evidence: text(record(data?.evidence)?.text) }
    : null;
}

export function relationExpansion(value: unknown) {
  const data = record(value);
  if (data?.rule_version !== "structured-v2") return null;
  const expansion = record(data.relation_expansion);
  const hitChildSeq = integer(expansion?.hit_child_seq, 0);
  const relatedChildSeq = integer(expansion?.related_child_seq, 0);
  return hitChildSeq != null && relatedChildSeq != null
    ? { hitChildSeq, relatedChildSeq, edge: edge(expansion?.edge) }
    : null;
}

export function structuredSource(value: unknown) {
  const data = record(value);
  if (data?.rule_version !== "structured-v2") return null;
  const locations = items(data.source_locations).flatMap((val) => {
    const location = record(val);
    const page = integer(location?.page, 1);
    return page == null ? [] : [{ page, bbox: bbox(location?.bbox) }];
  });
  const rows = items(data.row_bboxes).flatMap((val) => {
    const row = record(val);
    const page = integer(row?.page, 1);
    const index = integer(row?.row, 0);
    const bounds = bbox(row?.bbox);
    const cells = items(row?.cell_sources)
      .map((cell) => bbox(record(cell)?.bbox))
      .filter(Boolean);
    return page == null || index == null || (!bounds && !cells.length)
      ? []
      : [{ page, index, bounds, cells }];
  });
  const pages = new Set(locations.map((location) => location.page));
  for (const val of items(data.pages)) {
    const page = integer(val, 1);
    if (page != null) pages.add(page);
  }
  const lines = items(data.line_range);
  const firstLine = integer(lines[0], 1);
  const lastLine = integer(lines[1], 1);
  return {
    pages: [...pages].sort((a, b) => a - b),
    titlePath: items(data.title_path).map(text).filter(Boolean),
    sectionKey: text(data.section_key),
    atomId: text(data.atom_id),
    strategy: text(data.strategy),
    locations,
    rows,
    lineRange:
      firstLine != null && lastLine != null && lastLine >= firstLine
        ? [firstLine, lastLine]
        : null,
    relations: items(data.relations)
      .map(edge)
      .filter((val): val is NonNullable<ReturnType<typeof edge>> => val !== null),
  };
}
