import { describe, expect, it } from 'vitest';
import type { GraphEdge, GraphNode, GraphResponse } from '../api/types';
import { buildAtlasGraph, EDGE_DASH, initialPosition, type XY } from './graphModel';
import { degreeColor } from './labels';
import { edgeKey, isClusterId } from './keys';

function node(id: string, type: GraphNode['type'], title: string, extra: Partial<GraphNode> = {}): GraphNode {
  return {
    id,
    type,
    canonical_key: `${type.toLowerCase()}:${id}`,
    title,
    url: null,
    domain: null,
    description: null,
    source_id: null,
    confidence: 1,
    verification_status: 'confirmed',
    is_demo: false,
    meta: {},
    discovered_at: null,
    updated_at: null,
    degree: 0,
    ...extra,
  };
}

function edge(
  id: string,
  from: string,
  to: string,
  type: GraphEdge['type'],
  style: GraphEdge['style'],
  extra: Partial<GraphEdge> = {},
): GraphEdge {
  return {
    id,
    source: from,
    target: to,
    from_node_id: from,
    to_node_id: to,
    type,
    style,
    is_real_link: type === 'LINKS_TO',
    evidence_url: 'https://a.example/',
    evidence_snippet: null,
    detection_method: type === 'LINKS_TO' ? 'html_anchor' : type === 'SAME_DOMAIN' ? 'structural' : 'manual',
    discovered_at: null,
    confidence: 0.9,
    verification_status: style === 'hypothesis' ? 'hypothesis' : 'confirmed',
    workspace_id: 'w1',
    is_demo: false,
    meta: {},
    ...extra,
  };
}

function graphResponse(nodes: GraphNode[], edges: GraphEdge[]): GraphResponse {
  return {
    mode: 'local',
    workspace: { id: 'w1', title: 'Тест', is_demo: false, tags: [] },
    nodes,
    edges,
    meta: {
      generated_at: '2026-01-01T00:00:00Z',
      matched_nodes: nodes.length,
      matched_edges: edges.length,
      shown_nodes: nodes.length,
      shown_edges: edges.length,
      truncated_nodes: false,
      truncated_edges: false,
      grouped_by_domain: false,
      limits: { nodes: 600, edges: 1200 },
      last_crawl_finished_at: null,
      coverage_statement: '',
      is_demo: false,
    },
  };
}

const baseNodes = [
  node('page-a', 'PAGE', 'Главная страница', { domain: 'a.example', degree: 2 }),
  node('domain-a', 'DOMAIN', 'a.example', { domain: 'a.example', degree: 1 }),
  node('topic-a', 'TOPIC', 'Открытые данные', { degree: 1 }),
];

const baseEdges = [
  edge('e1', 'page-a', 'domain-a', 'SAME_DOMAIN', 'structural'),
  edge('e2', 'page-a', 'topic-a', 'MENTIONS', 'semantic'),
  edge('e3', 'domain-a', 'topic-a', 'HYPOTHESIS', 'hypothesis', { verification_status: 'hypothesis' }),
];

describe('buildAtlasGraph', () => {
  it('keeps the edge identity format aligned between canvas and context', () => {
    expect(edgeKey(baseEdges[0])).toBe('page-a→domain-a::SAME_DOMAIN');
    expect(isClusterId('cluster:a.example')).toBe(true);
    expect(isClusterId('page-a')).toBe(false);
  });

  it('creates a directed multigraph with styled edges and provenance keys', () => {
    const positions = new Map<string, XY>();
    const { graph, edgeByKey } = buildAtlasGraph({
      data: graphResponse(baseNodes, baseEdges),
      theme: 'day',
      positions,
    });

    expect(graph.order).toBe(3);
    expect(graph.size).toBe(3);
    expect(graph.type).toBe('directed');
    expect(edgeByKey.size).toBe(3);

    const link = graph.getEdgeAttributes('page-a→topic-a::MENTIONS');
    expect(link.head).toBe('arrow');
    expect(link.dashSize).toBeGreaterThan(0);
    expect(link.gapSize).toBeGreaterThan(0);
    expect(link.edgeType).toBe('MENTIONS');
    expect(link.color).toBe('#a47527');

    const structural = graph.getEdgeAttributes('page-a→domain-a::SAME_DOMAIN');
    expect(structural.head).toBeUndefined();
    expect([structural.dashSize, structural.gapSize]).toEqual(EDGE_DASH.structural);

    const hypothesis = graph.getEdgeAttributes('domain-a→topic-a::HYPOTHESIS');
    expect(hypothesis.edgeStyle).toBe('hypothesis');
    expect(hypothesis.dashSize).toBe(EDGE_DASH.hypothesis[0]);
    expect(hypothesis.color).toBe('#b8432a');

    expect(graph.getNodeAttributes('topic-a').shape).toBe('circle');
    expect(graph.getNodeAttributes('topic-a').nodeType).toBe('TOPIC');
    expect(graph.getNodeAttributes('page-a').labelMode).toBe('auto');

    for (const value of positions.values()) {
      expect(Number.isFinite(value.x)).toBe(true);
      expect(Number.isFinite(value.y)).toBe(true);
    }
  });

  it('skips self-loops and edges to nodes outside the payload', () => {
    const positions = new Map<string, XY>();
    const edges = [
      edge('self', 'page-a', 'page-a', 'LINKS_TO', 'link'),
      edge('ghost', 'page-a', 'missing', 'LINKS_TO', 'link'),
      ...baseEdges.slice(0, 1),
    ];
    const { graph, edgeByKey } = buildAtlasGraph({
      data: graphResponse(baseNodes, edges),
      theme: 'day',
      positions,
    });
    expect(graph.size).toBe(1);
    expect(edgeByKey.size).toBe(1);
    expect(edgeByKey.has('page-a→missing::LINKS_TO')).toBe(false);
  });

  it('keeps existing coordinates stable on rebuild and places newcomers near neighbours', () => {
    const positions = new Map<string, XY>();
    const data = graphResponse(baseNodes, baseEdges);
    buildAtlasGraph({ data, theme: 'day', positions });
    const snapshot = new Map(positions);

    // Same payload (e.g. theme switch or refresh): nothing moves.
    buildAtlasGraph({ data, theme: 'night', positions });
    for (const nodeItem of baseNodes) {
      expect(positions.get(nodeItem.id)).toEqual(snapshot.get(nodeItem.id));
    }

    // New node connected to page-a is placed next to it, existing nodes stay put.
    const pageA = snapshot.get('page-a')!;
    const extended = graphResponse(
      [...baseNodes, node('page-b', 'PAGE', 'Новая страница', { domain: 'a.example', degree: 1 })],
      [...baseEdges, edge('e4', 'page-a', 'page-b', 'LINKS_TO', 'link')],
    );
    buildAtlasGraph({ data: extended, theme: 'day', positions });
    for (const nodeItem of baseNodes) {
      expect(positions.get(nodeItem.id)).toEqual(snapshot.get(nodeItem.id));
    }
    const pageB = positions.get('page-b')!;
    expect(Math.hypot(pageB.x - pageA.x, pageB.y - pageA.y)).toBeLessThan(80);
    expect(Math.hypot(pageB.x - pageA.x, pageB.y - pageA.y)).toBeGreaterThan(1);
  });

  it('places a domain cluster at the centre of its known members', () => {
    const positions = new Map<string, XY>([
      ['page-a', { x: 10, y: 10 }],
      ['domain-a', { x: 30, y: 10 }],
    ]);
    const cluster = node('cluster:a.example', 'CLUSTER', 'a.example', {
      domain: 'a.example',
      is_demo: true,
      meta: { members: [{ id: 'page-a' }, { id: 'domain-a' }] },
    });
    buildAtlasGraph({
      data: graphResponse([cluster], [edge('c1', 'cluster:a.example', 'topic-a', 'ABOUT', 'semantic')]),
      theme: 'day',
      positions,
    });
    const point = positions.get('cluster:a.example')!;
    // Anchor is the mean of the two members (20, 10); the offset is small (base radius <= 64).
    expect(Math.hypot(point.x - 20, point.y - 10)).toBeLessThan(65);
  });

  it('starts a fresh sheet from a deterministic golden-angle spiral', () => {
    const first = initialPosition(0);
    const again = initialPosition(0);
    expect(first).toEqual(again);
    expect(first.x).toBeCloseTo(10 + 9 * Math.sqrt(0.5), 5);
    expect(first.y).toBeCloseTo(0, 5);
    const third = initialPosition(2);
    expect(Math.hypot(third.x, third.y)).toBeGreaterThan(Math.hypot(first.x, first.y));
  });

  it('uses the night palette for a new theme', () => {
    const positions = new Map<string, XY>();
    const { graph } = buildAtlasGraph({
      data: graphResponse(baseNodes, baseEdges),
      theme: 'night',
      positions,
    });
    expect(graph.getNodeAttributes('topic-a').color).toBe('#4fb3a3');
    expect(graph.getEdgeAttributes('page-a→topic-a::MENTIONS').color).toBe('#d3a052');
  });

  it('styles comparison statuses, ghost placeholders and synthetic edges', () => {
    const positions = new Map<string, XY>();
    const nodes = [
      { ...baseNodes[0], meta: { compare_status: 'added' } },
      { ...baseNodes[1], meta: { compare_status: 'removed', ghost: true } },
      { ...baseNodes[2], meta: { compare_status: 'not_checked' } },
    ];
    const edges = [
      edge('cmp-link', 'page-a', 'domain-a', 'LINKS_TO', 'link', {
        meta: { compare_status: 'removed', ghost: true },
      }),
    ];
    const { graph } = buildAtlasGraph({
      data: graphResponse(nodes, edges),
      theme: 'day',
      positions,
    });
    const added = graph.getNodeAttributes('page-a');
    expect(added.color).toBe('#1e6f63');
    expect(added.compareStatus).toBe('added');
    expect(added.isGhost).toBe(false);
    expect(added.shape).toBe('circle');

    const removed = graph.getNodeAttributes('domain-a');
    expect(removed.color).toBe('#b8432a');
    expect(removed.isGhost).toBe(true);
    expect(removed.shape).toBe('square');

    expect(graph.getNodeAttributes('topic-a').color).toBe('#3c5870');

    const link = graph.getEdgeAttributes('page-a→domain-a::LINKS_TO');
    expect(link.color).toBe('#b8432a');
    expect(link.compareStatus).toBe('removed');
    expect(link.isGhost).toBe(true);
    expect(link.size).toBeGreaterThan(2);
  });

  it('overrides node colors with the degree heatmap when requested', () => {
    const positions = new Map<string, XY>();
    const { graph } = buildAtlasGraph({
      data: graphResponse(baseNodes, baseEdges),
      theme: 'day',
      positions,
      degreeHeatmap: true,
    });
    expect(graph.getNodeAttributes('page-a').color).toBe(degreeColor(2, 2, 'day'));
    expect(graph.getNodeAttributes('page-a').color).toBe('#b8432a');
    expect(graph.getNodeAttributes('topic-a').color).toBe(degreeColor(1, 2, 'day'));
    expect(graph.getNodeAttributes('topic-a').color).toBe('#a47527');
    expect(graph.getNodeAttributes('page-a').degreeValue).toBe(2);

    const night = buildAtlasGraph({
      data: graphResponse(baseNodes, baseEdges),
      theme: 'night',
      positions: new Map<string, XY>(),
      degreeHeatmap: true,
    });
    expect(night.graph.getNodeAttributes('page-a').color).toBe(degreeColor(2, 2, 'night'));
  });
});
