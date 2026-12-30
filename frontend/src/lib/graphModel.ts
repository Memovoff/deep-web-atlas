import Graph from 'graphology';
import forceAtlas2 from 'graphology-layout-forceatlas2';
import { DEFAULT_STYLES } from 'sigma';
import {
  extremityArrow,
  layerDashed,
  layerFill,
  layerPlain,
  pathCurved,
  sdfCircle,
  sdfSquare,
} from 'sigma/rendering';
import type { EdgeStyle, GraphEdge, GraphNode, GraphResponse, NodeType, Theme } from '../api/types';
import { GRAPH_PALETTES, compareColor, degreeColor, edgeColor, edgeTypeLabel, nodeColor } from './labels';
import { shortTitle } from './format';

export interface XY {
  x: number;
  y: number;
}

export const NODE_SIZE: Record<NodeType, number> = {
  DOMAIN: 15,
  WEBSITE: 13,
  PAGE: 8,
  PROJECT: 13,
  ORGANIZATION: 12,
  COMMUNITY: 12,
  TOPIC: 14,
  PERSON: 11,
  CLUSTER: 22,
};

const EDGE_SIZE: Record<EdgeStyle, number> = {
  link: 2.0,
  structural: 1.05,
  semantic: 1.65,
  hypothesis: 1.5,
};

// [dashSize, gapSize] in pixels for Sigma's dashed layer; 0 = solid (layer transparent, plain shows through).
export const EDGE_DASH: Record<EdgeStyle, [number, number]> = {
  link: [0, 0],
  structural: [1.2, 3.4],
  semantic: [7.5, 5],
  hypothesis: [2.6, 4],
};

/** Stable initial placement when a sheet has no layout yet (golden-angle spiral). */
export function initialPosition(index: number): XY {
  const angle = index * 2.399963229728653;
  const radius = 10 + 9 * Math.sqrt(index + 0.5);
  return { x: Math.cos(angle) * radius, y: Math.sin(angle) * radius };
}

export interface GraphBuildResult {
  graph: Graph;
  nodesById: Map<string, GraphNode>;
  edgeByKey: Map<string, GraphEdge>;
}

export interface BuildGraphOptions {
  data: GraphResponse;
  theme: Theme;
  /**
   * Persistent, mutable layout cache for the current sheet (scope).
   * Existing nodes keep their coordinates; only newcomers are placed incrementally,
   * so filtering, regrouping and refreshes never make the map jump.
   */
  positions: Map<string, XY>;
  /** Color nodes on a low → mid → high degree scale. */
  degreeHeatmap?: boolean;
}

function average(values: XY[]): XY | null {
  if (!values.length) return null;
  let x = 0;
  let y = 0;
  for (const value of values) {
    x += value.x;
    y += value.y;
  }
  return { x: x / values.length, y: y / values.length };
}

/**
 * Convert the API graph into a Graphology directed multigraph ready for Sigma.
 * ForceAtlas2 runs once for the first layout of a sheet; afterwards new nodes are
 * placed next to their already positioned neighbours (or the centroid).
 */
export function buildAtlasGraph({
  data,
  theme,
  positions,
  degreeHeatmap = false,
}: BuildGraphOptions): GraphBuildResult {
  const graph = new Graph({ multi: true, type: 'directed' });
  const nodesById = new Map<string, GraphNode>();
  const edgeByKey = new Map<string, GraphEdge>();
  const nodes = data.nodes;
  const edges = data.edges.filter((edge) => edge.from_node_id !== edge.to_node_id);

  const firstLayout = positions.size === 0 && nodes.length > 0;
  const newNodes = nodes.filter((node) => !positions.has(node.id));

  // Adjacency from the incoming payload, used to place newcomers near their neighbours.
  const neighbourIds = new Map<string, string[]>();
  for (const edge of edges) {
    const from = neighbourIds.get(edge.from_node_id);
    if (from) from.push(edge.to_node_id);
    else neighbourIds.set(edge.from_node_id, [edge.to_node_id]);
    const to = neighbourIds.get(edge.to_node_id);
    if (to) to.push(edge.from_node_id);
    else neighbourIds.set(edge.to_node_id, [edge.from_node_id]);
  }

  if (firstLayout) {
    nodes.forEach((node, index) => positions.set(node.id, initialPosition(index)));
  } else if (newNodes.length) {
    const known = nodes
      .map((node) => positions.get(node.id))
      .filter((value): value is XY => Boolean(value));
    const origin = average(known) ?? average([...positions.values()]) ?? { x: 0, y: 0 };
    let maxRadius = 0;
    for (const point of known) {
      maxRadius = Math.max(maxRadius, Math.hypot(point.x - origin.x, point.y - origin.y));
    }
    const baseRadius = Math.max(14, Math.min(64, maxRadius * 0.26 + 10));
    newNodes.forEach((node, index) => {
      let anchor: XY | null = null;
      if (node.type === 'CLUSTER') {
        const members = (node.meta?.members as { id?: string }[] | undefined) ?? [];
        const memberPoints = members
          .map((member) => (member.id ? positions.get(member.id) : undefined))
          .filter((value): value is XY => Boolean(value));
        anchor = average(memberPoints);
      }
      if (!anchor) {
        const neighbours = (neighbourIds.get(node.id) ?? [])
          .map((id) => positions.get(id))
          .filter((value): value is XY => Boolean(value));
        anchor = average(neighbours);
      }
      const angle = index * 2.399963229728653 + 0.6;
      if (anchor) {
        const radius = baseRadius * (0.7 + 0.3 * (index % 3));
        positions.set(node.id, {
          x: anchor.x + Math.cos(angle) * radius,
          y: anchor.y + Math.sin(angle) * radius,
        });
      } else {
        const radius = baseRadius * (1.5 + 0.3 * Math.sqrt(index + 1));
        positions.set(node.id, {
          x: origin.x + Math.cos(angle) * radius,
          y: origin.y + Math.sin(angle) * radius,
        });
      }
    });
  }

  const maxDegree = nodes.reduce((max, node) => Math.max(max, node.degree || 0), 0);
  nodes.forEach((node) => {
    nodesById.set(node.id, node);
    const point = positions.get(node.id) ?? { x: 0, y: 0 };
    const base = NODE_SIZE[node.type] ?? 10;
    const degreeBoost = Math.min(5, Math.sqrt(Math.max(0, node.degree || 0)) * 1.4);
    const meta = (node.meta ?? {}) as Record<string, unknown>;
    const compareStatus = typeof meta.compare_status === 'string' ? meta.compare_status : null;
    const isGhost = Boolean(meta.ghost);
    const compared = compareStatus ? compareColor(compareStatus, theme) : null;
    const color = degreeHeatmap
      ? degreeColor(node.degree || 0, maxDegree, theme)
      : (compared ?? nodeColor(node.type, theme));
    graph.addNode(node.id, {
      x: point.x,
      y: point.y,
      size: Number((base + degreeBoost).toFixed(2)),
      color,
      label: shortTitle(node.title, node.type === 'PAGE' ? 26 : 30),
      // Auto labels let Sigma thin out overlapping captions; zooming in or hovering
      // reveals the rest, so the sheet never turns into a pile of crossed text.
      labelMode: 'auto',
      shape: node.type === 'CLUSTER' || isGhost ? 'square' : 'circle',
      nodeType: node.type,
      isDemo: Boolean(node.is_demo),
      status: node.verification_status,
      compareStatus,
      isGhost,
      degreeValue: node.degree || 0,
    });
  });

  for (const edge of edges) {
    if (!graph.hasNode(edge.from_node_id) || !graph.hasNode(edge.to_node_id)) continue;
    const key = `${edge.from_node_id}→${edge.to_node_id}::${edge.type}`;
    if (graph.hasEdge(key)) continue;
    const style = edge.style;
    const [dashSize, gapSize] = EDGE_DASH[style] ?? EDGE_DASH.semantic;
    const evidenceBoost = Math.min(0.9, Math.log1p(Math.max(1, edge.evidence_count ?? 1)) * 0.28);
    const edgeMeta = (edge.meta ?? {}) as Record<string, unknown>;
    const compareStatus = typeof edgeMeta.compare_status === 'string' ? edgeMeta.compare_status : null;
    const compared = compareStatus ? compareColor(compareStatus, theme) : null;
    const isGhost = Boolean(edgeMeta.ghost);
    const attrs: Record<string, unknown> = {
      color: compared ?? edgeColor(style, theme),
      size: Number(
        ((isGhost ? 2.2 : (EDGE_SIZE[style] ?? 1.4)) + evidenceBoost).toFixed(2),
      ),
      edgeStyle: style,
      edgeType: edge.type,
      edgeId: edge.id,
      label: edgeTypeLabel(edge.type),
      status: edge.verification_status,
      dashSize,
      gapSize,
      isDemo: Boolean(edge.is_demo),
      compareStatus,
      isGhost,
    };
    if (style !== 'structural') attrs.head = 'arrow';
    graph.addEdgeWithKey(key, edge.from_node_id, edge.to_node_id, attrs);
    edgeByKey.set(key, edge);
  }

  if (firstLayout) {
    try {
      forceAtlas2.assign(graph, {
        iterations: graph.order > 120 ? 180 : 320,
        settings: {
          gravity: 1.15,
          scalingRatio: 13,
          slowDown: 3,
          adjustSizes: true,
          barnesHutOptimize: graph.order > 100,
          barnesHutTheta: 0.6,
          linLogMode: true,
        },
      });
    } catch {
      // Layout is a visual aid only: the deterministic spiral remains valid.
    }
  }

  graph.forEachNode((id, attrs) => {
    positions.set(id, { x: Number(attrs.x) || 0, y: Number(attrs.y) || 0 });
  });

  return { graph, nodesById, edgeByKey };
}

/** Sigma v4 primitives + declarative styles for the current theme. */
export function sigmaStyleConfig(theme: Theme, compact = false) {
  const palette = GRAPH_PALETTES[theme];
  const night = theme === 'night';
  const labelColor = night ? '#ece5d6' : '#1b2530';
  const labelFont = "'Golos Text Variable', 'Golos Text', 'Segoe UI', sans-serif";
  return {
    primitives: {
      nodes: {
        shapes: [sdfCircle(), sdfSquare()],
        layers: [layerFill()],
      },
      edges: {
        variables: {
          dashSize: { type: 'number' as const, default: 0 },
          gapSize: { type: 'number' as const, default: 0 },
        },
        // Curved path with curvature 0 is a straight segment; Sigma automatically bows
        // parallel edges between the same pair using this path's spread support.
        paths: [pathCurved({ segments: 20 })],
        extremities: [extremityArrow({ lengthRatio: 1.2, widthRatio: 0.95, margin: 1.5 })],
        layers: [
          layerPlain(),
          layerDashed({
            dashSize: { attribute: 'dashSize' },
            gapSize: { attribute: 'gapSize' },
            gapColor: palette.paper,
            align: 0.5,
          }),
        ],
      },
    },
    styles: {
      nodes: [
        {
          ...DEFAULT_STYLES.nodes,
          x: { attribute: 'x' },
          y: { attribute: 'y' },
          size: { attribute: 'size', defaultValue: 10 },
          color: { attribute: 'color', defaultValue: '#888888' },
          shape: { attribute: 'shape', defaultValue: 'circle' },
          label: { attribute: 'label' },
          labelColor,
          labelSize: compact ? 10.5 : 12,
          labelFont,
          labelPosition: 'below' as const,
          labelVisibility: { attribute: 'labelMode', defaultValue: 'auto' as const },
          backdropVisibility: 'visible' as const,
          backdropArea: 'label' as const,
          backdropColor: night ? 'rgba(18, 26, 34, 0.84)' : 'rgba(247, 243, 234, 0.88)',
          backdropBorderWidth: 0,
          backdropShadowColor: 'transparent',
          backdropShadowBlur: 0,
          backdropPadding: 2.5,
          backdropCornerRadius: 2,
        },
        {
          whenState: 'isHovered' as const,
          then: {
            labelVisibility: 'visible' as const,
            depth: 'topNodes' as const,
            backdropColor: night ? 'rgba(27, 38, 49, 0.96)' : 'rgba(250, 247, 239, 0.98)',
          },
        },
        {
          whenState: 'isHighlighted' as const,
          then: { labelVisibility: 'visible' as const, depth: 'topNodes' as const },
        },
      ],
      edges: [
        {
          ...DEFAULT_STYLES.edges,
          color: { attribute: 'color', defaultValue: palette.edge.structural },
          size: { attribute: 'size', defaultValue: 1.2 },
          path: 'curved' as const,
          parallelPath: 'curved' as const,
          parallelSpread: 0.22,
          head: { attribute: 'head' },
          label: { attribute: 'label' },
          labelColor,
          labelFont,
        },
      ],
    },
  };
}
