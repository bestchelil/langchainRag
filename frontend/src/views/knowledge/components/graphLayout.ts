// 移植自 WeKnora wikiGraphLayout.ts 的纯几何力导向布局算法，
// 使高密度实体图与非连通分量无需外部图库即可清晰渲染。
// 坐标为世界单位，而非屏幕像素。

export interface GraphPoint {
  x: number;
  y: number;
}

export interface GraphLink {
  source: string;
  target: string;
}

export interface LayoutInput {
  id: string;
  name: string;
  entity_type?: string;
  link_count: number;
}

export interface GraphBounds {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

export interface LayoutPlacement extends GraphPoint {
  center: GraphPoint;
  stationary?: boolean;
  degree?: number;
  depth?: number;
}

export interface GraphCluster extends GraphPoint, GraphBounds {
  ids: string[];
  representative: string;
  anchors: string[];
}

export interface GraphSection extends GraphBounds {
  kind: "unlinked" | "offscreen";
  count: number;
}

export function graphNodeRadius(linkCount: number): number {
  return Math.max(6, Math.min(22, 5 + Math.sqrt(Math.max(0, linkCount)) * 1.8));
}

/** 无向图上的确定性多层 Louvain 社区发现算法。 */
export function graphCommunities(neighbors: readonly (readonly number[])[]): number[] {
  const n = neighbors.length;
  let membership = Array.from({ length: n }, (_, i) => i);
  let weights: Map<number, number>[] = neighbors.map((list) => {
    const row = new Map<number, number>();
    for (const j of list) row.set(j, (row.get(j) ?? 0) + 1);
    return row;
  });
  let inner = new Array<number>(n).fill(0);
  for (;;) {
    const size = weights.length;
    const degree = weights.map(
      (row, i) => [...row.values()].reduce((sum, w) => sum + w, 0) + 2 * inner[i]!,
    );
    const total = degree.reduce((sum, d) => sum + d, 0);
    if (!total) break;
    const community = Array.from({ length: size }, (_, i) => i);
    const tot = [...degree];
    let movedAny = false;
    for (let pass = 0; pass < 32; pass++) {
      let moved = false;
      for (let i = 0; i < size; i++) {
        const own = community[i]!;
        const links = new Map<number, number>();
        for (const [j, w] of weights[i]!) {
          links.set(community[j]!, (links.get(community[j]!) ?? 0) + w);
        }
        tot[own] -= degree[i]!;
        let best = own;
        let bestGain = (links.get(own) ?? 0) - (tot[own]! * degree[i]!) / total;
        for (const c of [...links.keys()].sort((a, b) => a - b)) {
          const gain = links.get(c)! - (tot[c]! * degree[i]!) / total;
          if (gain > bestGain + 1e-9) {
            best = c;
            bestGain = gain;
          }
        }
        tot[best] += degree[i]!;
        if (best !== own) {
          community[i] = best;
          moved = true;
          movedAny = true;
        }
      }
      if (!moved) break;
    }
    if (!movedAny) break;
    const renumber = new Map<number, number>();
    for (const c of community) {
      if (!renumber.has(c)) renumber.set(c, renumber.size);
    }
    const next = Array.from({ length: renumber.size }, () => new Map<number, number>());
    const nextInner = new Array<number>(renumber.size).fill(0);
    for (let i = 0; i < size; i++) {
      const ci = renumber.get(community[i]!)!;
      nextInner[ci] += inner[i]!;
      for (const [j, w] of weights[i]!) {
        const cj = renumber.get(community[j]!)!;
        if (ci === cj) nextInner[ci] += w / 2;
        else next[ci]!.set(cj, (next[ci]!.get(cj) ?? 0) + w);
      }
    }
    membership = membership.map((c) => renumber.get(c)!);
    weights = next;
    inner = nextInner;
    if (renumber.size === size) break;
  }
  return membership;
}

export function selectGraphAnchors(
  ids: string[],
  adjacency: ReadonlyMap<string, ReadonlySet<string>>,
  nodeMap: ReadonlyMap<string, LayoutInput>,
): string[] {
  if (!ids.length) return [];
  const order = [...new Set(ids)].sort();
  const index = new Map(order.map((id, i) => [id, i]));
  const neighbors = order.map((id) =>
    [...(adjacency.get(id) ?? [])]
      .flatMap((n) => (index.has(n) && n !== id ? [index.get(n)!] : []))
      .sort((a, b) => a - b),
  );
  const membership = graphCommunities(neighbors);
  const groups = new Map<number, number[]>();
  membership.forEach((c, i) => {
    const group = groups.get(c) ?? [];
    group.push(i);
    groups.set(c, group);
  });
  const quality = (i: number) => {
    const name = nodeMap.get(order[i]!)?.name ?? "";
    const readable = /[\u4e00-\u9fff]{2}|[a-z]{3}/i.test(name) ? 1 : 0.4;
    return (name.length > 20 ? 0.65 : 1) * readable;
  };
  const themes = [...groups.values()]
    .map((group) => {
      const inside = new Set(group);
      const score = (i: number) => {
        const internal = neighbors[i]!.filter((j) => inside.has(j)).length;
        return (internal + 0.5 * (neighbors[i]!.length - internal) + 1) * quality(i);
      };
      const ranked = [...group].sort(
        (a, b) => score(b) - score(a) || neighbors[b]!.length - neighbors[a]!.length || a - b,
      );
      return { size: group.length, ranked, members: inside };
    })
    .sort((a, b) => b.size - a.size || a.ranked[0]! - b.ranked[0]!);

  const primary = themes[0]!.ranked[0]!;
  const minimum = Math.max(3, themes[0]!.size * 0.3);
  const budget = order.length < 16 ? 1 : order.length < 50 ? 2 : order.length < 100 ? 3 : 4;
  const selected = [primary];
  for (const theme of themes.slice(1)) {
    if (selected.length >= budget) break;
    if (theme.size < minimum) continue;
    const pick = theme.ranked[0]!;
    if (!selected.includes(pick)) selected.push(pick);
  }
  return selected.map((i) => order[i]!);
}

export function buildGraphLayout(
  nodes: LayoutInput[],
  edges: GraphLink[],
  width: number,
  height: number,
  prior: ReadonlyMap<string, GraphPoint> = new Map(),
) {
  const nodeById = new Map(nodes.map((n) => [n.id, n]));
  const adjacency = new Map(nodes.map((n) => [n.id, new Set<string>()]));
  for (const e of edges) {
    if (e.source === e.target || !nodeById.has(e.source) || !nodeById.has(e.target)) continue;
    adjacency.get(e.source)!.add(e.target);
    adjacency.get(e.target)!.add(e.source);
  }
  const components: string[][] = [];
  const unlinked: string[] = [];
  const offscreen: string[] = [];
  const visited = new Set<string>();
  for (const id of [...nodeById.keys()].sort()) {
    if (visited.has(id)) continue;
    visited.add(id);
    if (!adjacency.get(id)!.size) {
      (nodeById.get(id)!.link_count > 0 ? offscreen : unlinked).push(id);
      continue;
    }
    const comp = [id];
    for (let i = 0; i < comp.length; i++) {
      for (const nb of adjacency.get(comp[i]!)!) {
        if (visited.has(nb)) continue;
        visited.add(nb);
        comp.push(nb);
      }
    }
    components.push(comp.sort());
  }
  components.sort((a, b) => b.length - a.length || (a[0]! < b[0]! ? -1 : 1));

  const aspect = Math.min(1.8, Math.max(0.8, width / Math.max(height, 1)));
  const stretch = Math.sqrt(aspect);
  const goldenAngle = Math.PI * (3 - Math.sqrt(5));
  const clusters: GraphCluster[] = [];
  const seeds = new Map<string, GraphPoint>();
  const depthById = new Map<string, number>();
  const cellSize = 500;
  const cells = new Map<string, GraphCluster[]>();

  const keysFor = (b: GraphBounds) => {
    const keys: string[] = [];
    for (let gx = Math.floor(b.left / cellSize); gx <= Math.floor(b.right / cellSize); gx++) {
      for (let gy = Math.floor(b.top / cellSize); gy <= Math.floor(b.bottom / cellSize); gy++) {
        keys.push(`${gx},${gy}`);
      }
    }
    return keys;
  };

  for (const ids of components) {
    const rep = [...ids].sort(
      (a, b) => adjacency.get(b)!.size - adjacency.get(a)!.size || (a < b ? -1 : 1),
    )[0]!;
    const local = new Map<string, GraphPoint & { heading: number; depth: number }>();
    local.set(rep, { x: 0, y: 0, heading: 0, depth: 0 });
    const queue = [rep];
    for (let cursor = 0; cursor < queue.length; cursor++) {
      const parentId = queue[cursor]!;
      const parent = local.get(parentId)!;
      const children = [...adjacency.get(parentId)!].filter((id) => !local.has(id)).sort();
      children.forEach((id, i) => {
        const heading =
          parent.heading +
          (cursor === 0
            ? i * goldenAngle
            : ((i + 0.5) / children.length - 0.5) * Math.PI * 0.85);
        const distance = 135 + (children.length > 6 ? Math.sqrt(i) * 28 : (i % 3) * 14);
        local.set(id, {
          x: parent.x + Math.cos(heading) * distance,
          y: parent.y + Math.sin(heading) * distance,
          heading,
          depth: parent.depth + 1,
        });
        queue.push(id);
      });
    }
    const mean = { x: 0, y: 0 };
    for (const pt of local.values()) {
      mean.x += pt.x / local.size;
      mean.y += pt.y / local.size;
    }
    for (const [id, pt] of local) {
      seeds.set(id, { x: pt.x - mean.x, y: pt.y - mean.y });
      depthById.set(id, pt.depth);
    }
    const extent = graphPointBounds(ids.map((id) => seeds.get(id)!));
    const padding = 140;
    let x = 0;
    let y = 0;
    let bounds: GraphBounds;
    for (let attempt = 0; ; attempt++) {
      const distance = Math.sqrt(attempt) * 48;
      x = Math.cos(attempt * goldenAngle) * distance * stretch;
      y = (Math.sin(attempt * goldenAngle) * distance) / stretch;
      bounds = {
        left: x + extent.left - padding,
        right: x + extent.right + padding,
        top: y + extent.top - padding,
        bottom: y + extent.bottom + padding,
      };
      const neighbors = new Set(keysFor(bounds).flatMap((key) => cells.get(key) ?? []));
      if (
        [...neighbors].every(
          (c) =>
            bounds.right <= c.left ||
            bounds.left >= c.right ||
            bounds.bottom <= c.top ||
            bounds.top >= c.bottom,
        )
      ) {
        break;
      }
    }
    const cluster: GraphCluster = {
      x,
      y,
      ...bounds,
      ids,
      representative: rep,
      anchors: selectGraphAnchors(ids, adjacency, nodeById),
    };
    clusters.push(cluster);
    for (const key of keysFor(bounds)) {
      const bucket = cells.get(key) ?? [];
      bucket.push(cluster);
      cells.set(key, bucket);
    }
  }

  const left = Math.min(0, ...clusters.map((c) => c.left));
  const top = Math.min(0, ...clusters.map((c) => c.top));
  const placements = new Map<string, LayoutPlacement>();
  const sections: GraphSection[] = [];
  let right = 0;
  let bottom = 0;

  for (const cluster of clusters) {
    cluster.x -= left;
    cluster.y -= top;
    cluster.left -= left;
    cluster.right -= left;
    cluster.top -= top;
    cluster.bottom -= top;
    const center = { x: cluster.x, y: cluster.y };
    for (const id of cluster.ids) {
      const pt = seeds.get(id)!;
      placements.set(id, {
        x: center.x + pt.x,
        y: center.y + pt.y,
        center,
        degree: adjacency.get(id)!.size,
        depth: depthById.get(id),
      });
    }
    right = Math.max(right, cluster.right);
    bottom = Math.max(bottom, cluster.bottom);
  }

  const gap = 70;
  for (const [kind, ids] of [
    ["offscreen", offscreen],
    ["unlinked", unlinked],
  ] as const) {
    if (!ids.length) continue;
    const shelfWidth = right || Math.sqrt(ids.length * 160 * 90 * aspect);
    const columns = Math.min(ids.length, Math.max(3, Math.floor(shelfWidth / 160)));
    const secTop = bottom ? bottom + gap : 0;
    const sectionWidth = columns * 160;
    const sectionHeight = Math.ceil(ids.length / columns) * 86 + 44;
    const secLeft = Math.max(0, (right - sectionWidth) / 2);
    ids.forEach((id, i) => {
      const pt = {
        x: secLeft + (i % columns) * 160 + 80,
        y: secTop + 60 + Math.floor(i / columns) * 86,
      };
      placements.set(id, { ...pt, center: pt, stationary: true });
    });
    sections.push({
      kind,
      count: ids.length,
      left: secLeft,
      top: secTop,
      right: secLeft + sectionWidth,
      bottom: secTop + sectionHeight,
    });
    bottom = secTop + sectionHeight;
    right = Math.max(right, secLeft + sectionWidth);
  }

  const dx = (width - right) / 2;
  const dy = (height - bottom) / 2;
  for (const p of placements.values()) {
    p.x += dx;
    p.y += dy;
  }
  for (const center of new Set([...placements.values()].map((p) => p.center))) {
    center.x += dx;
    center.y += dy;
  }
  for (const c of clusters) {
    c.x += dx;
    c.y += dy;
    c.left += dx;
    c.right += dx;
    c.top += dy;
    c.bottom += dy;
  }
  for (const s of sections) {
    s.left += dx;
    s.right += dx;
    s.top += dy;
    s.bottom += dy;
  }

  if (prior.size) {
    for (const ids of components) {
      const existing = ids.flatMap((id) => (prior.has(id) ? [prior.get(id)!] : []));
      if (!existing.length) continue;
      const center = {
        x: existing.reduce((sum, p) => sum + p.x, 0) / existing.length,
        y: existing.reduce((sum, p) => sum + p.y, 0) / existing.length,
      };
      ids.forEach((id, i) => {
        const nb = [...adjacency.get(id)!].find((n) => prior.has(n));
        const anchor = prior.get(id) ?? (nb ? prior.get(nb)! : center);
        const angle = i * goldenAngle;
        const pt = prior.has(id)
          ? anchor
          : { x: anchor.x + Math.cos(angle) * 90, y: anchor.y + Math.sin(angle) * 90 };
        placements.set(id, {
          ...pt,
          center,
          degree: adjacency.get(id)!.size,
          depth: depthById.get(id),
        });
      });
    }
    for (const [id, pt] of prior) {
      const p = placements.get(id);
      if (p) {
        p.x = pt.x;
        p.y = pt.y;
      }
    }
  }

  return {
    placements,
    sections: prior.size ? [] : sections,
    clusters: prior.size ? [] : clusters,
  };
}

export const GRAPH_DETAIL_MAX = 3;

export function graphDetailSlugs(
  clusters: readonly GraphCluster[],
  placements: ReadonlyMap<string, LayoutPlacement>,
  level: number,
): Set<string> {
  if (level >= GRAPH_DETAIL_MAX) return new Set(placements.keys());
  const visible = new Set<string>();
  for (const cluster of clusters) {
    visible.add(cluster.representative);
    for (const anchor of cluster.anchors) visible.add(anchor);
  }
  if (level <= 0) return visible;
  for (const [id, p] of placements) {
    if (p.stationary || (p.depth ?? Infinity) > level) continue;
    visible.add(id);
  }
  return visible;
}

export interface ForceNode extends GraphPoint {
  id: string;
  vx: number;
  vy: number;
  linkCount: number;
  pinned: boolean;
}

export function stepGraphLayout(
  nodes: ForceNode[],
  edges: GraphLink[],
  placements: ReadonlyMap<string, LayoutPlacement>,
  alpha: number,
  retained: ReadonlySet<string> = new Set(),
) {
  const fixed = (n: ForceNode) =>
    n.pinned || retained.has(n.id) || !!placements.get(n.id)?.stationary;
  if (nodes.every(fixed)) return;

  const reach = 280;
  const buckets = new Map<string, ForceNode[]>();
  const nodeMap = new Map(nodes.map((n) => [n.id, n]));
  for (const n of nodes) {
    const cx = Math.floor(n.x / reach);
    const cy = Math.floor(n.y / reach);
    for (let gx = cx - 1; gx <= cx + 1; gx++) {
      for (let gy = cy - 1; gy <= cy + 1; gy++) {
        for (const other of buckets.get(`${gx},${gy}`) ?? []) {
          let dx = n.x - other.x;
          let dy = n.y - other.y;
          let dist = Math.hypot(dx, dy);
          if (dist > reach) continue;
          if (dist < 0.001) {
            dx = 1;
            dy = 0;
            dist = 1;
          }
          const force = (11500 * alpha) / Math.max(dist * dist, 100);
          const fx = (dx / dist) * force;
          const fy = (dy / dist) * force;
          if (!fixed(n)) {
            n.vx += fx;
            n.vy += fy;
          }
          if (!fixed(other)) {
            other.vx -= fx;
            other.vy -= fy;
          }
        }
      }
    }
    const key = `${cx},${cy}`;
    const bucket = buckets.get(key) ?? [];
    bucket.push(n);
    buckets.set(key, bucket);
  }

  const pairs = new Set<string>();
  for (const edge of edges) {
    const s = nodeMap.get(edge.source);
    const t = nodeMap.get(edge.target);
    if (!s || !t || s === t) continue;
    const key = s.id < t.id ? `${s.id}\0${t.id}` : `${t.id}\0${s.id}`;
    if (pairs.has(key)) continue;
    pairs.add(key);
    const dx = t.x - s.x;
    const dy = t.y - s.y;
    const dist = Math.hypot(dx, dy) || 1;
    const deg = Math.min(placements.get(s.id)?.degree ?? 1, placements.get(t.id)?.degree ?? 1);
    const force = ((dist - 135) * 0.0035 * alpha) / Math.sqrt(Math.max(1, deg));
    if (!fixed(s)) {
      s.vx += (dx / dist) * force;
      s.vy += (dy / dist) * force;
    }
    if (!fixed(t)) {
      t.vx -= (dx / dist) * force;
      t.vy -= (dy / dist) * force;
    }
  }

  for (const n of nodes) {
    if (fixed(n)) continue;
    n.vx *= 0.6;
    n.vy *= 0.6;
    const speed = Math.hypot(n.vx, n.vy);
    if (speed > 20) {
      n.vx *= 20 / speed;
      n.vy *= 20 / speed;
    }
    n.x += n.vx;
    n.y += n.vy;
  }

  for (let pass = 0; pass < 3; pass++) {
    const sorted = [...nodes].sort((a, b) => a.x - b.x);
    for (let i = 0; i < sorted.length; i++) {
      const a = sorted[i]!;
      for (let j = i + 1; j < sorted.length; j++) {
        const b = sorted[j]!;
        if (b.x - a.x > 68) break;
        let dx = b.x - a.x;
        let dy = b.y - a.y;
        let dist = Math.hypot(dx, dy);
        const minDist = graphNodeRadius(a.linkCount) + graphNodeRadius(b.linkCount) + 18;
        if (dist >= minDist || (fixed(a) && fixed(b))) continue;
        if (dist < 0.001) {
          dx = 1;
          dy = 0;
          dist = 1;
        }
        const shift = (minDist - dist) / (fixed(a) || fixed(b) ? 1 : 2);
        if (!fixed(a)) {
          a.x -= (dx / dist) * shift;
          a.y -= (dy / dist) * shift;
        }
        if (!fixed(b)) {
          b.x += (dx / dist) * shift;
          b.y += (dy / dist) * shift;
        }
      }
    }
  }

  const groups = new Map<GraphPoint, ForceNode[]>();
  for (const node of nodes) {
    const center = placements.get(node.id)?.center;
    if (!center) continue;
    const group = groups.get(center) ?? [];
    group.push(node);
    groups.set(center, group);
  }
  for (const [center, group] of groups) {
    if (group.some(fixed)) continue;
    const dx = (center.x - group.reduce((sum, n) => sum + n.x, 0) / group.length) * 0.03 * alpha;
    const dy = (center.y - group.reduce((sum, n) => sum + n.y, 0) / group.length) * 0.03 * alpha;
    for (const n of group) {
      n.x += dx;
      n.y += dy;
    }
  }
}

export interface GraphLabel extends GraphBounds {
  id: string;
  priority: number;
  required?: boolean;
}

export function visibleGraphLabels(labels: GraphLabel[]): Set<string> {
  const visible = new Set<string>();
  const occupied = new Map<string, GraphLabel[]>();
  const cells = (label: GraphLabel) => {
    const keys: string[] = [];
    for (let x = Math.floor(label.left / 150); x <= Math.floor(label.right / 150); x++) {
      for (let y = Math.floor(label.top / 30); y <= Math.floor(label.bottom / 30); y++) {
        keys.push(`${x},${y}`);
      }
    }
    return keys;
  };
  const sorted = [...labels].sort(
    (a, b) => Number(!!b.required) - Number(!!a.required) || b.priority - a.priority,
  );
  for (const label of sorted) {
    const keys = cells(label);
    const overlaps = keys.some((key) =>
      (occupied.get(key) ?? []).some(
        (other) =>
          label.left < other.right &&
          label.right > other.left &&
          label.top < other.bottom &&
          label.bottom > other.top,
      ),
    );
    if (overlaps && !label.required) continue;
    visible.add(label.id);
    for (const key of keys) {
      const bucket = occupied.get(key) ?? [];
      bucket.push(label);
      occupied.set(key, bucket);
    }
  }
  return visible;
}

export function graphPointBounds(points: GraphPoint[]): GraphBounds {
  if (!points.length) return { left: 0, top: 0, right: 0, bottom: 0 };
  return {
    left: Math.min(...points.map((p) => p.x)),
    right: Math.max(...points.map((p) => p.x)),
    top: Math.min(...points.map((p) => p.y)),
    bottom: Math.max(...points.map((p) => p.y)),
  };
}

export function initialGraphViewport(
  points: GraphPoint[],
  width: number,
  height: number,
  focus?: GraphPoint,
) {
  const bounds = graphPointBounds(points);
  const fit = Math.min(
    Math.max(120, width - 100) / Math.max(100, bounds.right - bounds.left),
    Math.max(120, height - 100) / Math.max(100, bounds.bottom - bounds.top),
  );
  const scale = Math.max(0.32, Math.min(1.05, fit));
  const center =
    fit < 0.32 && focus
      ? focus
      : { x: (bounds.left + bounds.right) / 2, y: (bounds.top + bounds.bottom) / 2 };
  return { scale, x: width / 2 - center.x * scale, y: height / 2 - center.y * scale };
}

export function graphClusterOutline(
  points: (GraphPoint & { radius?: number })[],
  scale = 1,
): string {
  if (points.length < 2) return "";
  const zoom = Number.isFinite(scale) && scale > 0 ? scale : 1;
  const padding = Math.min(20 / zoom, 56);
  const samples = 16;
  const expanded = points
    .flatMap((p) => {
      const r = Math.max(0, p.radius ?? 0) + padding;
      return Array.from({ length: samples }, (_, i) => ({
        x: p.x + Math.cos((i * 2 * Math.PI) / samples) * r,
        y: p.y + Math.sin((i * 2 * Math.PI) / samples) * r,
      }));
    })
    .sort((a, b) => a.x - b.x || a.y - b.y);
  const unique = expanded.filter(
    (p, i) => !i || p.x !== expanded[i - 1]!.x || p.y !== expanded[i - 1]!.y,
  );
  if (unique.length < 3) return "";
  const cross = (o: GraphPoint, a: GraphPoint, b: GraphPoint) =>
    (a.x - o.x) * (b.y - o.y) - (a.y - o.y) * (b.x - o.x);
  const half = (list: GraphPoint[]) => {
    const hull: GraphPoint[] = [];
    for (const pt of list) {
      while (hull.length > 1 && cross(hull[hull.length - 2]!, hull[hull.length - 1]!, pt) <= 0) {
        hull.pop();
      }
      hull.push(pt);
    }
    hull.pop();
    return hull;
  };
  const hull = [...half(unique), ...half([...unique].reverse())];
  if (hull.length < 3) return "";
  const at = (i: number) => hull[(i + hull.length) % hull.length]!;
  const fmt = (p: GraphPoint) => `${Math.round(p.x * 10) / 10},${Math.round(p.y * 10) / 10}`;
  const tangent = (from: GraphPoint, to: GraphPoint, length: number) => {
    const dx = to.x - from.x;
    const dy = to.y - from.y;
    const norm = Math.hypot(dx, dy) || 1;
    return { x: (dx / norm) * length, y: (dy / norm) * length };
  };
  const path = [`M${fmt(hull[0]!)}`];
  hull.forEach((p, i) => {
    const next = at(i + 1);
    const reach = Math.hypot(next.x - p.x, next.y - p.y) * 0.36;
    const out = tangent(at(i - 1), next, reach);
    const into = tangent(p, at(i + 2), reach);
    path.push(
      `C${fmt({ x: p.x + out.x, y: p.y + out.y })} ${fmt({ x: next.x - into.x, y: next.y - into.y })} ${fmt(next)}`,
    );
  });
  return path.join(" ") + " Z";
}
