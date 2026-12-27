<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { DialogPlugin, MessagePlugin } from "tdesign-vue-next";

import {
  getGraphConfig,
  getGraphEgo,
  getGraphEntityDetail,
  getGraphOverview,
  listSources,
  rebuildGraph,
  rebuildSourceGraph,
  searchGraph,
  testBuildGraph,
} from "@/api/knowledge-base";
import EmptyState from "@/components/EmptyState.vue";
import { formatDurationSec, useKbJobsStore } from "@/stores/kbJobs";
import { useUIStore } from "@/stores/ui";
import type {
  GraphConfig,
  GraphEntityDetailResponse,
  GraphEntityNode,
  GraphRelationEdge,
  GraphSearchResponse,
  GraphTestBuildResult,
  KnowledgeSourceItem,
} from "@/types/api";
import { ApiError } from "@/utils/request";
import GraphConfigDrawer from "@/views/knowledge/components/GraphConfigDrawer.vue";
import {
  buildGraphLayout,
  GRAPH_DETAIL_MAX,
  graphClusterOutline,
  graphDetailSlugs,
  graphNodeRadius,
  graphPointBounds,
  initialGraphViewport,
  stepGraphLayout,
  visibleGraphLabels,
  type GraphBounds,
  type GraphCluster,
  type LayoutPlacement,
} from "@/views/knowledge/components/graphLayout";

const props = defineProps<{ kbId: string }>();
const kbJobsStore = useKbJobsStore();
const uiStore = useUIStore();

const activeGraphJob = computed(
  () =>
    kbJobsStore.activeJobByType("graph_rebuild") ??
    kbJobsStore.activeJobByType("graph_source"),
);
const activeGraphEta = computed(() => formatDurationSec(activeGraphJob.value?.metrics?.eta_sec));

interface NodeSwatch {
  key: string;
  label: string;
  light: string;
  dark: string;
  hubRing?: boolean;
}

// 适配暖石纸 / 黑曜界面的低饱和扁平油墨色组（多实体类型时启用）
const TYPE_COLORS: Record<string, { light: string; dark: string }> = {
  Concept: { light: "#615e57", dark: "#9e9b93" },
  Product: { light: "#4a6b82", dark: "#7fa4bd" },
  Operation: { light: "#c46d24", dark: "#e69145" },
  Organization: { light: "#3d5e70", dark: "#729ab0" },
  Person: { light: "#9e423d", dark: "#d1716b" },
  Location: { light: "#4f7068", dark: "#7ba69c" },
  Work: { light: "#8c7648", dark: "#bda675" },
  Resource: { light: "#8f5a3e", dark: "#bf886b" },
  Category: { light: "#7d7970", dark: "#aba79e" },
  Event: { light: "#6e607a", dark: "#9e8fad" },
  Date: { light: "#a39f96", dark: "#c2beb5" },
};
const DEFAULT_TYPE_COLOR = { light: "#615e57", dark: "#9e9b93" };

// 方案 A：Datawrapper 暖石墨单色阶（灰阶承担主体，仅核心枢纽点缀琥珀橙细外环）
const DEGREE_TIERS: NodeSwatch[] = [
  { key: "deg-0", label: "孤立", light: "#d4d1ca", dark: "#3a3b40" },
  { key: "deg-1", label: "外围", light: "#b2aea5", dark: "#57585e" },
  { key: "deg-2", label: "关联", light: "#827e75", dark: "#84837f" },
  { key: "deg-3", label: "骨干", light: "#45433e", dark: "#bfbdb7" },
  { key: "deg-4", label: "核心枢纽", light: "#111214", dark: "#f2f0eb", hubRing: true },
];

const isDarkTheme = computed(() => uiStore.themeMode === "dark");
const edgeBaseColor = computed(() => (isDarkTheme.value ? "#4c4e54" : "#b8b4ab"));
const nodeRingStroke = computed(() => (isDarkTheme.value ? "#151618" : "#f6f5f2"));
const hubAccentColor = computed(() => (isDarkTheme.value ? "#ff7b00" : "#e06e12"));

const useDegreeColoring = computed(() => {
  const unique = new Set(entities.value.map((e) => e.entity_type || "Concept"));
  return entities.value.length > 0 && unique.size <= 1;
});

const maxEntityDegree = computed(() => {
  let max = 0;
  for (const e of entities.value) {
    const d = e.link_count ?? e.degree ?? 0;
    if (d > max) max = d;
  }
  return max;
});

function degreeTierIndex(linkCount: number, maxDeg: number): number {
  if (linkCount <= 0) return 0;
  if (maxDeg <= 1) return 2;
  const ratio = Math.log1p(linkCount) / Math.log1p(maxDeg);
  if (ratio < 0.36) return 1;
  if (ratio < 0.60) return 2;
  if (ratio < 0.82) return 3;
  return 4;
}

function colorForEntityType(type?: string): string {
  const pair = (type && TYPE_COLORS[type]) || DEFAULT_TYPE_COLOR;
  return isDarkTheme.value ? pair.dark : pair.light;
}

function nodeAppearance(type: string, linkCount: number): { fill: string; isHub: boolean } {
  if (useDegreeColoring.value) {
    const idx = degreeTierIndex(linkCount, maxEntityDegree.value);
    const tier = DEGREE_TIERS[idx]!;
    return {
      fill: isDarkTheme.value ? tier.dark : tier.light,
      isHub: Boolean(tier.hubRing),
    };
  }
  return {
    fill: colorForEntityType(type),
    isHub: false,
  };
}

const loading = ref(false);
const graphRef = ref<HTMLDivElement | null>(null);
const entities = ref<GraphEntityNode[]>([]);
const relations = ref<GraphRelationEdge[]>([]);
const stats = ref<{
  total_entities: number;
  total_relations: number;
  visible_entities?: number;
  visible_relations?: number;
  isolated_count?: number;
}>({ total_entities: 0, total_relations: 0 });
const graphBackend = ref<string>("mysql");
const graphMode = ref<"overview" | "search" | "ego">("overview");
const egoCenterId = ref<string>("");

const filterQuery = ref("");
const searchQuery = ref("");
const sourceFilterId = ref<string>("");
const sortBy = ref<"degree" | "chunks" | "name">("degree");
const limitNodes = ref<number>(150);
const showIsolated = ref(true);
const showArrows = ref(true);
const showHulls = ref(true);
const detailLevel = ref<number>(GRAPH_DETAIL_MAX);
const searching = ref(false);
const searchChunks = ref<GraphSearchResponse["source_chunks"]>([]);

const readySources = ref<KnowledgeSourceItem[]>([]);
const graphGroups = ref<Array<{ key: string; name: string; count: number }>>([]);
const focusGroupKey = ref<string | null>(null);
const selectedNodeId = ref<string | null>(null);
const drawerVisible = ref(false);
const drawerLoading = ref(false);
const drawerDetail = ref<GraphEntityDetailResponse | null>(null);

const configOpen = ref(false);
const graphConfig = ref<GraphConfig | null>(null);
const rebuilding = ref(false);

const testOpen = ref(false);
const testSourceId = ref<string>("");
const testSampleChunks = ref(3);
const testingBuild = ref(false);
const testResult = ref<GraphTestBuildResult | null>(null);

const currentRatioPct = computed(() =>
  Math.round((graphConfig.value?.graph_chunk_ratio ?? 0.3) * 100),
);
const currentModeLabel = computed(() =>
  graphConfig.value?.extraction_mode === "two_stage" ? "两阶段" : "WeKnora 单阶段",
);
const backendBadge = computed(() => (graphBackend.value === "neo4j" ? "Neo4j" : "MySQL"));

const legendItems = computed(() => {
  if (!entities.value.length) {
    return { title: "", items: [] as Array<{ key: string; label: string; count: number; bg: string; hubRing?: boolean }> };
  }
  if (useDegreeColoring.value) {
    const counts = [0, 0, 0, 0, 0];
    const maxDeg = maxEntityDegree.value;
    for (const e of entities.value) {
      counts[degreeTierIndex(e.link_count ?? e.degree ?? 0, maxDeg)] += 1;
    }
    return {
      title: "连接度阶梯",
      items: DEGREE_TIERS.map((tier, idx) => ({
        key: tier.key,
        label: tier.label,
        count: counts[idx] ?? 0,
        bg: isDarkTheme.value ? tier.dark : tier.light,
        hubRing: tier.hubRing,
      })).filter((it) => it.count > 0),
    };
  }
  const counts = new Map<string, number>();
  for (const e of entities.value) {
    const t = e.entity_type || "Concept";
    counts.set(t, (counts.get(t) ?? 0) + 1);
  }
  return {
    title: "实体类型",
    items: [...counts.entries()]
      .sort((a, b) => b[1] - a[1])
      .slice(0, 8)
      .map(([t, cnt]) => ({ key: t, label: t, count: cnt, bg: colorForEntityType(t), hubRing: false })),
  };
});

const selectedTestSource = computed(
  () => readySources.value.find((s) => s.id === testSourceId.value) ?? null,
);
const selectedFullBuildEst = computed(() => {
  const total = selectedTestSource.value?.child_count ?? 0;
  if (!total) return 0;
  return Math.max(1, Math.min(total, Math.ceil(total * (currentRatioPct.value / 100))));
});

const drawerCanBloom = computed(() => {
  const d = drawerDetail.value?.entity;
  if (!d) return false;
  return (d.link_count ?? d.degree ?? 0) > 0;
});

// ─── 交互式 SVG 力导向图状态 ───
interface GNode {
  id: string;
  name: string;
  type: string;
  x: number;
  y: number;
  vx: number;
  vy: number;
  linkCount: number;
  pinned: boolean;
  labelWidth: number;
}
interface EdgeRef {
  line: SVGLineElement;
  label?: SVGTextElement;
  source: string;
  target: string;
  bidir: boolean;
}
interface NodeRef {
  g: SVGGElement;
  circle: SVGCircleElement;
  text: SVGTextElement;
  activeRing: SVGCircleElement;
  node: GNode;
}

let gNodes: GNode[] = [];
let gNodeRefs: NodeRef[] = [];
let gEdgeRefs: EdgeRef[] = [];
let gAdjacency = new Map<string, Set<string>>();
let gContours: Array<{ path: SVGPathElement; cluster: GraphCluster }> = [];
let gCaptions: Array<{ group: SVGGElement; cluster: GraphCluster; anchorId: string; width: number; priority: number }> = [];
let gGroupFocusers = new Map<string, () => void>();
let gAnimFrame = 0;
let gHoverLeaveTimer: ReturnType<typeof setTimeout> | null = null;
let gResizeObserver: ResizeObserver | null = null;
let gDisposePanZoom = () => {};
let gRefreshLabels = () => {};
let gSvg: SVGSVGElement | null = null;
let gPanZoom: {
  setScale: (s: number) => void;
  getScale: () => number;
  getTranslate: () => { x: number; y: number };
  flyTo: (x: number, y: number, s?: number, duration?: number) => void;
  fitAll: () => void;
} | null = null;
let gSavedViewport: { scale: number; x: number; y: number } | null = null;
let gFocusReturnViewport: { scale: number; x: number; y: number } | null = null;
let gFocusedIds = new Set<string>();
let gImportantIds = new Set<string>();
let gEdgeMarkersVisible = true;
let gLayoutClusters: GraphCluster[] = [];
let gLayoutPlacements = new Map<string, LayoutPlacement>();
let gLayoutBounds: GraphBounds | null = null;

function disposeGraph() {
  if (gAnimFrame) {
    cancelAnimationFrame(gAnimFrame);
    gAnimFrame = 0;
  }
  if (gHoverLeaveTimer) {
    clearTimeout(gHoverLeaveTimer);
    gHoverLeaveTimer = null;
  }
  gDisposePanZoom();
  gDisposePanZoom = () => {};
  gRefreshLabels = () => {};
  gPanZoom = null;
  gSvg = null;
}

function setEdgePositions(
  line: SVGLineElement,
  label: SVGTextElement | undefined,
  s: GNode,
  t: GNode,
) {
  const dx = t.x - s.x;
  const dy = t.y - s.y;
  const dist = Math.hypot(dx, dy) || 1;
  const ux = dx / dist;
  const uy = dy / dist;
  const margin = gEdgeMarkersVisible ? 5 : 0;
  const rS = graphNodeRadius(s.linkCount) + margin;
  const rT = graphNodeRadius(t.linkCount) + margin;
  const x1 = s.x + ux * rS;
  const y1 = s.y + uy * rS;
  const x2 = t.x - ux * rT;
  const y2 = t.y - uy * rT;
  line.setAttribute("x1", String(x1));
  line.setAttribute("y1", String(y1));
  line.setAttribute("x2", String(x2));
  line.setAttribute("y2", String(y2));
  if (label) {
    label.setAttribute("x", String((x1 + x2) / 2));
    label.setAttribute("y", String((y1 + y2) / 2 - 4));
  }
}

function applyHighlight(primaryId: string, hoverId?: string) {
  const neighbors = new Set<string>([primaryId]);
  for (const nb of gAdjacency.get(primaryId) ?? []) neighbors.add(nb);
  if (hoverId) {
    neighbors.add(hoverId);
    for (const nb of gAdjacency.get(hoverId) ?? []) neighbors.add(nb);
  }
  for (const nr of gNodeRefs) {
    const active = neighbors.has(nr.node.id);
    const isSel = nr.node.id === primaryId || nr.node.id === hoverId;
    nr.circle.style.opacity = active ? "1" : "0.18";
    nr.text.style.opacity = active ? "1" : "0.12";
    nr.activeRing.style.opacity = isSel ? "0.9" : "0";
  }
  for (const er of gEdgeRefs) {
    const hit =
      er.source === primaryId ||
      er.target === primaryId ||
      (hoverId ? er.source === hoverId || er.target === hoverId : false);
    er.line.setAttribute("stroke", hit ? "#ff7b00" : edgeBaseColor.value);
    er.line.setAttribute("stroke-width", hit ? "1.8" : "0.9");
    er.line.setAttribute("stroke-opacity", hit ? "0.92" : "0.1");
    if (showArrows.value && gEdgeMarkersVisible) {
      er.line.setAttribute("marker-end", hit ? "url(#kg-arrow-end-hl)" : "url(#kg-arrow-end)");
      if (er.bidir) {
        er.line.setAttribute(
          "marker-start",
          hit ? "url(#kg-arrow-start-hl)" : "url(#kg-arrow-start)",
        );
      }
    }
    if (er.label) {
      er.label.style.display = hit ? "block" : "none";
    }
  }
}

function clearHighlight() {
  const focusSet = gFocusedIds;
  for (const nr of gNodeRefs) {
    const inFocus = !focusSet.size || focusSet.has(nr.node.id);
    nr.circle.style.opacity = inFocus ? "1" : "0.2";
    nr.text.style.opacity = inFocus ? "1" : "0.15";
    nr.activeRing.style.opacity = "0";
  }
  for (const er of gEdgeRefs) {
    const inFocus =
      !focusSet.size || (focusSet.has(er.source) && focusSet.has(er.target));
    er.line.setAttribute("stroke", edgeBaseColor.value);
    er.line.setAttribute("stroke-width", "0.9");
    er.line.setAttribute("stroke-opacity", inFocus ? "0.48" : "0.08");
    if (showArrows.value && gEdgeMarkersVisible) {
      er.line.setAttribute("marker-end", "url(#kg-arrow-end)");
      if (er.bidir) er.line.setAttribute("marker-start", "url(#kg-arrow-start)");
    }
    if (er.label) er.label.style.display = "none";
  }
}

function renderGraph(opts: { preserveLayout?: boolean } = {}) {
  const container = graphRef.value;
  if (!container) return;
  const previousViewport =
    opts.preserveLayout && gPanZoom
      ? { scale: gPanZoom.getScale(), ...gPanZoom.getTranslate() }
      : undefined;
  const priorCoords = new Map<string, { x: number; y: number; pinned: boolean }>();
  if (opts.preserveLayout) {
    for (const n of gNodes) priorCoords.set(n.id, { x: n.x, y: n.y, pinned: n.pinned });
  }
  disposeGraph();
  gContours = [];
  gCaptions = [];
  gGroupFocusers = new Map();
  gFocusedIds.clear();
  focusGroupKey.value = null;
  gFocusReturnViewport = null;

  if (!entities.value.length) {
    container.innerHTML = "";
    gNodes = [];
    gNodeRefs = [];
    gEdgeRefs = [];
    gAdjacency = new Map();
    graphGroups.value = [];
    return;
  }

  const width = container.clientWidth || 880;
  const height = container.clientHeight || 540;
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.style.width = "100%";
  svg.style.height = "100%";
  svg.style.cursor = "grab";
  svg.style.userSelect = "none";
  container.innerHTML = "";
  container.appendChild(svg);
  gSvg = svg;

  const defs = document.createElementNS("http://www.w3.org/2000/svg", "defs");
  for (const [id, fill, isStart] of [
    ["kg-arrow-end", edgeBaseColor.value, false],
    ["kg-arrow-start", edgeBaseColor.value, true],
    ["kg-arrow-end-hl", "#ff7b00", false],
    ["kg-arrow-start-hl", "#ff7b00", true],
  ] as const) {
    const marker = document.createElementNS("http://www.w3.org/2000/svg", "marker");
    marker.setAttribute("id", id);
    marker.setAttribute("viewBox", "0 0 10 6");
    marker.setAttribute("refX", isStart ? "0" : "10");
    marker.setAttribute("refY", "3");
    marker.setAttribute("markerWidth", "8");
    marker.setAttribute("markerHeight", "6");
    marker.setAttribute("orient", "auto");
    const p = document.createElementNS("http://www.w3.org/2000/svg", "path");
    p.setAttribute("d", isStart ? "M10,0 L0,3 L10,6 L8,3 Z" : "M0,0 L10,3 L0,6 L2,3 Z");
    p.setAttribute("fill", fill);
    marker.appendChild(p);
    defs.appendChild(marker);
  }
  svg.appendChild(defs);

  const rootG = document.createElementNS("http://www.w3.org/2000/svg", "g");
  rootG.setAttribute("class", "kg-graph-root");
  svg.appendChild(rootG);

  const hullG = document.createElementNS("http://www.w3.org/2000/svg", "g");
  rootG.appendChild(hullG);
  const edgeG = document.createElementNS("http://www.w3.org/2000/svg", "g");
  edgeG.setAttribute("pointer-events", "none");
  rootG.appendChild(edgeG);
  const nodeG = document.createElementNS("http://www.w3.org/2000/svg", "g");
  rootG.appendChild(nodeG);
  const captionG = document.createElementNS("http://www.w3.org/2000/svg", "g");
  rootG.appendChild(captionG);

  const filteredEntities = showIsolated.value
    ? entities.value
    : entities.value.filter((e) => (e.link_count ?? e.degree ?? 0) > 0);
  const layoutInputs = filteredEntities.map((e) => ({
    id: e.id,
    name: e.name,
    entity_type: e.entity_type,
    link_count: e.link_count ?? e.degree ?? 0,
  }));
  const rawLinks = relations.value.map((r) => ({
    source: r.source_entity_id,
    target: r.target_entity_id,
  }));

  const layoutPrior = graphMode.value === "overview" ? new Map() : priorCoords;
  const layout = buildGraphLayout(layoutInputs, rawLinks, width, height, layoutPrior);
  gLayoutClusters = layout.clusters;
  gLayoutPlacements = layout.placements;

  const visibleIds =
    graphMode.value === "overview"
      ? graphDetailSlugs(layout.clusters, layout.placements, detailLevel.value)
      : new Set(filteredEntities.map((e) => e.id));
  const renderEntities = filteredEntities.filter((e) => visibleIds.has(e.id));
  const renderRels = relations.value.filter(
    (r) => visibleIds.has(r.source_entity_id) && visibleIds.has(r.target_entity_id),
  );

  const adj = new Map<string, Set<string>>();
  for (const r of renderRels) {
    if (!adj.has(r.source_entity_id)) adj.set(r.source_entity_id, new Set());
    if (!adj.has(r.target_entity_id)) adj.set(r.target_entity_id, new Set());
    adj.get(r.source_entity_id)!.add(r.target_entity_id);
    adj.get(r.target_entity_id)!.add(r.source_entity_id);
  }
  gAdjacency = adj;

  gImportantIds = new Set(
    [...renderEntities]
      .sort((a, b) => (b.link_count ?? b.degree ?? 0) - (a.link_count ?? a.degree ?? 0))
      .slice(0, Math.max(3, Math.min(18, Math.ceil(renderEntities.length / 8))))
      .map((e) => e.id),
  );

  const showClusterChrome =
    showHulls.value && graphMode.value === "overview" && detailLevel.value >= GRAPH_DETAIL_MAX;
  const groupsOut: Array<{ key: string; name: string; count: number }> = [];
  if (showClusterChrome) {
    const byIdMeta = new Map(renderEntities.map((e) => [e.id, e]));
    for (const cluster of layout.clusters) {
      if (cluster.ids.length < 3) continue;
      const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute("class", "kg-cluster-outline");
      path.setAttribute(
        "fill",
        isDarkTheme.value ? "rgba(242, 240, 235, 0.032)" : "rgba(17, 18, 20, 0.028)",
      );
      path.setAttribute(
        "stroke",
        isDarkTheme.value ? "rgba(242, 240, 235, 0.22)" : "rgba(17, 18, 20, 0.20)",
      );
      path.setAttribute("stroke-width", "1");
      path.setAttribute("stroke-dasharray", "4 4");
      path.setAttribute("vector-effect", "non-scaling-stroke");
      hullG.appendChild(path);
      gContours.push({ path, cluster });

      const anchorId = cluster.anchors[0] ?? cluster.representative;
      const anchorName = byIdMeta.get(anchorId)?.name ?? "";
      const focusCluster = () => {
        if (!gPanZoom) return;
        if (focusGroupKey.value === cluster.representative) {
          exitClusterFocus();
          return;
        }
        if (!focusGroupKey.value) {
          gFocusReturnViewport = { scale: gPanZoom.getScale(), ...gPanZoom.getTranslate() };
        }
        focusGroupKey.value = cluster.representative;
        gFocusedIds = new Set(cluster.ids);
        selectedNodeId.value = null;
        drawerVisible.value = false;
        clearHighlight();
        const members = new Set(cluster.ids);
        const pts = gNodes.filter((n) => members.has(n.id));
        if (pts.length) {
          const b = graphPointBounds(pts);
          const sc = Math.min(
            1.6,
            Math.max(
              0.4,
              Math.min(
                (width - 160) / Math.max(100, b.right - b.left),
                (height - 160) / Math.max(100, b.bottom - b.top),
              ),
            ),
          );
          gPanZoom.flyTo(
            width / 2 - ((b.left + b.right) / 2) * sc,
            height / 2 - ((b.top + b.bottom) / 2) * sc,
            sc,
          );
        }
      };
      gGroupFocusers.set(cluster.representative, focusCluster);
      if (anchorName) {
        groupsOut.push({
          key: cluster.representative,
          name: anchorName,
          count: cluster.ids.length,
        });
        const caption = document.createElementNS("http://www.w3.org/2000/svg", "g");
        caption.setAttribute("class", "kg-cluster-caption");
        caption.style.cursor = "pointer";
        const title = document.createElementNS("http://www.w3.org/2000/svg", "text");
        title.textContent = anchorName.length > 18 ? anchorName.slice(0, 18) + "…" : anchorName;
        title.setAttribute("text-anchor", "middle");
        title.setAttribute("font-size", "12.5");
        title.setAttribute("font-weight", "600");
        title.setAttribute("fill", "var(--td-text-color-primary)");
        const pill = document.createElementNS("http://www.w3.org/2000/svg", "rect");
        pill.setAttribute("fill", "var(--rh-card)");
        pill.setAttribute("stroke", "var(--rh-hairline-strong)");
        pill.setAttribute("stroke-width", "1");
        pill.setAttribute("rx", "0");
        caption.append(pill, title);
        captionG.appendChild(caption);
        const tw = Math.max(48, title.getComputedTextLength() || title.textContent.length * 12);
        pill.setAttribute("x", String(-tw / 2 - 10));
        pill.setAttribute("y", "-16");
        pill.setAttribute("width", String(tw + 20));
        pill.setAttribute("height", "22");
        caption.addEventListener("click", (e) => {
          e.stopPropagation();
          focusCluster();
        });
        gCaptions.push({
          group: caption,
          cluster,
          anchorId,
          width: tw + 20,
          priority: 10000 + cluster.ids.length,
        });
      }
    }
  }
  graphGroups.value = groupsOut;

  for (const sec of layout.sections) {
    const cap = document.createElementNS("http://www.w3.org/2000/svg", "text");
    cap.setAttribute("x", String(sec.left + 12));
    cap.setAttribute("y", String(sec.top + 18));
    cap.setAttribute("font-size", "12");
    cap.setAttribute("fill", "var(--td-text-color-secondary)");
    cap.setAttribute("pointer-events", "none");
    cap.textContent =
      sec.kind === "unlinked"
        ? `孤立节点 (${sec.count})`
        : `当前切片外仍有连接 (${sec.count})`;
    hullG.appendChild(cap);
  }

  const nodeMap = new Map<string, GNode>();
  gNodes = renderEntities.map((e) => {
    const prior = priorCoords.get(e.id);
    const p = layout.placements.get(e.id)!;
    const node: GNode = {
      id: e.id,
      name: e.name,
      type: e.entity_type || "Concept",
      x: prior?.x ?? p.x,
      y: prior?.y ?? p.y,
      vx: 0,
      vy: 0,
      linkCount: e.link_count ?? e.degree ?? 0,
      pinned: prior?.pinned ?? false,
      labelWidth: Math.min(e.name.length, 15) * 10,
    };
    nodeMap.set(node.id, node);
    return node;
  });

  const pairSet = new Set<string>();
  for (const r of renderRels) pairSet.add(`${r.source_entity_id}→${r.target_entity_id}`);
  const seenPairs = new Set<string>();
  const edgeRefs: EdgeRef[] = [];
  for (const r of renderRels) {
    const key =
      r.source_entity_id < r.target_entity_id
        ? `${r.source_entity_id}↔${r.target_entity_id}`
        : `${r.target_entity_id}↔${r.source_entity_id}`;
    if (seenPairs.has(key)) continue;
    seenPairs.add(key);
    const bidir = pairSet.has(`${r.target_entity_id}→${r.source_entity_id}`);
    const line = document.createElementNS("http://www.w3.org/2000/svg", "line");
    line.setAttribute("stroke", edgeBaseColor.value);
    line.setAttribute("stroke-width", "0.9");
    line.setAttribute("stroke-opacity", "0.48");
    line.setAttribute("stroke-linecap", "round");
    if (showArrows.value) {
      line.setAttribute("marker-end", "url(#kg-arrow-end)");
      if (bidir) line.setAttribute("marker-start", "url(#kg-arrow-start)");
    }
    edgeG.appendChild(line);

    const label = document.createElementNS("http://www.w3.org/2000/svg", "text");
    label.setAttribute("text-anchor", "middle");
    label.setAttribute("font-size", "9.5");
    label.setAttribute("fill", "var(--td-text-color-secondary)");
    label.setAttribute("class", "kg-edge-label");
    label.style.display = "none";
    label.textContent = r.relation_type.slice(0, 12);
    edgeG.appendChild(label);

    edgeRefs.push({ line, label, source: r.source_entity_id, target: r.target_entity_id, bidir });
  }

  const nodeRefs: NodeRef[] = [];
  for (const n of gNodes) {
    const g = document.createElementNS("http://www.w3.org/2000/svg", "g");
    g.style.cursor = "pointer";
    g.setAttribute("data-entity-id", n.id);
    const r = graphNodeRadius(n.linkCount);
    const { fill: col, isHub } = nodeAppearance(n.type, n.linkCount);

    const visNb = adj.get(n.id)?.size ?? 0;
    const hasHidden = n.linkCount > visNb && !(graphMode.value === "ego" && n.id === egoCenterId.value);
    if (isHub) {
      const hubRing = document.createElementNS("http://www.w3.org/2000/svg", "circle");
      hubRing.setAttribute("r", String(r + 3.5));
      hubRing.setAttribute("fill", "none");
      hubRing.setAttribute("stroke", hubAccentColor.value);
      hubRing.setAttribute("stroke-width", "1.6");
      hubRing.setAttribute("pointer-events", "none");
      g.appendChild(hubRing);
    } else if (hasHidden) {
      const expRing = document.createElementNS("http://www.w3.org/2000/svg", "circle");
      expRing.setAttribute("r", String(r + 2.8));
      expRing.setAttribute("fill", "none");
      expRing.setAttribute("stroke", col);
      expRing.setAttribute("stroke-width", "1");
      expRing.setAttribute("stroke-dasharray", "2 2.5");
      expRing.setAttribute("pointer-events", "none");
      expRing.style.opacity = "0.45";
      g.appendChild(expRing);
    }

    const activeRing = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    activeRing.setAttribute("r", String(r + (isHub ? 6 : 4.5)));
    activeRing.setAttribute("fill", "none");
    activeRing.setAttribute("stroke", hubAccentColor.value);
    activeRing.setAttribute("stroke-width", "1.8");
    activeRing.style.opacity = "0";
    activeRing.style.transition = "opacity 0.14s";
    g.appendChild(activeRing);

    const circle = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    circle.setAttribute("r", String(r));
    circle.setAttribute("fill", col);
    circle.setAttribute("stroke", nodeRingStroke.value);
    circle.setAttribute("stroke-width", "1.5");
    g.appendChild(circle);

    const text = document.createElementNS("http://www.w3.org/2000/svg", "text");
    text.setAttribute("text-anchor", "middle");
    text.setAttribute("dy", String(r + 13));
    text.setAttribute("font-size", "11");
    text.setAttribute("fill", "var(--td-text-color-primary)");
    text.setAttribute("pointer-events", "none");
    text.setAttribute("class", "kg-node-label");
    text.textContent = n.name.length > 15 ? n.name.slice(0, 15) + "…" : n.name;
    g.appendChild(text);

    // 悬停 ⊕ Bloom 快捷展开按钮（对存在隐藏邻居的节点显示）
    let bloomBtn: SVGGElement | null = null;
    if (hasHidden) {
      bloomBtn = document.createElementNS("http://www.w3.org/2000/svg", "g");
      bloomBtn.style.opacity = "0";
      bloomBtn.style.pointerEvents = "none";
      bloomBtn.style.transition = "opacity 0.15s";
      const bo = r + 6;
      const bx = Math.SQRT1_2 * bo;
      const by = -Math.SQRT1_2 * bo;
      const bg = document.createElementNS("http://www.w3.org/2000/svg", "circle");
      bg.setAttribute("cx", String(bx));
      bg.setAttribute("cy", String(by));
      bg.setAttribute("r", "7");
      bg.setAttribute("fill", "var(--td-bg-color-container)");
      bg.setAttribute("stroke", "var(--td-brand-color)");
      bg.setAttribute("stroke-width", "1.4");
      bloomBtn.appendChild(bg);
      for (const [x1, y1, x2, y2] of [
        [bx, by - 3.5, bx, by + 3.5],
        [bx - 3.5, by, bx + 3.5, by],
      ]) {
        const ln = document.createElementNS("http://www.w3.org/2000/svg", "line");
        ln.setAttribute("x1", String(x1));
        ln.setAttribute("y1", String(y1));
        ln.setAttribute("x2", String(x2));
        ln.setAttribute("y2", String(y2));
        ln.setAttribute("stroke", "var(--td-brand-color)");
        ln.setAttribute("stroke-width", "1.6");
        ln.setAttribute("stroke-linecap", "round");
        bloomBtn.appendChild(ln);
      }
      bloomBtn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        void bloomNeighbors(n.id);
      });
      g.appendChild(bloomBtn);
    }

    g.addEventListener("mouseenter", () => {
      if (gHoverLeaveTimer) {
        clearTimeout(gHoverLeaveTimer);
        gHoverLeaveTimer = null;
      }
      if (bloomBtn) {
        bloomBtn.style.opacity = "1";
        bloomBtn.style.pointerEvents = "auto";
      }
      applyHighlight(selectedNodeId.value || n.id, selectedNodeId.value ? n.id : undefined);
    });
    g.addEventListener("mouseleave", () => {
      if (bloomBtn) {
        bloomBtn.style.opacity = "0";
        bloomBtn.style.pointerEvents = "none";
      }
      if (gHoverLeaveTimer) clearTimeout(gHoverLeaveTimer);
      gHoverLeaveTimer = setTimeout(() => {
        gHoverLeaveTimer = null;
        if (selectedNodeId.value) applyHighlight(selectedNodeId.value);
        else clearHighlight();
      }, 60);
    });

    let clickTimer: ReturnType<typeof setTimeout> | null = null;
    g.addEventListener("click", (ev) => {
      ev.stopPropagation();
      if (ev.shiftKey) {
        if (clickTimer) {
          clearTimeout(clickTimer);
          clickTimer = null;
        }
        void bloomNeighbors(n.id);
        return;
      }
      if (clickTimer) clearTimeout(clickTimer);
      clickTimer = setTimeout(() => {
        clickTimer = null;
        selectedNodeId.value = n.id;
        applyHighlight(n.id);
        if (gPanZoom) {
          const sc = gPanZoom.getScale();
          gPanZoom.flyTo(width / 2 - n.x * sc - 160, height / 2 - n.y * sc, sc, 240);
        }
        void openEntityDrawer(n.id);
      }, 200);
    });

    g.addEventListener("dblclick", (ev) => {
      ev.stopPropagation();
      if (clickTimer) {
        clearTimeout(clickTimer);
        clickTimer = null;
      }
      void loadEgo(n.id);
    });

    // 节点拖拽与固定
    let dragging = false;
    let moved = false;
    let startPx = 0;
    let startPy = 0;
    let offX = 0;
    let offY = 0;
    const toWorld = (e: MouseEvent) => {
      const pt = svg.createSVGPoint();
      pt.x = e.clientX;
      pt.y = e.clientY;
      const ctm = rootG.getCTM()?.inverse();
      if (ctm) return pt.matrixTransform(ctm);
      return { x: e.clientX, y: e.clientY };
    };
    const onMove = (e: MouseEvent) => {
      if (!dragging) return;
      if (Math.hypot(e.clientX - startPx, e.clientY - startPy) > 4) moved = true;
      const wp = toWorld(e);
      n.x = wp.x - offX;
      n.y = wp.y - offY;
      n.vx = 0;
      n.vy = 0;
      g.setAttribute("transform", `translate(${n.x},${n.y})`);
      for (const er of edgeRefs) {
        if (er.source === n.id || er.target === n.id) {
          const sn = nodeMap.get(er.source);
          const tn = nodeMap.get(er.target);
          if (sn && tn) setEdgePositions(er.line, er.label, sn, tn);
        }
      }
      gRefreshLabels();
    };
    const onUp = () => {
      dragging = false;
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
    g.addEventListener("mousedown", (e) => {
      if (e.button !== 0) return;
      e.stopPropagation();
      dragging = true;
      moved = false;
      n.pinned = true;
      startPx = e.clientX;
      startPy = e.clientY;
      const wp = toWorld(e);
      offX = wp.x - n.x;
      offY = wp.y - n.y;
      window.addEventListener("mousemove", onMove);
      window.addEventListener("mouseup", onUp);
    });
    g.addEventListener(
      "click",
      (e) => {
        if (moved) {
          e.preventDefault();
          e.stopImmediatePropagation();
          moved = false;
        }
      },
      true,
    );

    nodeG.appendChild(g);
    nodeRefs.push({ g, circle, text, activeRing, node: n });
  }

  for (const nr of nodeRefs) {
    nr.node.labelWidth = Math.max(24, nr.text.getComputedTextLength() || nr.node.labelWidth);
  }

  gNodeRefs = nodeRefs;
  gEdgeRefs = edgeRefs;

  const updateContoursAndLabels = () => {
    const sc = gPanZoom?.getScale() ?? 1;
    const markersVis = showArrows.value && sc >= 0.7;
    if (markersVis !== gEdgeMarkersVisible) {
      gEdgeMarkersVisible = markersVis;
      for (const er of gEdgeRefs) {
        if (!markersVis) {
          er.line.removeAttribute("marker-end");
          er.line.removeAttribute("marker-start");
        } else {
          er.line.setAttribute("marker-end", "url(#kg-arrow-end)");
          if (er.bidir) er.line.setAttribute("marker-start", "url(#kg-arrow-start)");
        }
      }
    }
    for (const c of gContours) {
      const idSet = new Set(c.cluster.ids);
      const pts = gNodes
        .filter((n) => idSet.has(n.id))
        .map((n) => ({ x: n.x, y: n.y, radius: graphNodeRadius(n.linkCount) }));
      const d = graphClusterOutline(pts, sc);
      c.path.setAttribute("d", d);
    }
    for (const cap of gCaptions) {
      const idSet = new Set(cap.cluster.ids);
      const pts = gNodes.filter((n) => idSet.has(n.id));
      if (!pts.length) continue;
      const b = graphPointBounds(pts);
      cap.group.setAttribute("transform", `translate(${(b.left + b.right) / 2},${b.top - 22})`);
    }

    const labelInputs = gNodeRefs.map((nr) => {
      const r = graphNodeRadius(nr.node.linkCount);
      const halfW = (nr.node.labelWidth * 0.55) / Math.max(0.4, sc);
      return {
        id: nr.node.id,
        left: nr.node.x - halfW,
        right: nr.node.x + halfW,
        top: nr.node.y + r,
        bottom: nr.node.y + r + 16 / Math.max(0.4, sc),
        priority: nr.node.linkCount * 10 + (gImportantIds.has(nr.node.id) ? 500 : 0),
        required: nr.node.id === selectedNodeId.value || nr.node.id === egoCenterId.value,
      };
    });
    const visibleLabels = visibleGraphLabels(labelInputs);
    for (const nr of gNodeRefs) {
      nr.text.style.display =
        sc >= 0.48 || visibleLabels.has(nr.node.id) || nr.node.id === selectedNodeId.value
          ? "block"
          : "none";
      if (sc < 0.48 && !gImportantIds.has(nr.node.id) && nr.node.id !== selectedNodeId.value) {
        nr.text.style.display = "none";
      }
    }
  };
  gRefreshLabels = updateContoursAndLabels;

  // 平移与缩放
  const initial =
    previousViewport ??
    gSavedViewport ??
    initialGraphViewport(gNodes, width, height, gNodes[0]);
  gSavedViewport = null;
  let scale = initial.scale;
  let tx = initial.x;
  let ty = initial.y;
  let panning = false;
  let pStartX = 0;
  let pStartY = 0;
  let tStartX = 0;
  let tStartY = 0;

  const applyTransform = () => {
    rootG.setAttribute("transform", `translate(${tx},${ty}) scale(${scale})`);
  };
  applyTransform();

  let flyFrame = 0;
  const flyTo = (nx: number, ny: number, ns = scale, duration = 260) => {
    if (flyFrame) cancelAnimationFrame(flyFrame);
    const sx = tx;
    const sy = ty;
    const ss = scale;
    const t0 = performance.now();
    const step = (now: number) => {
      const p = Math.min(1, (now - t0) / duration);
      const ease = 1 - Math.pow(1 - p, 3);
      tx = sx + (nx - sx) * ease;
      ty = sy + (ny - sy) * ease;
      scale = ss + (ns - ss) * ease;
      applyTransform();
      if (p < 1) flyFrame = requestAnimationFrame(step);
      else updateContoursAndLabels();
    };
    flyFrame = requestAnimationFrame(step);
  };

  const fitAll = () => {
    if (!gNodes.length) return;
    const vp = initialGraphViewport(gNodes, width, height);
    flyTo(vp.x, vp.y, vp.scale, 280);
  };

  gPanZoom = {
    setScale: (s: number) => {
      const clamped = Math.max(0.2, Math.min(3.5, s));
      const cx = width / 2;
      const cy = height / 2;
      tx = cx - ((cx - tx) / scale) * clamped;
      ty = cy - ((cy - ty) / scale) * clamped;
      scale = clamped;
      applyTransform();
      updateContoursAndLabels();
    },
    getScale: () => scale,
    getTranslate: () => ({ x: tx, y: ty }),
    flyTo,
    fitAll,
  };

  const onDown = (e: MouseEvent) => {
    if (e.button !== 0) return;
    panning = true;
    pStartX = e.clientX;
    pStartY = e.clientY;
    tStartX = tx;
    tStartY = ty;
    svg.style.cursor = "grabbing";
  };
  const onMoveBg = (e: MouseEvent) => {
    if (!panning) return;
    tx = tStartX + (e.clientX - pStartX);
    ty = tStartY + (e.clientY - pStartY);
    applyTransform();
  };
  const onUpBg = () => {
    if (!panning) return;
    panning = false;
    svg.style.cursor = "grab";
  };
  const onWheel = (e: WheelEvent) => {
    e.preventDefault();
    const rect = svg.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;
    const factor = e.deltaY < 0 ? 1.14 : 0.88;
    const nextScale = Math.max(0.2, Math.min(3.5, scale * factor));
    tx = mx - ((mx - tx) / scale) * nextScale;
    ty = my - ((my - ty) / scale) * nextScale;
    scale = nextScale;
    applyTransform();
    updateContoursAndLabels();
  };
  const onBgClick = () => {
    selectedNodeId.value = null;
    clearHighlight();
  };

  svg.addEventListener("mousedown", onDown);
  svg.addEventListener("click", onBgClick);
  svg.addEventListener("wheel", onWheel, { passive: false });
  window.addEventListener("mousemove", onMoveBg);
  window.addEventListener("mouseup", onUpBg);
  gDisposePanZoom = () => {
    if (flyFrame) cancelAnimationFrame(flyFrame);
    svg.removeEventListener("mousedown", onDown);
    svg.removeEventListener("click", onBgClick);
    svg.removeEventListener("wheel", onWheel);
    window.removeEventListener("mousemove", onMoveBg);
    window.removeEventListener("mouseup", onUpBg);
  };

  // 绘制初始位置
  for (const nr of nodeRefs) {
    nr.g.setAttribute("transform", `translate(${nr.node.x},${nr.node.y})`);
  }
  for (const er of edgeRefs) {
    const sn = nodeMap.get(er.source);
    const tn = nodeMap.get(er.target);
    if (sn && tn) setEdgePositions(er.line, er.label, sn, tn);
  }
  updateContoursAndLabels();

  // 力导向模拟循环
  const retained = new Set(priorCoords.keys());
  let alpha = 1.0;
  let frame = 0;
  const linksForForce = renderRels.map((r) => ({
    source: r.source_entity_id,
    target: r.target_entity_id,
  }));
  const tick = () => {
    alpha *= 0.978;
    if (alpha < 0.025) {
      updateContoursAndLabels();
      gAnimFrame = 0;
      return;
    }
    stepGraphLayout(gNodes, linksForForce, gLayoutPlacements, alpha, retained);
    for (const nr of nodeRefs) {
      nr.g.setAttribute("transform", `translate(${nr.node.x},${nr.node.y})`);
    }
    for (const er of edgeRefs) {
      const sn = nodeMap.get(er.source);
      const tn = nodeMap.get(er.target);
      if (sn && tn) setEdgePositions(er.line, er.label, sn, tn);
    }
    if (++frame % 6 === 0) updateContoursAndLabels();
    gAnimFrame = requestAnimationFrame(tick);
  };
  gAnimFrame = requestAnimationFrame(tick);

  if (selectedNodeId.value && nodeMap.has(selectedNodeId.value)) {
    applyHighlight(selectedNodeId.value);
  }
  gLayoutBounds = graphPointBounds(gNodes);
  void gLayoutBounds;
  void gLayoutClusters;
}

function exitClusterFocus() {
  focusGroupKey.value = null;
  gFocusedIds.clear();
  clearHighlight();
  if (gFocusReturnViewport && gPanZoom) {
    gPanZoom.flyTo(gFocusReturnViewport.x, gFocusReturnViewport.y, gFocusReturnViewport.scale, 260);
    gFocusReturnViewport = null;
  }
}

function handleFocusGroup(key: string) {
  gGroupFocusers.get(key)?.();
}

function zoomBy(factor: number) {
  if (!gPanZoom) return;
  gPanZoom.setScale(gPanZoom.getScale() * factor);
}

function fitViewport() {
  gPanZoom?.fitAll();
}

async function loadGraph() {
  loading.value = true;
  graphMode.value = "overview";
  egoCenterId.value = "";
  searchChunks.value = [];
  selectedNodeId.value = null;
  try {
    const res = await getGraphOverview(props.kbId, filterQuery.value || undefined, limitNodes.value, {
      maxRelations: 500,
      includeIsolated: showIsolated.value,
      sortBy: sortBy.value,
      sourceId: sourceFilterId.value || undefined,
    });
    entities.value = res.entities ?? [];
    relations.value = res.relations ?? [];
    stats.value = res.stats ?? {
      total_entities: entities.value.length,
      total_relations: relations.value.length,
    };
    if (res.meta?.backend) graphBackend.value = String(res.meta.backend);
    await nextTick();
    renderGraph();
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "加载图谱失败");
  } finally {
    loading.value = false;
  }
}

async function loadEgo(entityId: string) {
  loading.value = true;
  try {
    const res = await getGraphEgo(props.kbId, entityId, {
      hops: 1,
      maxNodes: 60,
      maxRelations: 180,
    });
    if (!res.entities.length) {
      MessagePlugin.warning("未找到该实体的邻域");
      return;
    }
    entities.value = res.entities;
    relations.value = res.relations;
    graphMode.value = "ego";
    egoCenterId.value = String(res.meta?.center || entityId);
    selectedNodeId.value = egoCenterId.value;
    if (res.meta?.backend) graphBackend.value = String(res.meta.backend);
    searchChunks.value = res.source_chunks ?? [];
    await nextTick();
    renderGraph();
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "加载邻域子图失败");
  } finally {
    loading.value = false;
  }
}

async function bloomNeighbors(entityId: string) {
  try {
    const res = await getGraphEgo(props.kbId, entityId, {
      hops: 1,
      maxNodes: 40,
      maxRelations: 120,
    });
    const byId = new Map(entities.value.map((e) => [e.id, e]));
    let addedNodes = 0;
    for (const e of res.entities) {
      if (!byId.has(e.id)) {
        byId.set(e.id, e);
        addedNodes += 1;
      }
    }
    const relById = new Map(relations.value.map((r) => [r.id, r]));
    let addedEdges = 0;
    for (const r of res.relations) {
      if (!relById.has(r.id)) {
        relById.set(r.id, r);
        addedEdges += 1;
      }
    }
    if (!addedNodes && !addedEdges) {
      MessagePlugin.info("该节点的可加载邻居均已在画布中");
      return;
    }
    entities.value = [...byId.values()];
    relations.value = [...relById.values()];
    await nextTick();
    renderGraph({ preserveLayout: true });
    MessagePlugin.success(`已展开 ${addedNodes} 个新节点、${addedEdges} 条新关系`);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "展开邻居失败");
  }
}

async function openEntityDrawer(entityId: string) {
  drawerVisible.value = true;
  drawerLoading.value = true;
  drawerDetail.value = null;
  try {
    drawerDetail.value = await getGraphEntityDetail(props.kbId, entityId, 12);
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "加载实体详情失败");
  } finally {
    drawerLoading.value = false;
  }
}

async function runGraphSearch() {
  if (!searchQuery.value.trim()) {
    await loadGraph();
    return;
  }
  searching.value = true;
  selectedNodeId.value = null;
  try {
    const res = await searchGraph(props.kbId, {
      query: searchQuery.value.trim(),
      hops: graphConfig.value?.graph_hops ?? 2,
      max_nodes: 50,
      max_relations: 160,
    });
    entities.value = res.entities ?? [];
    relations.value = res.relations ?? [];
    searchChunks.value = res.source_chunks ?? [];
    graphMode.value = "search";
    egoCenterId.value = "";
    await nextTick();
    renderGraph();
    MessagePlugin.success(
      `召回 ${entities.value.length} 个实体，${relations.value.length} 条关系，${searchChunks.value.length} 条证据切片`,
    );
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "图谱检索失败");
  } finally {
    searching.value = false;
  }
}

async function loadMeta() {
  try {
    const [cfg, srcs] = await Promise.all([
      getGraphConfig(props.kbId),
      listSources(props.kbId, 0, 100, true),
    ]);
    graphConfig.value = cfg;
    if (cfg.graph_backend) graphBackend.value = cfg.graph_backend;
    readySources.value = srcs
      .filter((s) => s.status === "ready")
      .sort((a, b) => (a.child_count ?? 0) - (b.child_count ?? 0));
    if (!testSourceId.value && readySources.value.length) {
      testSourceId.value = readySources.value[0]!.id;
    }
  } catch {
    // 保留默认状态
  }
}

async function openTestBuild() {
  testOpen.value = true;
  testResult.value = null;
  await loadMeta();
}

async function runTestBuild() {
  if (!testSourceId.value) {
    MessagePlugin.warning("请先选择一份已就绪文档");
    return;
  }
  testingBuild.value = true;
  testResult.value = null;
  try {
    const res = await testBuildGraph(props.kbId, {
      source_id: testSourceId.value,
      sample_chunks: testSampleChunks.value,
    });
    testResult.value = res;
    MessagePlugin.success(
      `测试构建完成：抽样 ${res.chunks_processed}/${res.chunks_sampled} 块，预览 ${res.entities.length} 个实体 / ${res.relations.length} 条关系`,
    );
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "测试构建失败");
  } finally {
    testingBuild.value = false;
  }
}

async function confirmFullSourceBuild(sourceId: string) {
  rebuilding.value = true;
  try {
    const res = await rebuildSourceGraph(props.kbId, sourceId);
    if (res.job) kbJobsStore.trackJob(res.job);
    else void kbJobsStore.refresh(true);
    MessagePlugin.info(
      res.already_running
        ? "当前文档已在构建图谱，已接入实时进度"
        : `已提交当前文档图谱构建（每篇均匀抽样 ${currentRatioPct.value}%），正在跟踪进度`,
    );
    testOpen.value = false;
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "提交构建失败");
  } finally {
    rebuilding.value = false;
  }
}

async function confirmFullKbBuild() {
  rebuilding.value = true;
  try {
    const res = await rebuildGraph(props.kbId);
    if (res.job) kbJobsStore.trackJob(res.job);
    else void kbJobsStore.refresh(true);
    if (res.already_running) {
      MessagePlugin.info("已有全量图谱重建任务正在运行，已接入实时进度");
    } else if (res.status === "queued") {
      MessagePlugin.info(
        `已提交整库图谱构建任务（${currentModeLabel.value} · 每篇均匀抽样 ${currentRatioPct.value}%）`,
      );
    } else {
      MessagePlugin.success("知识图谱构建完成");
    }
    testOpen.value = false;
    await loadGraph();
  } catch (err) {
    MessagePlugin.error(err instanceof ApiError ? err.message : "图谱构建失败");
  } finally {
    rebuilding.value = false;
  }
}

function handleRebuild() {
  const dlg = DialogPlugin.confirm({
    header: `重建知识图谱（${currentModeLabel.value} · 每篇抽样 ${currentRatioPct.value}%）`,
    body: `将清空旧图谱并按均匀抽样对每篇已就绪文档最多抽取 ${currentRatioPct.value}% 切片重建（后端：${backendBadge.value}）。确认执行吗？`,
    confirmBtn: "确认重建",
    onConfirm: async () => {
      dlg.destroy();
      await confirmFullKbBuild();
    },
  });
}

function onConfigSaved(saved: GraphConfig) {
  graphConfig.value = saved;
  if (saved.graph_backend) graphBackend.value = saved.graph_backend;
}

watch(detailLevel, () => {
  if (graphMode.value === "overview") renderGraph({ preserveLayout: true });
});
watch([showArrows, showHulls], () => {
  renderGraph({ preserveLayout: true });
});
watch(showIsolated, () => {
  void loadGraph();
});
watch(
  () => uiStore.themeMode,
  () => {
    if (entities.value.length) renderGraph({ preserveLayout: true });
  },
);
watch(
  () => kbJobsStore.graphCompletedSeq,
  () => {
    void loadGraph();
  },
);

onMounted(() => {
  void loadMeta();
  void loadGraph();
  if (graphRef.value && typeof ResizeObserver !== "undefined") {
    gResizeObserver = new ResizeObserver(() => {
      if (entities.value.length && gSvg && graphRef.value) {
        const w = graphRef.value.clientWidth || 880;
        const h = graphRef.value.clientHeight || 540;
        gSvg.setAttribute("viewBox", `0 0 ${w} ${h}`);
      }
    });
    gResizeObserver.observe(graphRef.value);
  }
});

onBeforeUnmount(() => {
  disposeGraph();
  gResizeObserver?.disconnect();
  gResizeObserver = null;
});
</script>

<template>
  <div class="graph-view">
    <div class="toolbar">
      <div class="toolbar-left">
        <t-tag theme="primary" variant="light">
          实体 {{ stats.total_entities }} · 关系 {{ stats.total_relations }}
        </t-tag>
        <t-tag size="small" :theme="graphBackend === 'neo4j' ? 'success' : 'default'" variant="outline">
          {{ backendBadge }}
        </t-tag>
        <t-tag v-if="stats.visible_entities != null && stats.visible_entities < stats.total_entities" size="small" variant="light">
          当前展示 Top {{ stats.visible_entities }} 枢纽 / {{ stats.visible_relations ?? 0 }} 边
        </t-tag>
        <t-select
          v-model="sourceFilterId"
          clearable
          placeholder="全部文档"
          class="doc-filter"
          @change="loadGraph"
        >
          <t-option v-for="s in readySources" :key="s.id" :value="s.id" :label="s.filename" />
        </t-select>
        <t-input
          v-model="filterQuery"
          placeholder="按实体名过滤…"
          clearable
          class="filter-box"
          @enter="loadGraph"
          @clear="loadGraph"
        />
        <t-input
          v-model="searchQuery"
          placeholder="多跳子图检索…"
          clearable
          class="search-box"
          @enter="runGraphSearch"
          @clear="loadGraph"
        />
        <t-button variant="outline" :loading="searching" @click="runGraphSearch">子图检索</t-button>
        <t-button v-if="graphMode !== 'overview'" variant="text" theme="primary" @click="loadGraph">
          返回总览
        </t-button>
      </div>
      <div class="toolbar-right">
        <t-button variant="outline" @click="configOpen = true">ExtractConfig 配置</t-button>
        <t-button theme="primary" variant="outline" @click="openTestBuild">测试构建</t-button>
        <t-button
          variant="outline"
          :loading="rebuilding"
          :disabled="Boolean(activeGraphJob)"
          @click="handleRebuild"
        >
          {{ activeGraphJob ? `构建中 ${activeGraphJob.percent}%` : `重建 (${currentRatioPct}%)` }}
        </t-button>
        <t-button variant="outline" :loading="loading" @click="loadGraph">刷新</t-button>
      </div>
    </div>

    <div class="canvas-controls">
      <div class="ctrl-group">
        <t-select v-model="sortBy" size="small" style="width: 112px" @change="loadGraph">
          <t-option value="degree" label="按度数排序" />
          <t-option value="chunks" label="按证据数" />
          <t-option value="name" label="按名称" />
        </t-select>
        <t-select v-model="limitNodes" size="small" style="width: 112px" @change="loadGraph">
          <t-option :value="80" label="Top 80" />
          <t-option :value="150" label="Top 150" />
          <t-option :value="250" label="Top 250" />
        </t-select>
        <div v-if="graphMode === 'overview'" class="detail-slider-wrap">
          <span class="ctrl-label">层级细节</span>
          <t-slider v-model="detailLevel" :min="0" :max="GRAPH_DETAIL_MAX" :step="1" style="width: 90px" />
        </div>
        <t-checkbox v-model="showIsolated">孤立点</t-checkbox>
        <t-checkbox v-model="showArrows">箭头</t-checkbox>
        <t-checkbox v-if="graphMode === 'overview'" v-model="showHulls">社区轮廓</t-checkbox>
      </div>
      <div class="ctrl-group">
        <span class="ctrl-hint">拖拽节点 · 滚轮缩放 · 单击详情 · 双击聚焦 · Shift+单击展开邻居</span>
        <t-button size="small" variant="text" @click="zoomBy(0.8)">－</t-button>
        <t-button size="small" variant="text" @click="zoomBy(1.25)">＋</t-button>
        <t-button size="small" variant="outline" @click="fitViewport">适应画布</t-button>
      </div>
    </div>

    <div v-if="activeGraphJob" class="graph-progress-card">
      <div class="graph-progress-head">
        <span>{{ activeGraphJob.message || "正在构建知识图谱…" }}</span>
        <span class="graph-progress-meta">
          <template v-if="activeGraphJob.total > 0">
            {{ activeGraphJob.current }}/{{ activeGraphJob.total }} 块
          </template>
          <template v-if="activeGraphJob.metrics?.entities || activeGraphJob.metrics?.relations">
            · {{ activeGraphJob.metrics.entities ?? 0 }} 实体 / {{ activeGraphJob.metrics.relations ?? 0 }} 关系
          </template>
          <template v-if="activeGraphEta"> · 预计剩余 {{ activeGraphEta }}</template>
        </span>
      </div>
      <t-progress :percentage="activeGraphJob.percent" status="active" size="small" />
    </div>

    <t-loading :loading="loading">
      <EmptyState
        v-if="!entities.length && !loading"
        icon="share"
        title="暂无知识图谱数据"
        description="点击右上角「ExtractConfig 配置」设置关系标签并开启抽取，或点击「重建」生成实体关系网络"
      />
      <div v-show="entities.length > 0" class="graph-stage">
        <div ref="graphRef" class="graph-canvas-host" />

        <!-- 左下角图例（多类型按实体类型，单类型按连接度谱系渐变） -->
        <div v-if="legendItems.items.length" class="graph-legend">
          <div class="legend-title">{{ legendItems.title }}</div>
          <div class="legend-grid">
            <div v-for="it in legendItems.items" :key="it.key" class="legend-item">
              <span
                class="legend-dot"
                :class="{ 'is-hub': it.hubRing }"
                :style="{ background: it.bg }"
              />
              <span>{{ it.label }}</span>
              <span class="legend-cnt">{{ it.count }}</span>
            </div>
          </div>
        </div>

        <!-- 右上角社区聚焦列表 -->
        <div v-if="graphGroups.length" class="graph-clusters-panel">
          <div class="clusters-head">
            <span>社区分组</span>
            <t-button v-if="focusGroupKey" size="small" variant="text" @click="exitClusterFocus">退出聚焦</t-button>
          </div>
          <button
            v-for="grp in graphGroups.slice(0, 8)"
            :key="grp.key"
            type="button"
            class="cluster-btn"
            :class="{ active: focusGroupKey === grp.key }"
            @click="handleFocusGroup(grp.key)"
          >
            <span class="cluster-name">{{ grp.name }}</span>
            <span class="cluster-cnt">{{ grp.count }}</span>
          </button>
        </div>
      </div>
    </t-loading>

    <div v-if="searchChunks.length" class="chunk-evidence-box">
      <div class="chunk-evidence-title">关联原文证据切片 ({{ searchChunks.length }})</div>
      <div class="chunk-evidence-grid">
        <div v-for="sc in searchChunks" :key="sc.chunk_id" class="chunk-evidence-card">
          <div class="chunk-evidence-head">
            <strong>{{ sc.filename || "来源文档" }}</strong>
            <t-tag v-if="sc.page" size="small" variant="light">第 {{ sc.page }} 页</t-tag>
          </div>
          <p>{{ sc.content }}</p>
        </div>
      </div>
    </div>

    <!-- 右侧实体详情抽屉（对齐 WeKnora Wiki Graph Drawer） -->
    <t-drawer
      v-model:visible="drawerVisible"
      :header="drawerDetail?.entity.name || '实体详情'"
      size="440px"
      placement="right"
      :show-overlay="false"
      :footer="false"
      destroy-on-close
    >
      <t-loading :loading="drawerLoading">
        <template v-if="drawerDetail">
          <div class="drawer-meta-bar">
            <t-tag size="small" theme="primary" variant="light">{{ drawerDetail.entity.entity_type }}</t-tag>
            <span class="meta-num">关联边 {{ drawerDetail.entity.link_count ?? drawerDetail.entity.degree ?? 0 }}</span>
            <span class="meta-num">证据切片 {{ drawerDetail.source_chunks.length }}</span>
            <div class="drawer-actions">
              <t-button
                size="small"
                variant="outline"
                :disabled="!drawerCanBloom"
                @click="bloomNeighbors(drawerDetail.entity.id)"
              >
                展开邻居
              </t-button>
              <t-button
                size="small"
                theme="primary"
                variant="outline"
                @click="loadEgo(drawerDetail.entity.id)"
              >
                设为中心
              </t-button>
            </div>
          </div>

          <div v-if="drawerDetail.entity.attributes?.length" class="drawer-section">
            <h4>实体属性（Attributes）</h4>
            <ul class="attr-list">
              <li v-for="(attr, idx) in drawerDetail.entity.attributes" :key="idx">{{ attr }}</li>
            </ul>
          </div>
          <div v-else-if="drawerDetail.entity.description" class="drawer-section">
            <h4>实体描述</h4>
            <p class="drawer-desc">{{ drawerDetail.entity.description }}</p>
          </div>

          <div v-if="drawerDetail.out_relations.length" class="drawer-section">
            <h4>出边关系 ({{ drawerDetail.out_relations.length }})</h4>
            <div class="rel-list">
              <button
                v-for="r in drawerDetail.out_relations"
                :key="r.id"
                type="button"
                class="rel-item"
                @click="openEntityDrawer(r.target_entity_id)"
              >
                <span>—[<strong>{{ r.relation_type }}</strong>]→ {{ r.target_name }}</span>
                <span class="rel-w">{{ r.weight.toFixed(1) }}</span>
              </button>
            </div>
          </div>

          <div v-if="drawerDetail.in_relations.length" class="drawer-section">
            <h4>入边关系 ({{ drawerDetail.in_relations.length }})</h4>
            <div class="rel-list">
              <button
                v-for="r in drawerDetail.in_relations"
                :key="r.id"
                type="button"
                class="rel-item"
                @click="openEntityDrawer(r.source_entity_id)"
              >
                <span>{{ r.source_name }} —[<strong>{{ r.relation_type }}</strong>]→</span>
                <span class="rel-w">{{ r.weight.toFixed(1) }}</span>
              </button>
            </div>
          </div>

          <div v-if="drawerDetail.source_chunks.length" class="drawer-section">
            <h4>来源证据切片 ({{ drawerDetail.source_chunks.length }})</h4>
            <div v-for="sc in drawerDetail.source_chunks" :key="sc.chunk_id" class="drawer-chunk">
              <div class="chunk-evidence-head">
                <strong>{{ sc.filename || "来源文档" }}</strong>
                <t-tag v-if="sc.page" size="small" variant="outline">P{{ sc.page }}</t-tag>
              </div>
              <p>{{ sc.content }}</p>
            </div>
          </div>
        </template>
      </t-loading>
    </t-drawer>

    <GraphConfigDrawer v-model:visible="configOpen" :kb-id="kbId" @saved="onConfigSaved" />

    <!-- 测试构建对话框（只读小样本预览） -->
    <t-dialog
      v-model:visible="testOpen"
      header="图谱测试构建（只读预览，不写入数据库）"
      width="680px"
      :footer="false"
    >
      <div class="test-build-body">
        <t-alert
          theme="info"
          :message="`当前为「${currentModeLabel}」模式。先对少量切片做测试抽取并预览效果，满意后再执行均匀抽样构建（${currentRatioPct}%）。`"
          class="mb-12"
        />
        <div class="test-form-row">
          <t-select v-model="testSourceId" placeholder="选择文档" style="flex: 1">
            <t-option
              v-for="s in readySources"
              :key="s.id"
              :value="s.id"
              :label="`${s.filename}（${s.child_count ?? 0} 子块）`"
            />
          </t-select>
          <t-input-number v-model="testSampleChunks" :min="1" :max="10" style="width: 120px" />
          <t-button theme="primary" :loading="testingBuild" @click="runTestBuild">开始测试抽取</t-button>
        </div>
        <div v-if="selectedTestSource" class="test-est-note">
          当前文档共 {{ selectedTestSource.child_count ?? 0 }} 子块；按 {{ currentRatioPct }}% 均匀抽样预计需抽取 {{ selectedFullBuildEst }} 块。
        </div>
        <div v-if="testResult" class="test-result-box">
          <div class="test-summary">
            抽样 {{ testResult.chunks_processed }}/{{ testResult.chunks_sampled }} 块
            <template v-if="testResult.chunks_declined"> · 拒答跳过 {{ testResult.chunks_declined }}</template>
            · 耗时 {{ testResult.elapsed_sec }}s
            <template v-if="testResult.estimated_full_minutes"> · 预计全量约 {{ testResult.estimated_full_minutes }} 分钟</template>
          </div>
          <div class="test-entities">
            <t-tag v-for="ent in testResult.entities.slice(0, 30)" :key="ent.title" size="small" variant="light">
              {{ ent.title }}
            </t-tag>
          </div>
          <ul v-if="testResult.relations.length" class="test-rels">
            <li v-for="(rel, idx) in testResult.relations.slice(0, 20)" :key="idx">
              {{ rel.source }} —[{{ rel.description }}]→ {{ rel.target }}
            </li>
          </ul>
          <div class="test-actions">
            <t-button
              theme="primary"
              variant="outline"
              :loading="rebuilding"
              @click="confirmFullSourceBuild(testResult.source_id)"
            >
              仅构建当前文档
            </t-button>
            <t-button theme="primary" :loading="rebuilding" @click="confirmFullKbBuild">
              全量重建整库
            </t-button>
          </div>
        </div>
      </div>
    </t-dialog>
  </div>
</template>

<style scoped lang="less">
.toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}
.toolbar-left,
.toolbar-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.doc-filter {
  width: 170px;
}
.filter-box {
  width: 145px;
}
.search-box {
  width: 165px;
}
.canvas-controls {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 6px 10px;
  margin-bottom: 10px;
  border: 1px solid var(--td-component-stroke);
  border-radius: var(--app-radius-md);
  background: var(--td-bg-color-secondarycontainer);
  font-size: 12px;
}
.ctrl-group {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.detail-slider-wrap {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding-right: 10px;
}
.ctrl-label,
.ctrl-hint {
  font-size: 11.5px;
  color: var(--td-text-color-secondary);
}
.graph-progress-card {
  margin-bottom: 10px;
  padding: 10px 12px;
  border: 1px solid var(--td-component-stroke);
  border-radius: var(--app-radius-md);
  background: var(--td-bg-color-secondarycontainer);
}
.graph-progress-head {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12.5px;
  margin-bottom: 6px;
}
.graph-progress-meta {
  font-size: 12px;
  color: var(--td-text-color-secondary);
}
.graph-stage {
  position: relative;
  border: 1px solid var(--rh-hairline-strong);
  background: var(--rh-card);
  background-image:
    linear-gradient(to right, var(--rh-grid-line) 1px, transparent 1px),
    linear-gradient(to bottom, var(--rh-grid-line) 1px, transparent 1px);
  background-size: 36px 36px;
  overflow: hidden;
  height: 540px;
}
.graph-canvas-host {
  width: 100%;
  height: 100%;
}
:deep(.kg-cluster-outline) {
  opacity: 0.45;
  transition: opacity 0.2s;
}
:deep(.kg-node-label),
:deep(.kg-edge-label) {
  text-shadow:
    0 1px 3px var(--td-bg-color-container),
    0 -1px 3px var(--td-bg-color-container),
    1px 0 3px var(--td-bg-color-container),
    -1px 0 3px var(--td-bg-color-container);
}
.graph-legend {
  position: absolute;
  left: 12px;
  bottom: 12px;
  padding: 8px 10px;
  background: color-mix(in srgb, var(--rh-card) 92%, transparent);
  border: 1px solid var(--rh-hairline-strong);
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-width: 340px;
  font-size: 11px;
  backdrop-filter: blur(4px);
}
.legend-title {
  font-family: var(--app-font-family-mono);
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.06em;
  color: var(--rh-mute);
}
.legend-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 5px 12px;
}
.legend-item {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--rh-ink-soft);
}
.legend-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;

  &.is-hub {
    box-shadow: 0 0 0 1.5px var(--rh-card), 0 0 0 3px #e06e12;
  }
}
:root[theme-mode="dark"] .legend-dot.is-hub {
  box-shadow: 0 0 0 1.5px var(--rh-card), 0 0 0 3px #ff7b00;
}
.legend-cnt {
  font-family: var(--app-font-family-mono);
  font-size: 10.5px;
  color: var(--rh-mute);
  font-variant-numeric: tabular-nums;
}
.graph-clusters-panel {
  position: absolute;
  top: 12px;
  right: 12px;
  width: 185px;
  padding: 8px;
  border-radius: var(--app-radius-md);
  background: color-mix(in srgb, var(--td-bg-color-container) 92%, transparent);
  border: 1px solid var(--td-component-stroke);
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.clusters-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--td-text-color-secondary);
  padding: 0 4px 4px;
}
.cluster-btn {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 6px;
  width: 100%;
  border: 1px solid transparent;
  background: transparent;
  padding: 4px 6px;
  border-radius: var(--app-radius-sm);
  font-size: 12px;
  color: var(--td-text-color-primary);
  cursor: pointer;
  &:hover,
  &.active {
    background: var(--td-bg-color-secondarycontainer);
    border-color: var(--td-brand-color);
  }
}
.cluster-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cluster-cnt {
  font-size: 11px;
  color: var(--td-text-color-placeholder);
}
.drawer-meta-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.meta-num {
  font-size: 12px;
  color: var(--td-text-color-secondary);
}
.drawer-actions {
  margin-left: auto;
  display: flex;
  gap: 6px;
}
.drawer-section {
  margin-bottom: 16px;
  h4 {
    margin: 0 0 8px;
    font-size: 12.5px;
    color: var(--td-text-color-secondary);
  }
}
.attr-list {
  margin: 0;
  padding-left: 18px;
  font-size: 12.5px;
  line-height: 1.6;
}
.drawer-desc {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.6;
}
.rel-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.rel-item {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  width: 100%;
  text-align: left;
  padding: 6px 8px;
  border-radius: var(--app-radius-sm);
  border: 1px solid var(--td-component-stroke);
  background: var(--td-bg-color-secondarycontainer);
  font-size: 12px;
  cursor: pointer;
  &:hover {
    border-color: var(--td-brand-color);
  }
}
.rel-w {
  font-size: 11px;
  color: var(--td-text-color-placeholder);
}
.drawer-chunk,
.chunk-evidence-card {
  padding: 8px 10px;
  border-radius: var(--app-radius-sm);
  border: 1px solid var(--td-component-stroke);
  background: var(--td-bg-color-secondarycontainer);
  margin-bottom: 8px;
  p {
    margin: 4px 0 0;
    font-size: 12px;
    line-height: 1.55;
    color: var(--td-text-color-secondary);
    white-space: pre-wrap;
  }
}
.chunk-evidence-box {
  margin-top: 14px;
}
.chunk-evidence-title {
  font-size: 13px;
  font-weight: 600;
  margin-bottom: 8px;
}
.chunk-evidence-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  gap: 10px;
}
.chunk-evidence-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  font-size: 12px;
}
.mb-12 {
  margin-bottom: 12px;
}
.test-form-row {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}
.test-est-note {
  margin-top: 8px;
  font-size: 12px;
  color: var(--td-text-color-secondary);
}
.test-result-box {
  margin-top: 12px;
  padding: 10px 12px;
  border: 1px solid var(--td-component-stroke);
  border-radius: var(--app-radius-md);
  background: var(--td-bg-color-secondarycontainer);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.test-summary {
  font-size: 12.5px;
  font-weight: 600;
}
.test-entities {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.test-rels {
  margin: 0;
  padding-left: 18px;
  font-size: 12px;
  line-height: 1.55;
}
.test-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
</style>
